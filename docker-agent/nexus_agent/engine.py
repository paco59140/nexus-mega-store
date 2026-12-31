"""Opérations autorisées sur Docker. Chaque écriture passe par la politique."""
import contextlib
import json
import os
import re
import secrets
import shutil
import tarfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import __version__, host, policy
from .config import SYSTEM_DIRS, AgentConfig
from .docker import Docker, DockerError
from .edition import Edition, device_requests, limits, restart
from .models import NAME, ContainerCreate, NetworkCreate, PrepareDirs, VolumeCreate
from .network import FirewallPlan
from .policy import CORE, INSTANCE, MANAGED, OWNER, SERVICE, PolicyError
from .registry import Registry

SECRETISH = re.compile(r"pass|secret|token|key|seed|salt|credential|auth|dsn|private|jwt|cookie|session|_url$|_uri$|connection", re.I)
BUSYBOX = "busybox:1.37.0"
TOOLS = ("nexus-tools", "nexus-probe")
PROBE = """import ssl,sys,time,urllib.error as e,urllib.request as u
class N(u.HTTPRedirectHandler):
    def redirect_request(self,*a): return None
o=u.build_opener(N,u.HTTPSHandler(context=ssl._create_unverified_context()))
t=time.monotonic()
try: s=o.open(sys.argv[1],timeout=8).status
except e.HTTPError as x: s=x.code
print('NEXUS-PROBE',s,round((time.monotonic()-t)*1000,1))"""


# Cherche un lien symbolique sur chaque élément d'un chemin, dans un conteneur sans réseau, en lecture seule.


def seg(x: str) -> str:
    """Un seul segment d'URL : nom ou identifiant Docker, rien d'autre."""
    if not re.fullmatch(NAME, x or ""):
        raise PolicyError(f"nom ou identifiant invalide : {x[:60]!r}")
    return quote(x, safe="")


def _dmi(name: str) -> str:
    """Constructeur et modèle de la machine, lisibles sans privilège."""
    try:
        with open(f"/sys/class/dmi/id/{name}", encoding="utf-8", errors="replace") as f:
            return f.read(80).strip()
    except OSError:
        return ""


LINK_TEST = """import socket,sys
for a in sys.argv[1:]:
    h,p=a.rsplit(':',1)
    try: ip=socket.gethostbyname(h)
    except OSError: print('NEXUS-LINK',a,'dns'); continue
    try: socket.create_connection((ip,int(p)),4).close(); r='ok'
    except ConnectionRefusedError: r='refused'
    except OSError: r='timeout'
    print('NEXUS-LINK',a,r)"""


class Engine(Edition):
    SECRETISH = SECRETISH

    def __init__(self, cfg: AgentConfig, docker: Docker, fs_prefix: str = ""):
        self.cfg, self.d = cfg, docker
        self.fs_prefix = fs_prefix  # uniquement pour les tests hors Linux
        self.reg = Registry(cfg.state_dir)
        self.firewall = FirewallPlan(self.reg, cfg.state_dir, cfg.guard_dir)
        self._ready, self._lock = False, threading.RLock()

    # --- propriété ----------------------------------------------------------
    def ready(self) -> None:
        """Au premier appel : reprise des ressources de la V1.0.0, puis ménage après un arrêt brutal."""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            raw, nets, vols = self.d.get("/containers/json", all=1), self.d.get("/networks"), self.d.get("/volumes").get("Volumes") or []
            mine = lambda name, labels: policy.is_managed(labels) and labels.get(CORE) != "true" and name.startswith(f"nexus-{labels.get(INSTANCE)}")  # noqa: E731
            with self.reg.edit() as d:
                if self.reg.new:
                    # Migration unique : la V1.0.0 n'avait que des étiquettes. Ensuite, seul le registre compte.
                    old = Path(self.cfg.state_dir) / "adopted.json"
                    names = set(json.loads(old.read_text())) if old.exists() else set()
                    for c in raw:
                        n, lb = c["Names"][0].lstrip("/"), c.get("Labels") or {}
                        if mine(n, lb):
                            d["containers"][c["Id"]] = {"instance": lb[INSTANCE], "service": lb.get(SERVICE, ""), "name": n, "migrated": True}
                        elif n in names:
                            d["adopted"][c["Id"]] = {"name": n}
                    for x in nets:
                        if mine(x["Name"], x.get("Labels") or {}):
                            d["networks"][x["Id"]] = {"instance": x["Labels"][INSTANCE], "name": x["Name"], "migrated": True}
                    for v in vols:
                        if mine(v["Name"], v.get("Labels") or {}):
                            d["volumes"][v["Name"]] = {"instance": v["Labels"][INSTANCE], "created": v.get("CreatedAt", ""), "migrated": True}
                    self.reg.new = False
                # Une création coupée juste après la réponse de Docker est reconnue grâce à son jeton à usage unique.
                pend = d.pop("pending", {})
                for c in raw:
                    if (p := pend.get((c.get("Labels") or {}).get(OWNER, ""))) and p["kind"] == "containers":
                        d["containers"].setdefault(c["Id"], p["info"])
                for x in nets:
                    if (p := pend.get((x.get("Labels") or {}).get(OWNER, ""))) and p["kind"] == "networks":
                        d["networks"].setdefault(x["Id"], p["info"])
                for v in vols:
                    if (p := pend.get((v.get("Labels") or {}).get(OWNER, ""))) and p["kind"] == "volumes":
                        d["volumes"].setdefault(v["Name"], {**p["info"], "created": v.get("CreatedAt", "")})
                d["pending"] = {}
                live = {c["Id"] for c in raw}
                for k in ("containers", "adopted"):
                    d[k] = {i: x for i, x in d[k].items() if i in live}
                ids, stamps = {x["Id"] for x in nets}, {v["Name"]: v.get("CreatedAt", "") for v in vols}
                d["networks"] = {i: x for i, x in d["networks"].items() if i in ids}
                d["volumes"] = {n: x for n, x in d["volumes"].items() if stamps.get(n) == x["created"]}
                tools = [i for i, x in d["containers"].items() if x["instance"] in TOOLS]
                toolnets = [i for i, x in d["networks"].items() if x["instance"] in TOOLS]
            self._ready = True
            for i in tools:
                self._drop_tool(i)
            for i in toolnets:
                try:
                    self.d.call("DELETE", f"/networks/{i}")
                    self.reg.drop("networks", i)
                except DockerError:
                    pass
            for i in list(self.reg.data["external_ops"]):  # modification d'un conteneur externe coupée par un arrêt
                self._external_back(i)

    def _create(self, kind: str, path: str, body: dict, info: dict, params=None) -> dict:
        """Création suivie : le jeton est noté avant l'appel, l'identifiant de Docker juste après."""
        self.ready()
        nonce = secrets.token_hex(16)
        body["Labels"] = {**(body.get("Labels") or {}), MANAGED: "true", INSTANCE: info["instance"], OWNER: nonce}
        with self.reg.edit() as d:
            d.setdefault("pending", {})[nonce] = {"kind": kind, "info": info}
        try:
            r = self.d.call("POST", path, params=params, json_body=body)
        except DockerError as e:
            if e.status != 503:  # 503 : réponse perdue, la ressource existe peut-être ; ready() tranchera
                with self.reg.edit() as d:
                    d["pending"].pop(nonce, None)
            else:
                self._ready = False
            raise
        with self.reg.edit() as d:
            d["pending"].pop(nonce, None)
            if kind == "volumes":
                d[kind][r["Name"]] = {**info, "created": r.get("CreatedAt", ""), "since": time.time()}
            else:
                d[kind][r["Id"]] = {**info, "since": time.time()}
        self.journal("créé", kind, info.get("name", ""), info["instance"])
        return r

    def _drop_tool(self, cid: str) -> None:
        try:
            self.d.call("DELETE", f"/containers/{cid}", params={"force": "true", "v": "true"})
        except DockerError as e:
            if e.status != 404:
                raise
        self.reg.drop("containers", cid)

    def _owned_volume(self, v: dict, instance: str | None = None) -> bool:
        return self.reg.owns("volumes", v["Name"], created=v.get("CreatedAt", ""), **({"instance": instance} if instance else {}))

    def journal(self, action: str, kind: str, name: str, instance: str = "") -> None:
        """Trace propre à l'agent, hors de portée du backend. Aucune valeur secrète."""
        f = Path(self.cfg.state_dir) / "journal.log"
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.exists() and f.stat().st_size > 5_000_000:
                f.replace(f.with_suffix(".log.1"))
            with f.open("a", encoding="utf-8") as h:
                h.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "action": action, "kind": kind, "name": name, "instance": instance}, ensure_ascii=False) + "\n")
        except OSError as e:
            print(f"journal de l'agent : {e}", flush=True)

    # --- lecture -----------------------------------------------------------

    def info(self) -> dict:
        v, i = self.d.get("/version"), self.d.get("/info")
        return {
            "agent_version": __version__, "host_ip": host.local_ip(self.cfg.host_net_dir), "docker_version": v.get("Version"), "api_version": v.get("ApiVersion"),
            "os": i.get("OperatingSystem"), "vendor": _dmi("sys_vendor"), "model": _dmi("product_name"), "kernel": i.get("KernelVersion"), "arch": i.get("Architecture"),
            "cpus": i.get("NCPU"), "memory": i.get("MemTotal"), "containers": i.get("Containers"),
            "running": i.get("ContainersRunning"), "stopped": i.get("ContainersStopped"), "images": i.get("Images"),
            "storage_driver": i.get("Driver"), "cgroup": i.get("CgroupVersion"), "rootless": any("rootless" in str(x) for x in i.get("SecurityOptions") or []), "compose_version": self._compose(), "allowed_grants": sorted(self.cfg.allowed_grants),
            "gpu": "nvidia" in (i.get("Runtimes") or {}), "bind_roots": self.cfg.bind_roots, "bind_free": self.cfg.bind_free, "apps_root": self.cfg.apps_root, "scanner": bool(self.cfg.trivy_image), "registries": sorted(self.cfg.registries),
            "firewall": {k: v for k, v in self.firewall.status().items() if k != "status"},
        }

    def _compose(self) -> str:
        """Version de Compose qui a créé NEXUS, lue sur ses propres conteneurs."""
        for c in self.d.get("/containers/json"):
            lb = c.get("Labels") or {}
            if lb.get("com.nexus.core") == "true" and lb.get("com.docker.compose.version"):
                return lb["com.docker.compose.version"]
        return ""

    def containers(self) -> list[dict]:
        self.ready()
        out = []
        for c in self.d.get("/containers/json", all=1):
            name = (c.get("Names") or ["/?"])[0].lstrip("/")
            labels = c.get("Labels") or {}
            nets = (c.get("NetworkSettings") or {}).get("Networks") or {}
            out.append({
                "id": c["Id"], "name": name, "image": c.get("Image"), "image_id": c.get("ImageID"), "state": c.get("State"),
                "status": c.get("Status"), "created": c.get("Created"),
                "ports": [{"ip": p.get("IP", ""), "host": p.get("PublicPort"), "container": p.get("PrivatePort"), "protocol": p.get("Type")} for p in c.get("Ports") or []],
                "networks": {k: v.get("IPAddress", "") for k, v in nets.items()},
                "mounts": [{"type": m.get("Type"), "name": m.get("Name", ""), "source": m.get("Source", ""), "target": m.get("Destination")} for m in c.get("Mounts") or []],
                "instance": self.reg.get("containers", c["Id"]).get("instance", ""),
                "service": self.reg.get("containers", c["Id"]).get("service") or labels.get("com.docker.compose.service", ""),
                **policy.classify(self.cfg, name, labels, self.reg.owns("adopted", c["Id"]), self.reg.owns("containers", c["Id"])), "can_edit": bool(self.reg.get("adopted", c["Id"]).get("edit")),
            })
        return sorted(out, key=lambda x: x["name"])

    def inspect(self, cid: str) -> dict:
        c = self.d.get(f"/containers/{seg(cid)}/json")
        cfg, hc, st = c.get("Config") or {}, c.get("HostConfig") or {}, c.get("State") or {}
        env = []
        for e in cfg.get("Env") or []:
            k, _, v = e.partition("=")
            env.append({"name": k, "value": "••••••" if v and (SECRETISH.search(k) or "://" in v) else v})
        return {
            "id": c["Id"], "name": c["Name"].lstrip("/"), "image": cfg.get("Image"), "image_id": c.get("Image"), "created": c.get("Created"),
            "state": st.get("Status"), "exit_code": st.get("ExitCode"), "error": st.get("Error"), "oom_killed": st.get("OOMKilled"),
            "started_at": st.get("StartedAt"), "restart_count": c.get("RestartCount", 0),
            "health": (st.get("Health") or {}).get("Status"),
            "health_log": [(x.get("Output") or "")[-500:] for x in ((st.get("Health") or {}).get("Log") or [])[-3:]],
            "environment": env, "user": cfg.get("User"), "network_mode": hc.get("NetworkMode"), "pid_mode": hc.get("PidMode") or "", "ipc_mode": hc.get("IpcMode") or "",
            "restart_policy": (hc.get("RestartPolicy") or {}).get("Name"), "privileged": bool(hc.get("Privileged")),
            "cap_add": hc.get("CapAdd") or [], "devices": [d.get("PathOnHost") for d in hc.get("Devices") or []],
            "security_opt": hc.get("SecurityOpt") or [], "memory_limit": hc.get("Memory") or 0,
            "mounts": [{"type": m.get("Type"), "source": m.get("Name") or m.get("Source"), "target": m.get("Destination"), "rw": m.get("RW")} for m in c.get("Mounts") or []],
        }

    def logs(self, cid: str, tail: int, since: int) -> str:
        """Les valeurs secrètes de l'environnement sont masquées ici, avant de quitter l'agent."""
        c = self.d.get(f"/containers/{seg(cid)}/json")
        text = self.d.logs(c["Id"], tail, since)
        for e in (c.get("Config") or {}).get("Env") or []:
            k, _, v = e.partition("=")
            if len(v) >= 6 and SECRETISH.search(k):
                text = text.replace(v, "••••••")
        return text

    def read_journal(self, lines: int) -> list[dict]:
        try:
            raw = (Path(self.cfg.state_dir) / "journal.log").read_text(encoding="utf-8").splitlines()[-lines:]
        except OSError:
            return []
        return [json.loads(x) for x in raw if x.startswith("{")]

    def networks(self) -> list[dict]:
        used: dict[str, list[str]] = {}
        for c in self.containers():
            for n in c["networks"]:
                used.setdefault(n, []).append(c["name"])
        return [{
            "id": n["Id"], "name": n["Name"], "driver": n.get("Driver"), "scope": n.get("Scope"), "internal": n.get("Internal"),
            "subnets": [x["Subnet"] for x in (n.get("IPAM") or {}).get("Config") or [] if x.get("Subnet")],
            "containers": used.get(n["Name"], []), "managed": self.reg.owns("networks", n["Id"]),
            "instance": self.reg.get("networks", n["Id"]).get("instance", ""),
        } for n in self.d.get("/networks")]

    def volumes(self) -> list[dict]:
        used: dict[str, list[str]] = {}
        for c in self.containers():
            for m in c["mounts"]:
                if m["type"] == "volume":
                    used.setdefault(m["name"], []).append(c["name"])
        return [{
            "name": v["Name"], "driver": v.get("Driver"), "created": v.get("CreatedAt"), "used_by": used.get(v["Name"], []),
            "managed": self._owned_volume(v), "instance": self.reg.get("volumes", v["Name"]).get("instance", "") if self._owned_volume(v) else "",
        } for v in self.d.get("/volumes").get("Volumes") or []]

    def images(self) -> list[dict]:
        used: dict[str, list[str]] = {}
        for c in self.containers():
            used.setdefault(c["image_id"], []).append(c["name"])
        return [{
            "id": i["Id"], "tags": i.get("RepoTags") or [], "digests": i.get("RepoDigests") or [], "size": i.get("Size"),
            "created": i.get("Created"), "used_by": used.get(i["Id"], []), "managed": self.reg.owns("images", i["Id"]),
        } for i in self.d.get("/images/json")]

    def image_info(self, image: str) -> dict:
        i = self.d.get(f"/images/{quote(image, safe='/:@')}/json")
        c = i.get("Config") or {}
        return {"id": i["Id"], "arch": i.get("Architecture"), "size": i.get("Size"), "created": i.get("Created"), "user": c.get("User", ""),
                "digests": i.get("RepoDigests") or [], "ports": sorted((c.get("ExposedPorts") or {}).keys()), "volumes": sorted((c.get("Volumes") or {}).keys())}

    def host(self) -> dict:
        n = self.cfg.host_net_dir
        return {"listening": host.listening(n), "reserved": self.configured_ports(), "interfaces": host.interfaces(n), "addresses": host.addresses(n), "routes": host.routes(n), "resources": {**host.resources(self.fs_prefix + self.cfg.apps_root), **host.vitals(n)}}

    def configured_ports(self) -> list[dict]:
        """Ports déclarés par les conteneurs arrêtés : ils seront repris à leur redémarrage."""
        out = []
        for c in self.containers():
            if c["state"] == "running":
                continue
            try:
                hc = self.d.get(f"/containers/{c['id']}/json").get("HostConfig") or {}
            except DockerError:
                continue
            for key, binds in (hc.get("PortBindings") or {}).items():
                for b in binds or []:
                    if (b.get("HostPort") or "").isdigit():
                        out.append({"port": int(b["HostPort"]), "protocol": key.partition("/")[2] or "tcp", "ip": b.get("HostIp", ""), "name": c["name"], "instance": c["instance"]})
        return out

    def stats(self) -> list[dict]:
        """Métriques instantanées. one-shot=1 : l'écart de CPU est calculé par le backend."""
        out = []
        for c in self.containers():
            if c["state"] != "running":
                continue
            try:
                s = self.d.get(f"/containers/{c['id']}/stats", stream="false", **{"one-shot": "true"})
            except DockerError:
                continue
            mem = s.get("memory_stats") or {}
            cpu = s.get("cpu_stats") or {}
            nets = (s.get("networks") or {}).values()
            out.append({
                "name": c["name"], "kind": c["kind"], "instance": c["instance"],
                "cpu_total": (cpu.get("cpu_usage") or {}).get("total_usage", 0), "system": cpu.get("system_cpu_usage", 0),
                "cpus": cpu.get("online_cpus") or 1,
                "memory": max(0, mem.get("usage", 0) - (mem.get("stats") or {}).get("inactive_file", 0)), "memory_limit": mem.get("limit", 0),
                "rx": sum(n.get("rx_bytes", 0) for n in nets), "tx": sum(n.get("tx_bytes", 0) for n in (s.get("networks") or {}).values()),
            })
        return out

    # --- contrôle d'accès --------------------------------------------------
    def _target(self, cid: str, need: str) -> tuple[str, dict]:
        self.ready()
        c = self.d.get(f"/containers/{seg(cid)}/json")
        name, labels = c["Name"].lstrip("/"), (c.get("Config") or {}).get("Labels") or {}
        cl = policy.classify(self.cfg, name, labels, self.reg.owns("adopted", c["Id"]), self.reg.owns("containers", c["Id"]))
        if not cl[need]:
            raise PolicyError(f"« {name} » est protégé ({cl['manager'] or cl['kind']}) : opération refusée")
        return c["Id"], c

    # --- écriture ----------------------------------------------------------
    def pull(self, image: str):
        policy.check_registry(self.cfg, image)
        self.ready()
        before = {i["Id"] for i in self.d.get("/images/json")}
        for ev in self.d.pull(image):
            if ev.get("error"):
                raise DockerError(502, ev["error"])
            yield ev
        iid = self.image_info(image)["id"]
        if iid not in before:  # une image déjà présente reste celle de l'utilisateur
            self.reg.add("images", iid, name=image)
            self.journal("téléchargé", "images", image)

    def control(self, cid: str, action: str) -> dict:
        full, c = self._target(cid, "can_control")
        if action not in ("start", "stop", "restart"):
            raise PolicyError("action inconnue")
        if action != "stop":
            self._links_before_start(full, c)
        self.journal(action, "containers", c["Name"].lstrip("/"))
        self.d.call("POST", f"/containers/{full}/{action}", params={} if action == "start" else {"t": 20})
        return {"ok": True}

    def _links_before_start(self, cid: str, c: dict) -> None:
        """L'application a pu poser un lien depuis sa création : ses dossiers sont recontrôlés à chaque démarrage."""
        inst = self.reg.get("containers", cid).get("instance", "")
        if not inst or inst in TOOLS:
            return
        for m in c.get("Mounts") or []:
            if m.get("Type") == "bind" and policy.under(m.get("Source", ""), policy.app_dir(self.cfg, inst)):
                self._no_symlink(m["Source"])

    def _binds(self, skip: str = "") -> list[tuple[str, bool]]:
        """Dossiers montés par les applications de NEXUS, avec leur droit d'écriture. Un conteneur mis de côté pendant sa modification est arrêté et ne compte plus."""
        return [(m["Source"], m.get("RW") is not False) for c in self.d.get("/containers/json", all=1) if self.reg.owns("containers", c["Id"]) and c["Names"][0].lstrip("/") != (skip or None) and not (c["Names"][0].endswith("-avant") and c.get("State") != "running") for m in c.get("Mounts") or [] if m.get("Type") == "bind" and m.get("Source", "").startswith("/")]

    def _check_subnet(self, subnet: str) -> None:
        used = [x["Subnet"] for n in self.d.get("/networks") for x in (n.get("IPAM") or {}).get("Config") or [] if x.get("Subnet")]
        policy.check_subnet(subnet, self.cfg.subnet_pool, used + [r["network"] for r in host.routes(self.cfg.host_net_dir) if r["network"] != "0.0.0.0/0"])

    def rename(self, cid: str, name: str) -> dict:
        full, _ = self._target(cid, "can_remove")
        if not name.startswith("nexus-"):
            raise PolicyError("nom hors de l'espace « nexus- »")
        self.d.call("POST", f"/containers/{full}/rename", params={"name": name})
        return {"ok": True}

    def remove(self, cid: str) -> dict:
        full, c = self._target(cid, "can_remove")
        # v=0 : les volumes ne sont jamais supprimés avec le conteneur.
        self.d.call("DELETE", f"/containers/{full}", params={"force": "true", "v": "false"})
        inst = self.reg.get("containers", full).get("instance", "")
        self.reg.drop("containers", full)
        self.firewall.forget(inst)
        self.firewall.write()
        self.journal("supprimé", "containers", c["Name"].lstrip("/"), inst)
        return {"ok": True}

    def _check_spec(self, spec: ContainerCreate, replaces: str = "") -> list:
        """Tous les refus possibles, avant la moindre écriture. Retourne les réseaux supplémentaires, déjà contrôlés."""
        policy.check_container(self.cfg, spec)
        if spec.instance in TOOLS:
            raise PolicyError("nom d'application réservé")
        self.ready()
        policy.check_nested([(policy.norm(m.source), not m.read_only) for m in spec.mounts if m.type == "bind" and m.source not in policy.READONLY_HOST_FILES and not m.source.endswith("docker.sock")], self._binds(replaces))
        for m in spec.mounts:
            if m.type == "bind" and policy.under(m.source, policy.app_dir(self.cfg, spec.instance)):
                self._no_symlink(m.source)
            elif m.type == "bind" and policy.norm(m.source) not in policy.READONLY_HOST_FILES and not m.source.endswith("docker.sock"):
                self._share(m.source)
        if spec.network:
            n = self.d.get(f"/networks/{seg(spec.network)}")
            if not self.reg.owns("networks", n["Id"], instance=spec.instance):
                raise PolicyError("le réseau n'appartient pas à cette application")
            if spec.ip:
                policy.check_address(spec.ip, [x.get("Subnet") for x in (n.get("IPAM") or {}).get("Config") or []])
        for m in spec.mounts:
            if m.type == "volume":
                v = self.d.get(f"/volumes/{seg(m.source)}")
                if not self._owned_volume(v, spec.instance):
                    raise PolicyError(f"le volume {m.source} n'appartient pas à cette application")
        return [(x, self._link(x, spec.instance)) for x in spec.networks]

    def create_container(self, spec: ContainerCreate) -> dict:
        links = self._check_spec(spec)
        ports, exposed = {}, {}
        for p in spec.ports:
            key = f"{p.container}/{p.protocol}"
            exposed[key] = {}
            ports.setdefault(key, []).append({"HostIp": p.host_ip, "HostPort": str(p.host)})
        hc = {
            "PortBindings": ports, "RestartPolicy": restart(spec), **limits(spec), "Privileged": spec.privileged,
            "CapAdd": spec.cap_add, "CapDrop": spec.cap_drop, "SecurityOpt": spec.security_opt, "Sysctls": spec.sysctls,
            "ExtraHosts": spec.extra_hosts, "Init": spec.init, "ReadonlyRootfs": spec.read_only,
            "Ulimits": [{"Name": k, "Soft": v[0], "Hard": v[-1]} for k, v in spec.ulimits.items() if v],
            "NetworkMode": spec.network_mode or spec.network or "none",
            "PidsLimit": spec.pids_limit or 4096, "Dns": spec.dns, "DnsSearch": spec.dns_search, "GroupAdd": spec.group_add, "DeviceRequests": device_requests(spec.gpus),
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}},
            "Mounts": [{"Type": m.type, "Target": m.target, "ReadOnly": m.read_only, **({"Source": m.source} if m.type != "tmpfs" else {})} for m in spec.mounts],
            "Devices": [{"PathOnHost": d.split(":")[0], "PathInContainer": (d.split(":") + [d])[1] if ":" in d else d,
                         "CgroupPermissions": d.split(":")[2] if d.count(":") == 2 else "rwm"} for d in spec.devices],
        }
        if spec.shm_size:
            hc["ShmSize"] = spec.shm_size
        body: dict = {
            "Image": spec.image, "Env": [f"{k}={v}" for k, v in spec.environment.items()], "ExposedPorts": exposed, "HostConfig": hc,
            "Labels": {**spec.labels, SERVICE: spec.service},
            "User": spec.user, "WorkingDir": spec.working_dir, "Hostname": spec.hostname, "Tty": spec.tty, "OpenStdin": spec.stdin_open,
        }
        if spec.stop_timeout is not None:
            body["StopTimeout"] = spec.stop_timeout
        if spec.stop_signal:
            body["StopSignal"] = spec.stop_signal
        if spec.command is not None:
            body["Cmd"] = spec.command
        if spec.entrypoint is not None:
            body["Entrypoint"] = spec.entrypoint
        if spec.healthcheck:
            h = spec.healthcheck
            body["Healthcheck"] = {"Test": h.test, "Interval": int(h.interval * 1e9), "Timeout": int(h.timeout * 1e9), "Retries": h.retries, "StartPeriod": int(h.start_period * 1e9)}
        if spec.network and not spec.network_mode:
            body["NetworkingConfig"] = {"EndpointsConfig": {spec.network: {"Aliases": spec.aliases, **({"IPAMConfig": {"IPv4Address": spec.ip}} if spec.ip else {})}}}
        r = self._create("containers", "/containers/create", body, {"instance": spec.instance, "service": spec.service, "name": spec.name}, {"name": spec.name})
        try:  # un par un : les anciens Docker refusent plusieurs réseaux à la création
            for x, n in links:
                self._connect(r["Id"], n, x)
        except DockerError:
            self._drop_tool(r["Id"])
            raise
        return {"id": r["Id"], "warnings": r.get("Warnings") or []}

    def create_network(self, n: NetworkCreate) -> dict:
        if not n.name.startswith("nexus-"):
            raise PolicyError("nom hors de l'espace « nexus- »")
        if any(x["name"] == n.name for x in self.networks()):
            raise DockerError(409, f"le réseau {n.name} existe déjà")
        self._check_subnet(n.subnet)
        r = self._create("networks", "/networks/create", {"Name": n.name, "Driver": "bridge", "Internal": n.internal, "IPAM": {"Config": [{"Subnet": n.subnet}]}}, {"instance": n.instance, "name": n.name})
        return {"id": r["Id"]}

    def remove_network(self, name: str) -> dict:
        self.ready()
        n = self.d.get(f"/networks/{seg(name)}")
        if not self.reg.owns("networks", n["Id"]):
            raise PolicyError(f"le réseau « {name} » n'est pas géré par NEXUS")
        self.d.call("DELETE", f"/networks/{n['Id']}")
        self.journal("supprimé", "networks", n["Name"], self.reg.get("networks", n["Id"])["instance"])
        self.reg.drop("networks", n["Id"])
        return {"ok": True}

    def create_volume(self, v: VolumeCreate) -> dict:
        if not v.name.startswith(f"nexus-{v.instance}-"):
            raise PolicyError("nom de volume hors de l'application")
        # Docker réutilise silencieusement un volume homonyme : on le signale.
        if any(x["Name"] == v.name for x in self.d.get("/volumes").get("Volumes") or []):
            raise DockerError(409, f"le volume {v.name} existe déjà")
        self._create("volumes", "/volumes/create", {"Name": v.name}, {"instance": v.instance, "name": v.name})
        return {"name": v.name}

    def remove_volume(self, name: str) -> dict:
        self.ready()
        v = self.d.get(f"/volumes/{seg(name)}")
        if not self._owned_volume(v):
            raise PolicyError(f"le volume « {name} » n'est pas géré par NEXUS")
        self.d.call("DELETE", f"/volumes/{seg(name)}")
        self.journal("supprimé", "volumes", name, self.reg.get("volumes", name)["instance"])
        self.reg.drop("volumes", name)
        return {"ok": True}

    def remove_image(self, image: str) -> dict:
        info = self.image_info(image)
        if any(i["id"] == info["id"] and i["used_by"] for i in self.images()):
            raise PolicyError("cette image est utilisée par un conteneur")
        if not self.reg.owns("images", info["id"]):
            raise PolicyError("cette image n'a pas été téléchargée par NEXUS")
        self.d.call("DELETE", f"/images/{quote(image, safe='/:@')}", params={"force": "false", "noprune": "true"})
        self.reg.drop("images", info["id"])
        self.journal("supprimé", "images", image)
        return {"ok": True}

    # --- fichiers des applications ----------------------------------------
    def _local(self, path: str) -> Path:
        return Path(self.fs_prefix + path)

    def _no_symlink(self, path: str) -> None:
        """Une application pourrait remplacer son dossier par un lien vers le serveur."""
        cur = self.cfg.apps_root
        for part in path[len(cur):].strip("/").split("/"):
            cur += "/" + part
            if self._local(cur).is_symlink():
                raise PolicyError(f"lien symbolique refusé dans les données de l'application : {cur}")

    def _no_link_in_share(self, root: str, path: str) -> None:
        """Un lien déposé dans un dossier partagé pourrait mener au système : il est cherché avant tout montage."""
        rel = path[len(root):].strip("/")
        if not rel:
            return
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]  # déjà présente : aucun téléchargement à chaque contrôle
        try:
            cid, code, _ = self._run_tool(image, ["python", "-I", "/app/nexus_agent/dossier.py", "link", rel], network="none", binds=[{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": True}], wait=30, caps=("DAC_OVERRIDE",))
        except DockerError as e:
            if "does not exist" in str(e):
                raise PolicyError(f"{root} n'existe pas sur le serveur") from e
            raise
        self._drop_tool(cid)
        if code != 0:
            raise PolicyError(f"le dossier {path} contient un lien symbolique ou n'a pas pu être vérifié")

    @staticmethod
    def _drop_acl(p) -> None:
        """Retire les ACL héritées d'un dossier que l'agent vient de créer, jamais d'un dossier existant."""
        for name in ("system.posix_acl_default", "system.posix_acl_access"):
            if hasattr(os, "removexattr"):
                with contextlib.suppress(OSError):
                    os.removexattr(p, name)

    def prepare(self, instance: str, req: PrepareDirs) -> dict:
        root = policy.app_dir(self.cfg, instance)
        created = []

        def mkdirs(path: str) -> None:
            cur = self.cfg.apps_root
            for part in path[len(cur):].strip("/").split("/"):
                cur += "/" + part
                p = self._local(cur)
                if p.is_symlink():
                    raise PolicyError(f"lien symbolique refusé : {cur}")
                if not p.exists():
                    p.mkdir(mode=0o755)
                    # UGOS fait hériter ses ACL : sans ce retrait, chaque sous-dossier créé par le conteneur serait fermé à son propre utilisateur.
                    self._drop_acl(p)
                    os.chmod(p, 0o755)
                    created.append(cur)
                    if req.uid is not None and hasattr(os, "chown") and cur != root:
                        os.chown(p, req.uid, req.gid if req.gid is not None else req.uid)

        for d in req.directories:
            d = policy.norm(d)
            if not policy.under(d, root):
                raise PolicyError(f"dossier hors de l'application : {d}")
            mkdirs(d)
        for f in req.files:
            path = policy.norm(f"{root}/{f.path}")
            if not policy.under(path, root) or path == root:
                raise PolicyError(f"fichier hors de l'application : {f.path}")
            mkdirs(path.rsplit("/", 1)[0])
            p = self._local(path)
            if p.is_symlink() or p.exists():
                continue  # jamais d'écrasement d'une donnée existante
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), f.mode & 0o755)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(f.content)
            if req.uid is not None and hasattr(os, "chown"):
                os.chown(p, req.uid, req.gid if req.gid is not None else req.uid)
            created.append(path)
        return {"created": created}

    def data_state(self, instance: str) -> dict:
        root = self._local(policy.app_dir(self.cfg, instance))
        return {"exists": root.exists(), "empty": not root.exists() or not any(root.iterdir())}

    def purge_data(self, instance: str, path: str = "") -> dict:
        if any(c["instance"] == instance for c in self.containers()):
            raise PolicyError("supprimez d'abord les conteneurs de l'application")
        base = policy.app_dir(self.cfg, instance)
        full = policy.norm(f"{base}/{path}") if path else base
        if not policy.under(full, base):
            raise PolicyError("chemin hors de l'application")
        self._no_symlink(full)
        root = self._local(full)
        if root.is_file():
            root.unlink()
        elif root.exists():
            shutil.rmtree(root)
        return {"ok": True}

    # --- changement de dossier : un outil sans réseau ne voit que le dossier autorisé et les données à copier
    def _share(self, path: str) -> str:
        """Dossier partagé d'un chemin choisi, après les refus de la politique et la recherche de liens."""
        p = policy.norm(path)
        root = policy.share_root(self.cfg, p)
        data = (self.d.get("/info").get("DockerRootDir") or "").rstrip("/")
        if data and (policy.under(p, data) or policy.under(data, p)):
            raise PolicyError(f"dossier interne de Docker refusé : {p}")
        # Sans liste imposée, le dossier partagé lui-même pourrait être un lien : on part alors du volume.
        self._no_link_in_share(root if root in self.cfg.bind_roots else "/" + p.split("/")[1], p)
        return root

    def folder_check(self, path: str, instance: str) -> dict:
        """Ce dossier peut-il être choisi ? Dit aussi quel autre service l'utilise. Rien n'est modifié."""
        try:
            p = policy.norm(path)
            policy.check_folder(self.cfg, instance, p)
            data = (self.d.get("/info").get("DockerRootDir") or "").rstrip("/")
            if data and (policy.under(p, data) or policy.under(data, p)):
                raise PolicyError(f"dossier interne de Docker refusé : {p}")
            others, users = [], set()
            for c in self.d.get("/containers/json", all=1):
                mine = self.reg.owns("containers", c["Id"])
                if mine and self.reg.get("containers", c["Id"]).get("instance") == instance:
                    continue
                for m in c.get("Mounts") or []:
                    s = m.get("Source", "")
                    if m.get("Type") != "bind" or not s.startswith("/"):
                        continue
                    if mine:
                        others.append((s, m.get("RW") is not False))
                    if policy.under(s, p) or (policy.under(p, s) and s.count("/") > 1):
                        users.add(c["Names"][0].lstrip("/"))
            policy.check_nested([(p, True)], others)
            return {"ok": True, "error": "", "used_by": sorted(users)}
        except PolicyError as e:
            return {"ok": False, "error": str(e), "used_by": []}

    def folders(self, path: str) -> dict:
        """Sous-dossiers à proposer. Les dossiers protégés n'apparaissent pas."""
        if not path and not self.cfg.bind_free:
            return {"path": "", "folders": self.cfg.bind_roots}
        p = policy.norm(path) if path else ""
        if p.count("/") > 1 or not self.cfg.bind_free:
            root = self._share(p)
        else:  # premiers niveaux : seulement pour descendre, jamais pour être choisis
            root = p or "/"
            if any(policy.under(root, d) for d in SYSTEM_DIRS):
                raise PolicyError(f"dossier du système refusé : {p}")
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        names = self._folder_tool(image, [{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": True, "BindOptions": {"NonRecursive": True}}], "folders", p[len(root):].strip("/") if p else "")["folders"]

        def shown(x: str) -> bool:
            full = f"{p}/{x}"
            if x[0] in ".@#" or any(policy.under(full, d) for d in (*SYSTEM_DIRS, "/tmp", "/lost+found")):
                return False
            if not p:
                return True
            try:
                policy.share_root(self.cfg, full)
                return True
            except PolicyError:
                return False
        return {"path": p, "folders": [f"{p}/{x}" for x in names if shown(x)]}

    def folder_ensure(self, instance: str, f) -> dict:
        """Dossier choisi à l'installation : créé s'il manque, puis essayé avec le compte de l'application."""
        self.ready()
        target = policy.norm(f.target)
        root = self._share(target)
        rel = target[len(root):].strip("/")
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        binds = [{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": False}]
        r = self._folder_tool(image, binds, "ensure", rel, str(f.uid), str(f.gid))
        if f.write and not self._writable(image, binds, rel, f.uid, f.gid, r["made"], shared=True):
            raise PolicyError(f"l'application (compte {f.uid}) n'a pas le droit d'écrire dans {target}. Choisissez un nouveau sous-dossier : NEXUS le créera avec les bons droits")
        return {"created": bool(r["made"]), "empty": r["empty"]}

    def _writable(self, image: str, binds: list, rel: str, uid: int, gid: int, made: list, shared: bool = False) -> bool:
        """Essai réel. Certains NAS font hériter de droits qui bloquent : seuls les dossiers créés ici en sont débarrassés."""
        def attempt() -> bool:
            r = self._folder_tool(image, binds, "attempt", rel, user=f"{uid}:{gid}")
            # Une application lancée en root passe souvent la main à un autre compte, qui doit pouvoir traverser ce dossier.
            return r["writable"] and (uid != 0 or not shared or r["open"])
        if not made and uid == 0:
            return True
        if attempt():
            return True
        if not made:
            return False
        self._folder_tool(image, binds, "strip", rel, json.dumps(made))
        return attempt()

    def _folder(self, instance: str, f, *, idle: bool = False) -> tuple[str, str, str, list]:
        self.ready()
        source, target = policy.norm(f.source), policy.norm(f.target)
        root, rel = policy.check_folder(self.cfg, instance, target)
        mine = [c for c in self.d.get("/containers/json", all=1) if self.reg.owns("containers", c["Id"], instance=instance)]
        if not any(m.get("Type") == "bind" and m.get("Source") == source for c in mine for m in c.get("Mounts") or []) or source in policy.READONLY_HOST_FILES or source.endswith("docker.sock"):
            raise PolicyError(f"{source} n'est pas un dossier de données de cette application")
        if idle and (policy.under(target, source) or policy.under(source, target)):
            raise PolicyError("le nouveau dossier et l'ancien ne peuvent pas être l'un dans l'autre")
        if idle:
            if any(c.get("State") == "running" for c in mine):
                raise PolicyError("arrêtez l'application avant de copier ses données")
            if any(policy.under(target, s) or policy.under(s, target) for s, _ in self._binds()):
                raise PolicyError(f"{target} est déjà utilisé par une application")
        if root == policy.app_dir(self.cfg, instance):
            self._no_symlink(root)
        else:
            self._share(target)
        binds = [{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": False}, {"Type": "bind", "Source": source, "Target": "/from", "ReadOnly": True}]
        return rel, f"{instance}:{source}", self.d.get("/containers/nexus-docker-agent/json")["Image"], binds

    def _folder_tool(self, image: str, binds: list, mode: str, *args: str, user: str = "0:0", detach=False):
        """Compte de l'application : aucun droit. Compte root : seulement de quoi lire et rendre les fichiers à leur propriétaire."""
        ro = mode in ("look", "folders")
        b = [{**binds[0], "ReadOnly": ro}, *binds[1:]]
        caps = () if mode == "attempt" else ("DAC_OVERRIDE",) if ro else ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID")
        try:
            cid, code, text = self._run_tool(image, ["python", "-I", "/app/nexus_agent/dossier.py", mode, *args], network="none", binds=b, wait=300, detach=detach, caps=caps, user=user)
        except DockerError as e:
            if "does not exist" in str(e):
                raise PolicyError(f"{binds[0]['Source']} n'existe pas : créez d'abord ce dossier partagé dans les réglages de votre serveur") from e
            raise
        if detach:
            return cid
        self._drop_tool(cid)
        return self._folder_result(code, text)

    @staticmethod
    def _folder_result(code: int, text: str) -> dict:
        r = re.findall(r"NEXUS-DOSSIER (\{.*\})", text)
        d = json.loads(r[-1]) if r else {}
        if code != 0 or not r:
            raise PolicyError(d.get("error") or "le dossier n'a pas pu être vérifié")
        return d

    def folder_look(self, instance: str, f) -> dict:
        rel, _, image, binds = self._folder(instance, f)
        d = self._folder_tool(image, binds, "look", rel)
        d["writable"] = None
        if d["exists"]:
            d["writable"] = d["uid"] == 0 or self._folder_tool(image, binds, "attempt", rel, user=f"{d['uid']}:{d['gid']}")["writable"]
        return d

    def folder_copy(self, instance: str, f):
        rel, who, image, binds = self._folder(instance, f, idle=True)
        if not rel:
            raise PolicyError("choisissez un sous-dossier, pas le dossier autorisé lui-même")
        inside = policy.under(policy.norm(f.target), policy.app_dir(self.cfg, instance))
        p = self._folder_tool(image, binds, "prepare", rel, who, "1" if inside else "")
        cid = ""
        try:
            if not self._writable(image, binds, rel, p["uid"], p["gid"], p["made"]):
                raise PolicyError(f"l'application (compte {p['uid']}) ne peut pas écrire dans ce dossier : indiquez un nouveau sous-dossier, NEXUS le créera avec les bons droits")
            self.journal("copie", "données", f"{f.source} vers {f.target}", instance)
            yield {"total": p["bytes"], "done": 0}
            cid = self._folder_tool(image, binds, "copy", rel, who, detach=True)
            while (st := self.d.get(f"/containers/{cid}/json")["State"]).get("Running"):
                m = re.findall(r"NEXUS-PROGRES (\d+) (\d+)", self.d.logs(cid, tail=2))
                yield {"done": int(m[-1][0]) if m else 0, "total": p["bytes"]}
                time.sleep(1)
            r = self._folder_result(st.get("ExitCode", -1), self.d.logs(cid, tail=50))
            yield {**r, "ok": True}
        except BaseException:
            if cid:
                self._drop_tool(cid)
                cid = ""
            self._folder_tool(image, binds, "undo", rel, who)
            raise
        finally:
            if cid:
                self._drop_tool(cid)

    def folder_undo(self, instance: str, f) -> dict:
        """Après un échec : retire la copie que NEXUS a faite. L'original n'a jamais été modifié."""
        rel, who, image, binds = self._folder(instance, f)
        if any(policy.under(policy.norm(f.target), s) or policy.under(s, policy.norm(f.target)) for s, _ in self._binds()):
            raise PolicyError("ce dossier est utilisé par une application")
        return self._folder_tool(image, binds, "undo", rel, who)

    def folder_finish(self, instance: str, f) -> dict:
        """Déplacement réussi : la marque de copie est retirée. L'application utilise déjà le nouveau dossier."""
        self.ready()
        target = policy.norm(f.target)
        root, rel = policy.check_folder(self.cfg, instance, target)
        mine = [m for c in self.d.get("/containers/json", all=1) if self.reg.owns("containers", c["Id"], instance=instance) for m in c.get("Mounts") or []]
        if not any(m.get("Type") == "bind" and m.get("Source") == target for m in mine):
            raise PolicyError("cette application n'utilise pas ce dossier")
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        binds = [{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": False}, {"Type": "bind", "Source": target, "Target": "/from", "ReadOnly": True}]
        return self._folder_tool(image, binds, "finish", rel, f"{instance}:{policy.norm(f.source)}")

    def folder_aside(self, instance: str, f) -> dict:
        """Avant une restauration dans un dossier choisi : son contenu est mis de côté, jamais effacé."""
        self.ready()
        target = policy.norm(f.target)
        root, rel = policy.check_folder(self.cfg, instance, target)
        every = self.d.get("/containers/json", all=1)
        users = [c for c in every if any(m.get("Type") == "bind" and (policy.under(m.get("Source", ""), target) or policy.under(target, m.get("Source", ""))) for m in c.get("Mounts") or [])]
        if not rel or not any(m.get("Source") == target for c in users for m in c.get("Mounts") or []) or any(not self.reg.owns("containers", c["Id"], instance=instance) for c in users):
            raise PolicyError(f"{target} n'appartient pas à cette seule application")
        if any(c.get("State") == "running" for c in users):
            raise PolicyError("arrêtez l'application avant de restaurer ses données")
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        binds = [{"Type": "bind", "Source": root, "Target": "/r", "ReadOnly": False}, {"Type": "bind", "Source": root, "Target": "/from", "ReadOnly": True}]
        r = self._folder_tool(image, binds, "aside", rel)
        self.journal("mis de côté", "données", target, instance)
        return {"aside": f"{root}/{r['aside']}" if r["aside"] else ""}

    # --- sauvegarde : archives des points de montage d'une application gérée
    def _data_mount(self, cid: str, path: str) -> tuple[str, dict]:
        full, c = self._target(cid, "can_remove")
        path = policy.norm(path)
        inst = self.reg.get("containers", full)["instance"]
        for m in c.get("Mounts") or []:
            src = m.get("Source", "")
            # Un sous-dossier autorisé, déjà confié à cette application, peut porter ses données : jamais le dossier autorisé entier.
            own = m.get("Type") == "volume" or policy.under(src, policy.app_dir(self.cfg, inst)) or (src.startswith("/") and self._shared_sub(src))
            if m.get("Destination") == path and own:
                return full, m
        raise PolicyError(f"{path} n'est pas un point de montage de données de cette application")

    def _shared_sub(self, src: str) -> bool:
        try:
            return policy.share_root(self.cfg, src) != src
        except PolicyError:
            return False

    def export_mount(self, cid: str, path: str):
        full, _ = self._data_mount(cid, path)
        return self.d.stream_get(f"/containers/{full}/archive", path=path)

    def import_mount(self, cid: str, path: str, chunks) -> dict:
        full, m = self._data_mount(cid, path)
        box = self.d.get(f"/containers/{full}/json")
        if (box["State"] or {}).get("Running"):
            raise PolicyError("arrêtez l'application avant de restaurer ses données")
        parent = path.rstrip("/").rsplit("/", 1)[0] or "/"
        helper = ""
        if m.get("RW") is False:
            # L'application lit ce dossier sans pouvoir l'écrire (musique, films). Un conteneur jamais démarré, sans réseau, porte ce seul dossier en écriture.
            name = f"nexus-tool-{secrets.token_hex(4)}"
            mount = {"Type": m["Type"], "Source": m["Name"] if m["Type"] == "volume" else m["Source"], "Target": m["Destination"]}
            helper = self._create("containers", "/containers/create", {"Image": box["Image"], "Cmd": ["true"], "HostConfig": {"NetworkMode": "none", "Mounts": [mount], "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"]}},
                                  {"instance": "nexus-tools", "name": name}, {"name": name})["Id"]
        try:
            self.d.call("PUT", f"/containers/{helper or full}/archive", params={"path": parent}, content=chunks, headers={"Content-Type": "application/x-tar"})
        finally:
            if helper:
                self._drop_tool(helper)
        return {"ok": True}

    def image_owner(self, image: str) -> dict:
        """UID/GID réels de l'utilisateur de l'image, pour préparer les dossiers."""
        user = self.image_info(image)["user"]
        if not user:
            return {"uid": 0, "gid": 0}
        name, _, group = user.partition(":")
        if name.isdigit():
            return {"uid": int(name), "gid": int(group) if group.isdigit() else int(name)}
        r = self._create("containers", "/containers/create", {"Image": image, "Entrypoint": ["/nexus-never-started"], "HostConfig": {"NetworkMode": "none"}}, {"instance": "nexus-probe"})
        try:
            raw = b"".join(self.d.stream_get(f"/containers/{r['Id']}/archive", path="/etc/passwd"))
            import io
            with tarfile.open(fileobj=io.BytesIO(raw)) as t:
                text = t.extractfile(t.getmembers()[0]).read().decode("utf-8", "replace")
            for line in text.splitlines():
                f = line.split(":")
                if f[0] == name and len(f) > 3:
                    return {"uid": int(f[2]), "gid": int(f[3])}
        except (DockerError, tarfile.TarError, OSError, ValueError, AttributeError, IndexError):
            pass
        finally:
            self._drop_tool(r["Id"])
        return {"uid": None, "gid": None}

    # --- adoption ----------------------------------------------------------
    def adopt(self, name: str, confirm: str, edit: bool = False) -> dict:
        if confirm != name:
            raise PolicyError("saisissez exactement le nom du conteneur pour confirmer")
        c = next((c for c in self.containers() if c["name"] == name), None)
        if not c:
            raise DockerError(404, "conteneur introuvable")
        if not c["can_adopt"] and not (edit and c["adopted"]):
            raise PolicyError(f"« {name} » ne peut pas être adopté ({c['kind']})")
        self.reg.add("adopted", c["id"], name=name, edit=edit)
        self.journal("adopté avec modification" if edit else "adopté", "containers", name)
        return {"ok": True}

    def release(self, name: str) -> dict:
        with self.reg.edit() as d:
            d["adopted"] = {i: x for i, x in d["adopted"].items() if x["name"] != name}
        self.journal("adoption retirée", "containers", name)
        return {"ok": True}

    # --- outils à commande fixe -------------------------------------------
    def _run_tool(self, image: str, cmd: list[str], *, network: str = "bridge", name: str = "", binds=None, wait: float = 60, detach=False, caps=(), user: str = "") -> tuple[str, int, str]:
        name = name or f"nexus-tool-{secrets.token_hex(4)}"
        r = self._create("containers", "/containers/create", {
            "Image": image, "Cmd": cmd, **({"User": user} if user else {}),
            "HostConfig": {"NetworkMode": network, "Mounts": binds or [], "CapDrop": ["ALL"], "CapAdd": list(caps), "SecurityOpt": ["no-new-privileges:true"], "Memory": 1 << 30, "PidsLimit": 512}}, {"instance": "nexus-tools", "name": name}, {"name": name})
        cid = r["Id"]
        try:
            self.d.call("POST", f"/containers/{cid}/start")
            if detach:
                return cid, 0, ""
            end = time.monotonic() + wait
            while time.monotonic() < end:
                st = self.d.get(f"/containers/{cid}/json")["State"]
                if not st.get("Running"):
                    return cid, st.get("ExitCode", -1), self.d.logs(cid, tail=100000)
                time.sleep(0.4)
            return cid, -1, self.d.logs(cid)
        except DockerError:
            self._drop_tool(cid)
            raise

    def probe(self, instance: str, port: int, path: str, scheme: str) -> dict:
        """Test HTTP depuis l'intérieur de l'application, quand un pare-feu coupe le trafic entre conteneurs.

        L'outil partage le réseau du conteneur visé : il n'utilise ni le réseau Host ni une règle de pare-feu."""
        c, inner = next(((c, p["container"]) for c in self.containers() if c["instance"] == instance and c["state"] == "running"
                         for p in c["ports"] if p["host"] == port and p["protocol"] == "tcp"), (None, None))
        if not c:
            raise DockerError(404, "aucun conteneur actif de cette application ne publie ce port")
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        cid, code, out = self._run_tool(image, ["python", "-c", PROBE, f"{scheme}://127.0.0.1:{inner}{path}"], network=f"container:{c['id']}", wait=15)
        self._drop_tool(cid)
        m = re.search(r"NEXUS-PROBE (\d+) ([\d.]+)", out)
        return {"status": int(m[1]), "ms": float(m[2]), "error": ""} if code == 0 and m else {"status": None, "ms": None, "error": out.strip()[-200:] or "aucune réponse"}

    def test_links(self, instance: str, links: list) -> list[dict]:
        """Vérifie, depuis le réseau de chaque conteneur, que le nom se résout et que le port répond."""
        run = {c["service"]: c["id"] for c in self.containers() if c["instance"] == instance and c["state"] == "running"}
        image, out = self.d.get("/containers/nexus-docker-agent/json")["Image"], []
        for src in dict.fromkeys(x.source for x in links):
            mine = [x for x in links if x.source == src]
            if src not in run:
                out += [{"source": src, "host": x.host, "port": x.port, "result": "arrêté"} for x in mine]
                continue
            cid, _, text = self._run_tool(image, ["python", "-c", LINK_TEST, *(f"{x.host}:{x.port}" for x in mine)], network=f"container:{run[src]}", wait=10 + 6 * len(mine))
            self._drop_tool(cid)
            res = dict(re.findall(r"NEXUS-LINK (\S+) (\w+)", text))
            out += [{"source": src, "host": x.host, "port": x.port, "result": {"ok": "ok", "dns": "nom introuvable", "refused": "refusé", "timeout": "bloqué"}.get(res.get(f"{x.host}:{x.port}", ""), "non testé")} for x in mine]
        return out

    def network_diagnostic(self, subnet: str) -> dict:
        """Teste DNS interne, trafic interconteneurs, DNS externe et HTTPS sur un réseau temporaire."""
        self._check_subnet(subnet)
        list(self.pull(BUSYBOX))
        net, made = f"nexus-diag-{secrets.token_hex(3)}", []
        nid = self._create("networks", "/networks/create", {"Name": net, "Driver": "bridge", "IPAM": {"Config": [{"Subnet": subnet}]}}, {"instance": "nexus-tools", "name": net})["Id"]
        results = {}
        try:
            peer = f"{net}-peer"
            cid, _, _ = self._run_tool(BUSYBOX, ["httpd", "-f", "-p", "8080", "-h", "/etc"], network=net, name=peer, detach=True)
            made.append(cid)
            for key, cmd in {
                "dns_interne": ["nslookup", peer], "interconteneurs": ["wget", "-q", "-T", "8", "-O", "/dev/null", f"http://{peer}:8080/passwd"],
                "dns_externe": ["nslookup", "registry-1.docker.io"], "https_sortant": ["wget", "-q", "-T", "10", "-O", "/dev/null", "https://hub.docker.com/robots.txt"],
            }.items():
                cid, code, out = self._run_tool(BUSYBOX, cmd, network=net, wait=30)
                made.append(cid)
                results[key] = {"ok": code == 0, "detail": out[-400:]}
        finally:
            for cid in made:
                self._drop_tool(cid)
            self.d.call("DELETE", f"/networks/{nid}")
            self.reg.drop("networks", nid)
        return results

    def _outside(self) -> str:
        """Réseau de sortie des outils : celui de NEXUS, dont l'accès HTTPS est autorisé sur UGREEN. Le réseau « bridge » y est bloqué."""
        n = next((n for n in self.d.get("/networks") if n["Name"] == "nexus-core-edge" and (n.get("Labels") or {}).get("com.nexus.core") == "true"), None)
        return n["Name"] if n else "bridge"

    def scan(self, image: str) -> dict:
        """Trivy, sans accès au socket : l'image est lue depuis son registre."""
        if not self.cfg.trivy_image:
            raise PolicyError("scanner désactivé (NEXUS_TRIVY_IMAGE vide)")
        list(self.pull(self.cfg.trivy_image))
        cache = [{"Type": "volume", "Source": "nexus-tools-trivy-cache", "Target": "/root/.cache"}]
        cid, code, out = self._run_tool(self.cfg.trivy_image, ["image", "--image-src", "remote", "--scanners", "vuln", "--quiet", "--no-progress", "--format", "json", "--timeout", "8m", image], binds=cache, wait=540, network=self._outside())
        self._drop_tool(cid)
        text = re.sub(r"(?m)^\S+Z ", "", out)
        start = text.find("{")
        if code != 0 or start < 0:
            raise DockerError(502, "échec de l'analyse Trivy : " + text[-500:])
        data = json.loads(text[start:text.rfind("}") + 1])
        counts: dict[str, int] = {}
        fixable: dict[str, int] = {}
        top = []
        for r in data.get("Results") or []:
            for v in r.get("Vulnerabilities") or []:
                counts[v["Severity"]] = counts.get(v["Severity"], 0) + 1
                if v.get("FixedVersion"):
                    fixable[v["Severity"]] = fixable.get(v["Severity"], 0) + 1
                if v["Severity"] in ("CRITICAL", "HIGH"):
                    top.append({"id": v["VulnerabilityID"], "package": v["PkgName"], "installed": v.get("InstalledVersion"), "fixed": v.get("FixedVersion", ""), "severity": v["Severity"], "title": (v.get("Title") or "")[:200]})
        top.sort(key=lambda v: v["severity"])
        cid, code, out = self._run_tool(self.cfg.trivy_image, ["version", "--format", "json"], binds=cache, wait=60)
        self._drop_tool(cid)
        try:
            ver = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except ValueError:
            ver = {}
        base, meta = ver.get("VulnerabilityDB") or {}, (data.get("Metadata") or {}).get("OS") or {}
        kinds = sorted({r.get("Type", "") for r in data.get("Results") or []} - {""})
        # Trivy lit les listes de paquets : une image sans système reconnu ou sans paquet déclaré ne prouve rien.
        trust = "none" if not kinds else "partial" if not meta.get("Family") or meta.get("EOSL") else "good"
        return {"image": image, "counts": counts, "fixable": fixable, "top": top[:100], "scanner": f"Trivy {ver.get('Version', '')}".strip(), "db_updated": base.get("UpdatedAt", ""), "os": f"{meta.get('Family', '')} {meta.get('Name', '')}".strip(), "eol": bool(meta.get("EOSL")), "analysed": kinds, "confidence": trust}
