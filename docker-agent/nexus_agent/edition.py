"""Modification d'un conteneur existant : lecture de sa vraie configuration, réglages à chaud, réseaux, ports écoutés, conteneurs externes adoptés."""
import contextlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from . import policy
from .docker import DockerError
from .models import ContainerCreate, ExternalEdit, NetLink, Resources
from .policy import CORE, INSTANCE, PolicyError

MASK = "••••••"
SECRET_ARG = re.compile(r"(?i)((?:pass(?:word|wd)?|secret|token|api[_-]?key)[\"']?\s*[=: ]\s*[\"']?)[^\s\"',;]+")
URL_PASS = re.compile(r"(\w+://[^\s:/@]*:)[^\s@/]+@")
SCRATCH = re.compile(r"^/(tmp|run|dev|proc|sys|var/(run|tmp|log|cache|lib/(apt|dpkg|nginx)))(/|$)|/(\.cache|__pycache__)(/|$)|\.(pid|sock|pyc)$")
VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}


def limits(u: Resources) -> dict:
    """Champs de l'API Docker. Une valeur absente n'est pas envoyée : Docker garderait sinon l'ancienne en silence."""
    out: dict = {}
    if u.memory:
        out |= {"Memory": u.memory, "MemorySwap": u.memory_swap or u.memory * 2}
    if u.memory_reservation:
        out["MemoryReservation"] = u.memory_reservation
    if u.cpus:
        out["NanoCpus"] = round(u.cpus * 1e9)
    if u.cpuset:
        out["CpusetCpus"] = u.cpuset
    if u.cpu_shares:
        out["CpuShares"] = u.cpu_shares
    return out


def restart(u: Resources) -> dict:
    return {"Name": u.restart, **({"MaximumRetryCount": u.restart_retries} if u.restart == "on-failure" and u.restart_retries else {})}


def device_requests(gpus: str) -> list[dict]:
    return [{"Driver": "nvidia", "Count": -1 if gpus == "all" else int(gpus), "Capabilities": [["gpu"]]}] if gpus else []


class Edition:
    # --- droits ------------------------------------------------------------
    def _editable(self, cid: str) -> tuple[str, dict, bool]:
        """(identifiant, conteneur, géré par NEXUS). Un conteneur externe exige une adoption avec modification."""
        full, c = self._target(cid, "can_control")
        own = self.reg.owns("containers", full)
        if not own and not self.reg.get("adopted", full).get("edit"):
            raise PolicyError(f"« {c['Name'].lstrip('/')} » est adopté sans droit de modification : adoptez-le de nouveau en l'autorisant")
        return full, c, own

    # --- lecture -----------------------------------------------------------
    def spec(self, cid: str) -> dict:
        """Configuration réelle, dans le vocabulaire de NEXUS. Les secrets d'un conteneur externe ne quittent pas l'agent."""
        full, c, own = self._editable(cid)
        return self._spec(full, c, not own)

    def _spec(self, full: str, c: dict, mask: bool) -> dict:
        cfg, hc = c.get("Config") or {}, c.get("HostConfig") or {}
        try:
            img = self.d.get(f"/images/{quote(c.get('Image') or cfg.get('Image') or '', safe='/:@')}/json").get("Config") or {}
        except DockerError:
            img = {}
        env = lambda l: dict(x.partition("=")[::2] for x in l or [])  # noqa: E731
        cur, base = env(cfg.get("Env")), env(img.get("Env"))
        health = lambda h: {"test": h["Test"], "interval": (h.get("Interval") or 30e9) / 1e9, "timeout": (h.get("Timeout") or 30e9) / 1e9, "retries": h.get("Retries") or 3, "start_period": (h.get("StartPeriod") or 0) / 1e9} if h and h.get("Test") else None  # noqa: E731
        mode, nets = hc.get("NetworkMode") or "", (c.get("NetworkSettings") or {}).get("Networks") or {}
        short = {full[:12], c["Name"].lstrip("/")}
        links = [{"name": n, "ip": ((e or {}).get("IPAMConfig") or {}).get("IPv4Address", ""), "address": (e or {}).get("IPAddress", ""), "aliases": sorted(set((e or {}).get("Aliases") or []) - short)} for n, e in nets.items() if n not in ("host", "none")]
        first = next((x for x in links if x["name"] == mode), None)
        mem = hc.get("Memory") or 0
        out = {
            "id": full, "name": c["Name"].lstrip("/"), "service": self.reg.get("containers", full).get("service", ""), "image": cfg.get("Image", ""), "state": (c.get("State") or {}).get("Status", ""),
            "command": cfg.get("Cmd"), "entrypoint": cfg.get("Entrypoint"), "environment": cur, "labels": {k: v for k, v in (cfg.get("Labels") or {}).items() if not k.startswith("com.nexus.") and (img.get("Labels") or {}).get(k) != v},
            "ports": sorted(({"container": int(k.split("/")[0]), "protocol": k.partition("/")[2] or "tcp", "host": int(b["HostPort"]), "host_ip": b.get("HostIp", "")} for k, bs in (hc.get("PortBindings") or {}).items() for b in bs or [] if (b.get("HostPort") or "").isdigit()), key=lambda p: (p["container"], p["protocol"], p["host"])),
            "mounts": [{"type": m["Type"], "source": m.get("Name") if m["Type"] == "volume" else m.get("Source", ""), "target": m["Destination"], "read_only": m.get("RW") is False} for m in c.get("Mounts") or []] + [{"type": "tmpfs", "source": "", "target": t, "read_only": False} for t in hc.get("Tmpfs") or {} if t not in {m["Destination"] for m in c.get("Mounts") or []}],
            "network": first["name"] if first else "", "ip": first["ip"] if first else "", "aliases": first["aliases"] if first else [], "networks": [x for x in links if x is not first], "network_mode": mode if mode in ("host", "none") or mode.startswith("container:") else "",
            "restart": (hc.get("RestartPolicy") or {}).get("Name") or "no", "restart_retries": (hc.get("RestartPolicy") or {}).get("MaximumRetryCount") or 0,
            "memory": mem, "memory_reservation": hc.get("MemoryReservation") or 0, "memory_swap": 0 if not mem or hc.get("MemorySwap") in (0, None, mem * 2) else hc["MemorySwap"], "cpus": round((hc.get("NanoCpus") or 0) / 1e9, 3) or (round(hc["CpuQuota"] / (hc.get("CpuPeriod") or 100000), 3) if (hc.get("CpuQuota") or 0) > 0 else 0), "cpuset": hc.get("CpusetCpus") or "", "cpu_shares": hc.get("CpuShares") or 0, "pids_limit": max(0, hc.get("PidsLimit") or 0),
            "user": cfg.get("User", ""), "working_dir": cfg.get("WorkingDir", ""), "hostname": "" if (cfg.get("Hostname") or "") == full[:12] else cfg.get("Hostname", ""), "tty": bool(cfg.get("Tty")), "stdin_open": bool(cfg.get("OpenStdin")), "stop_timeout": cfg.get("StopTimeout"), "stop_signal": cfg.get("StopSignal") or "",
            "healthcheck": health(cfg.get("Healthcheck")), "privileged": bool(hc.get("Privileged")), "cap_add": sorted(x.removeprefix("CAP_") for x in hc.get("CapAdd") or []), "cap_drop": sorted(x.removeprefix("CAP_") for x in hc.get("CapDrop") or []),
            "devices": [":".join([d["PathOnHost"], d["PathInContainer"], d.get("CgroupPermissions") or "rwm"]) for d in hc.get("Devices") or []], "gpus": next(("all" if x.get("Count") == -1 else str(x.get("Count") or "all") for x in hc.get("DeviceRequests") or [] if ["gpu"] in (x.get("Capabilities") or [])), ""), "group_add": hc.get("GroupAdd") or [],
            "security_opt": hc.get("SecurityOpt") or [], "sysctls": hc.get("Sysctls") or {}, "ulimits": {u["Name"]: [u["Soft"], u["Hard"]] for u in hc.get("Ulimits") or []}, "extra_hosts": hc.get("ExtraHosts") or [], "dns": hc.get("Dns") or [], "dns_search": hc.get("DnsSearch") or [], "shm_size": hc.get("ShmSize") or 0, "init": bool(hc.get("Init")), "read_only": bool(hc.get("ReadonlyRootfs")),
            "defaults": {"environment": base, "command": img.get("Cmd"), "entrypoint": img.get("Entrypoint"), "user": img.get("User", ""), "working_dir": img.get("WorkingDir", ""), "stop_signal": img.get("StopSignal", ""), "healthcheck": health(img.get("Healthcheck")), "ports": sorted(img.get("ExposedPorts") or {})},
        }
        if mask:
            hide = lambda l: [URL_PASS.sub(rf"\1{MASK}@", SECRET_ARG.sub(rf"\1{MASK}", x)) for x in l] if l else l  # noqa: E731
            out["environment"] = {k: MASK if v and base.get(k) != v and (self.SECRETISH.search(k) or URL_PASS.search(v)) else v for k, v in cur.items()}
            out |= {"command": hide(out["command"]), "entrypoint": hide(out["entrypoint"]), "labels": {k: MASK if self.SECRETISH.search(k) else v for k, v in out["labels"].items()}}
        return out

    def stat(self, cid: str, path: str) -> dict:
        """Ce chemin existe-t-il déjà dans le conteneur ? Un montage posé dessus cacherait son contenu."""
        full, _, _ = self._editable(cid)
        s = self.d.stat(full, policy.norm(path))
        return {"exists": bool(s), "directory": bool(s) and bool(int(s.get("mode", 0)) & (1 << 31))}

    def unsaved(self, cid: str) -> list[str]:
        """Fichiers écrits hors de tout volume : ils disparaissent quand le conteneur est recréé."""
        full, c, _ = self._editable(cid)
        held = [m["Destination"] for m in c.get("Mounts") or []] + ["/etc/hosts", "/etc/hostname", "/etc/resolv.conf"]
        new = sorted(x["Path"] for x in self.d.get(f"/containers/{full}/changes") or [] if x.get("Kind") == 1)
        new = [p for p in new if not SCRATCH.search(p) and not any(policy.under(p, h) or policy.under(h, p) for h in held)]
        return [p for p in new if not any(p != q and policy.under(p, q) for q in new)][:20]

    def listen(self, cid: str) -> dict:
        """Ports réellement écoutés, et ce qu'ils répondent. L'outil partage le réseau du conteneur visé, sans aucun droit."""
        full, c, _ = self._editable(cid)
        if not (c.get("State") or {}).get("Running"):
            return {"ports": [], "why": "arrêté"}
        if (c.get("HostConfig") or {}).get("NetworkMode") == "host":
            return {"ports": [], "why": "réseau du serveur : ses ports ne se distinguent pas de ceux des autres services"}
        image = self.d.get("/containers/nexus-docker-agent/json")["Image"]
        tool, code, text = self._run_tool(image, ["python", "-I", "/app/nexus_agent/scan.py"], network=f"container:{full}", wait=100)
        self._drop_tool(tool)
        m = re.findall(r"NEXUS-SCAN (\{.*\})", text)
        if code != 0 or not m:
            raise DockerError(502, "les ports écoutés n'ont pas pu être lus : " + text.strip()[-200:])
        return {**json.loads(m[-1]), "why": ""}

    def hardware(self) -> dict:
        """Matériel que le serveur annonce vraiment. Présence ne veut pas dire accélération : rien n'est promis ici."""
        sys = Path(self.fs_prefix + "/sys")

        def read(p: Path) -> str:
            try:
                return p.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return ""
        cards = []
        for p in sorted(sys.glob("class/drm/renderD*")):
            v = read(p / "device/vendor")
            cards.append({"device": f"/dev/dri/{p.name}", "vendor": VENDORS.get(v, v or "inconnu"), "driver": os.path.basename(os.path.realpath(p / "device/driver")) if (p / "device/driver").exists() else ""})
        info = self.d.get("/info")
        cpu = next((x.partition(":")[2].strip() for x in read(Path(self.fs_prefix + "/proc/cpuinfo")).splitlines() if x.lower().startswith(("model name", "hardware"))), "")
        intel, amd = any(c["vendor"] == "Intel" for c in cards), any(c["vendor"] == "AMD" for c in cards)
        return {"cpus": info.get("NCPU"), "cpu": cpu, "memory": info.get("MemTotal"), "render": cards, "dri": bool(cards), "nvidia": "nvidia" in (info.get("Runtimes") or {}), "nvidia_card": (sys / "module/nvidia").exists() or any(c["vendor"] == "NVIDIA" for c in cards),
                "quicksync": intel, "openvino": intel, "vaapi": intel or amd, "swap_limit": info.get("SwapLimit") is not False, "devices_allowed": "devices" in self.cfg.allowed_grants}

    # --- à chaud -----------------------------------------------------------
    def update(self, cid: str, u: Resources) -> dict:
        full, c, _ = self._editable(cid)
        body = {**limits(u), "PidsLimit": u.pids_limit or 4096, "RestartPolicy": restart(u)}
        r = self.d.call("POST", f"/containers/{full}/update", json_body=body)
        self.journal("réglé à chaud", "containers", c["Name"].lstrip("/"), self.reg.get("containers", full).get("instance", ""))
        return {"ok": True, "warnings": (r.get("Warnings") if isinstance(r, dict) else None) or []}

    def _link(self, x: NetLink, instance: str) -> dict:
        n = self.d.get(f"/networks/{quote(x.name)}")
        policy.check_link(n["Name"], n.get("Driver", ""), n.get("Labels"), bool(instance) and self.reg.owns("networks", n["Id"], instance=instance), x.foreign)
        if x.ip:
            policy.check_address(x.ip, [y.get("Subnet") for y in (n.get("IPAM") or {}).get("Config") or []])
        return n

    def _connect(self, full: str, n: dict, x: NetLink) -> None:
        self.d.call("POST", f"/networks/{n['Id']}/connect", json_body={"Container": full, "EndpointConfig": {"Aliases": x.aliases, **({"IPAMConfig": {"IPv4Address": x.ip}} if x.ip else {})}})

    def connect(self, cid: str, x: NetLink) -> dict:
        full, c, _ = self._editable(cid)
        inst = self.reg.get("containers", full).get("instance", "")
        n = self._link(x, inst)
        self._connect(full, n, x)
        self.journal(f"relié au réseau {n['Name']}", "containers", c["Name"].lstrip("/"), inst)
        return {"ok": True}

    def disconnect(self, cid: str, name: str) -> dict:
        full, c, _ = self._editable(cid)
        if name not in ((c.get("NetworkSettings") or {}).get("Networks") or {}):
            return {"ok": True}
        self.d.call("POST", f"/networks/{quote(name)}/disconnect", json_body={"Container": full, "Force": True})
        self.journal(f"retiré du réseau {name}", "containers", c["Name"].lstrip("/"), self.reg.get("containers", full).get("instance", ""))
        return {"ok": True}

    def can_create(self, spec: ContainerCreate, replaces: str = "") -> dict:
        """Passe tous les contrôles d'une création, sans rien créer."""
        try:
            self._check_spec(spec, replaces)
            return {"ok": True, "error": "", "grant": None}
        except PolicyError as e:
            return {"ok": False, "error": str(e), "grant": e.grant}

    # --- reprise d'un conteneur recréé par un autre outil --------------------
    def claim(self, instance: str, service: str, confirm: str) -> dict:
        """Une application de NEXUS recréée hors de NEXUS n'est plus dans son registre. La reprendre exige son nom exact."""
        self.ready()
        name = f"nexus-{instance}-{service}"[:128]
        if confirm != name:
            raise PolicyError("saisissez exactement le nom du conteneur pour confirmer")
        c = next((x for x in self.d.get("/containers/json", all=1) if x["Names"][0].lstrip("/") == name), None)
        if not c:
            raise DockerError(404, "conteneur introuvable")
        lb = c.get("Labels") or {}
        if lb.get(CORE) == "true" or not policy.is_managed(lb) or lb.get(INSTANCE) != instance:
            raise PolicyError(f"« {name} » ne porte pas les marques de cette application")
        self.reg.add("containers", c["Id"], instance=instance, service=service, name=name)
        self.firewall.write()
        self.journal("repris", "containers", name, instance)
        return {"ok": True}

    # --- conteneur externe adopté ------------------------------------------
    def external_edit(self, name: str, want: ExternalEdit) -> dict:
        """Recrée un conteneur externe avec sa nouvelle configuration. L'ancien est gardé, arrêté, et revient seul si le nouveau échoue."""
        if want.confirm != name:
            raise PolicyError("saisissez exactement le nom du conteneur pour confirmer")
        full, c, own = self._editable(name)
        if own:
            raise PolicyError("ce conteneur appartient à une application de NEXUS")
        cur, seen = self._spec(full, c, False), self._spec(full, c, True)
        keep = lambda k: getattr(want, k) if getattr(want, k) != seen[k] else cur[k]  # noqa: E731
        env = {k: cur["environment"].get(k, "") if v == MASK else v for k, v in want.environment.items()}
        cmd, ent = keep("command"), keep("entrypoint")
        if any(MASK in x for x in [*(cmd or []), *(ent or [])]):
            raise PolicyError("la commande contient une valeur masquée : saisissez-la en entier")
        old = {(m["type"], m["source"], m["target"], m["read_only"]) for m in cur["mounts"]}
        fresh = [m for m in want.mounts if (m.type, m.source, m.target, m.read_only) not in old]
        for m in fresh:
            if m.type == "volume" and m.source not in {x["source"] for x in cur["mounts"] if x["type"] == "volume"}:
                raise PolicyError("sur un conteneur externe, ajoutez un dossier du serveur plutôt qu'un nouveau volume")
        # Seul ce qui change passe devant la politique : le reste est déjà en place, choisi par son propriétaire.
        policy.check_container(self.cfg, ContainerCreate(instance="externe", service="externe", name="nexus-externe", image="busybox", command=cmd if cmd != cur["command"] else None, entrypoint=ent if ent != cur["entrypoint"] else None, ports=want.ports, dns=want.dns,
                                                         mounts=[m for m in fresh if m.type != "volume"], networks=[] if cur["network_mode"] else want.networks, grants=want.grants))
        kept = [(m["source"], not m["read_only"]) for m in cur["mounts"] if m["type"] == "bind"]
        policy.check_nested([(policy.norm(m.source), not m.read_only) for m in fresh if m.type == "bind"], [*self._binds(), *kept])
        for m in fresh:
            if m.type == "bind":
                self._share(m.source)
        links = [(x, self._link(x.model_copy(update={"foreign": True}), "")) for x in want.networks if x.name != cur["network"]]
        cfg = {k: v for k, v in (c.get("Config") or {}).items() if k not in ("Hostname", "Domainname") or cur["hostname"]}
        hc = {k: v for k, v in (c.get("HostConfig") or {}).items() if k not in ("Binds", "Mounts", "Tmpfs", "ContainerIDFile", "NanoCpus", "CpuQuota", "CpuPeriod", "Memory", "MemorySwap", "MemoryReservation", "CpusetCpus", "CpuShares", "PidsLimit")}
        tm = (c.get("HostConfig") or {}).get("Tmpfs") or {}
        cfg |= {"Env": [f"{k}={v}" for k, v in env.items()], "Cmd": cmd, "Entrypoint": ent, "User": want.user, "WorkingDir": want.working_dir, "StopTimeout": want.stop_timeout,
                "ExposedPorts": {**({} if cur["network_mode"] else cfg.get("ExposedPorts") or {}), **{f"{p.container}/{p.protocol}": {} for p in want.ports}}}
        pb: dict = {}
        for p in want.ports:
            pb.setdefault(f"{p.container}/{p.protocol}", []).append({"HostIp": p.host_ip, "HostPort": str(p.host)})
        hc |= {**limits(want), **({"PidsLimit": want.pids_limit} if want.pids_limit else {}), "RestartPolicy": restart(want), "PortBindings": pb, "ExtraHosts": want.extra_hosts, "Dns": want.dns, "DnsSearch": want.dns_search,
               "Tmpfs": {m.target: tm.get(m.target, "") for m in want.mounts if m.type == "tmpfs"},
               "Mounts": [{"Type": m.type, "Source": m.source, "Target": m.target, "ReadOnly": m.read_only} for m in want.mounts if m.type != "tmpfs"]}
        if self.d.get(f"/images/{quote(cfg['Image'], safe='/:@')}/json")["Id"] != c["Image"]:
            cfg["Image"] = c["Image"]  # l'étiquette désigne entre-temps une autre version : la configuration change, pas l'application
        body = {**cfg, "HostConfig": hc}
        if cur["network"] and cur["network"] not in ("bridge", "default"):
            body["NetworkingConfig"] = {"EndpointsConfig": {cur["network"]: {"Aliases": cur["aliases"], **({"IPAMConfig": {"IPv4Address": cur["ip"]}} if cur["ip"] else {})}}}
        if want.dry:
            return {"ok": True}
        run, bak = bool(c["State"].get("Running")), f"{name[:100]}-avant-nexus-{time.strftime('%Y%m%d-%H%M%S')}"
        with self.reg.edit() as d:
            d.setdefault("external_ops", {})[full] = {"name": name, "backup": bak, "run": run}
        self.journal("recréation demandée", "containers", name)
        try:
            if run:
                self.d.call("POST", f"/containers/{full}/stop", params={"t": 20})
            self.d.call("POST", f"/containers/{full}/rename", params={"name": bak})
            nid = self.d.call("POST", "/containers/create", params={"name": name}, json_body=body)["Id"]
            for x, n in links:
                self._connect(nid, n, x)
            if run:
                self.d.call("POST", f"/containers/{nid}/start")
                self._stays_up(nid)
        except BaseException as e:
            back = self._external_back(full)
            if not back["ok"]:
                raise DockerError(502, f"modification en échec ({e}) et RETOUR ARRIÈRE ÉCHOUÉ ({back['error']}). L'ancien conteneur est gardé sous le nom {bak}.") from e
            raise DockerError(409, f"modification annulée, l'ancien conteneur est de nouveau en place et contrôlé : {e}") from e
        with self.reg.edit() as d:
            d["external_ops"].pop(full, None)
            d["adopted"].pop(full, None)
            d["adopted"][nid] = {"name": name, "edit": True, "since": time.time()}
        with contextlib.suppress(DockerError):  # l'ancien ne doit pas repartir avec le serveur
            self.d.call("POST", f"/containers/{full}/update", json_body={"RestartPolicy": {"Name": "no"}})
        self.journal("recréé", "containers", name)
        return {"id": nid, "backup": bak}

    def _stays_up(self, cid: str, settle: float = 8, limit: float = 120) -> None:
        end, stable = time.monotonic() + limit, time.monotonic() + (settle if not self.fs_prefix else 0)
        while True:
            c = self.d.get(f"/containers/{cid}/json")
            st, health = c["State"], ((c["State"].get("Health") or {}).get("Status"))
            if not st.get("Running") or c.get("RestartCount", 0) > 1:
                raise DockerError(502, f"le conteneur s'arrête (code {st.get('ExitCode')}) : {self.d.logs(cid, tail=3)[-300:]}")
            if health == "unhealthy":
                raise DockerError(502, "le test de santé échoue")
            if time.monotonic() >= stable and health in (None, "healthy"):
                return
            if time.monotonic() > end:
                raise DockerError(502, f"le conteneur n'est pas prêt après {int(limit)} s")
            time.sleep(0.5)

    def _external_back(self, full: str) -> dict:
        """Remet l'ancien conteneur sous son nom et vérifie qu'il tourne vraiment."""
        op = self.reg.data["external_ops"].get(full)
        if not op:
            return {"ok": True, "error": ""}
        try:
            for x in self.d.get("/containers/json", all=1):
                if x["Names"][0].lstrip("/") == op["name"] and x["Id"] != full:
                    self.d.call("DELETE", f"/containers/{x['Id']}", params={"force": "true", "v": "false"})
            if self.d.get(f"/containers/{full}/json")["Name"].lstrip("/") != op["name"]:
                self.d.call("POST", f"/containers/{full}/rename", params={"name": op["name"]})
            if op["run"]:
                self.d.call("POST", f"/containers/{full}/start")
                self._stays_up(full)
        except DockerError as e:
            self.journal("retour échoué", "containers", op["name"])
            return {"ok": False, "error": str(e)}
        with self.reg.edit() as d:
            d["external_ops"].pop(full, None)
        self.journal("retour à l'ancien", "containers", op["name"])
        return {"ok": True, "error": ""}
