"""Plan d'installation : tout est vérifié et montré avant la moindre modification."""
import base64
import hashlib
import json
import re
import secrets
import string
import uuid

from . import edition, interp, netplan
from .agent import Agent, AgentError
from .compose import order
from .config import Config
from .db import DB
from .guard import Guard
from .models import Manifest, Variable
from .security import analyse

INSTANCE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
# Variables dont la valeur par défaut est un identifiant.
PUBLIC = re.compile(r"(PASS|PASSWORD|PASSWD|PWD|SECRET|SECRET_?KEY|APP_?KEY|TOKEN)$", re.I)
# Repères prudents, en Mio, faute de valeur documentée par le modèle.
EST = [(r"ollama|localai|vllm|comfyui|stable-diffusion", 8192), (r"elasticsearch|opensearch|gitlab|clickhouse|kafka", 2048), (r"mysql|mariadb|mongo|minecraft|nextcloud|jellyfin|plex|immich", 768), (r"postgres", 256), (r"redis|valkey|memcached", 64)]


class PlanError(ValueError):
    pass


def generate(v: Variable) -> str:
    if v.generator == "uuid":
        return str(uuid.uuid4())
    if v.generator == "hex":
        return secrets.token_hex((v.length + 1) // 2)[:v.length]
    if v.generator == "base64":
        return base64.b64encode(secrets.token_bytes(v.length)).decode()
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(v.length))


def nested(mounts: list[dict]) -> tuple[str, str] | None:
    """Dossiers imbriqués dont l'extérieur est modifiable : l'agent les refuse, autant le dire avant de commencer."""
    b = [(m["source"].rstrip("/"), m["read_only"]) for m in mounts if m["type"] == "bind" and not m["source"].endswith("docker.sock")]
    return next(((i, o) for i, _ in b for o, ro in b if not ro and i.startswith(o + "/")), None)


class Planner:
    def __init__(self, cfg: Config, db: DB, agent: Agent, guard: Guard):
        self.cfg, self.db, self.agent, self.guard = cfg, db, agent, guard

    def suggest_instance(self, key: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:32] or "app"
        used = {r["id"] for r in self.db.all("SELECT id FROM installs WHERE status<>'removed'")} | {c["instance"] for c in self.agent.get("/v1/containers")}
        return next(n for n in [base, *(f"{base}-{i}" for i in range(2, 999))] if n not in used)

    def build(self, m: Manifest, opts: dict, *, current: dict | None = None) -> tuple[dict, dict[str, str]]:
        """Retourne (plan affichable, valeurs secrètes comprises). current : installation à remplacer (mise à jour)."""
        checks: list[dict] = []

        def chk(level: str, text: str, code: str = "") -> None:
            checks.append({"level": level, "text": text, "code": code})
        instance = opts.get("instance") or self.suggest_instance(m.key or m.name)
        if not INSTANCE.fullmatch(instance) or instance.startswith("nexus-tool"):
            raise PlanError("nom d'installation invalide (minuscules, chiffres et tirets, 40 caractères au plus)")
        if not m.services:
            raise PlanError("ce modèle ne contient aucun service")
        for x in m.missing:
            chk("error", f"Modèle incomplet : {x}", "incomplete")
        services = order(m.services)
        info = self.agent.get("/v1/info")
        containers = self.agent.get("/v1/containers")
        names = {c["name"] for c in containers}

        # Noms et données existantes
        prev = self.db.one("SELECT * FROM installs WHERE id=?", (instance,))
        if not current:
            if prev and prev["status"] != "removed":
                chk("error", f"Une installation « {instance} » existe déjà.", "name")
            for s in services:
                if f"nexus-{instance}-{s.name}" in names:
                    chk("error", f"Le conteneur nexus-{instance}-{s.name} existe déjà.", "name")
        else:
            chk("ok", "Remplacement de l'installation existante, données conservées", "name")
        vols = sorted({x.source for s in services for x in s.mounts if x.kind == "volume"})
        existing_vols = {v["name"] for v in self.agent.get("/v1/volumes")}
        clash = [v for v in vols if f"nexus-{instance}-{v}" in existing_vols]
        data = self.agent.get(f"/v1/apps/{instance}/data")
        reuse = bool(opts.get("reuse_data")) or bool(current)
        if (clash or not data["empty"]) and not current:
            if reuse:
                chk("warn", "Les données existantes de cette application seront réutilisées, sans être effacées.", "data")
            else:
                chk("error", "Des données portant ce nom existent déjà. Choisissez un autre nom, ou cochez « réutiliser les données ».", "data")

        # Variables
        given = {str(k): str(v) for k, v in (opts.get("values") or {}).items()}
        old_values = json.loads(prev["secrets"]) if prev and (current or reuse) else {}
        values: dict[str, str] = {}
        shown = []
        for v in m.variables:
            val = given.get(v.name)
            gen = False
            if val is None or (v.type == "secret" and val == ""):
                val = old_values.get(v.name)
            if val is None:
                gen = v.type == "secret"
                val = generate(v) if gen else v.default
            if v.options and val and val not in v.options and "$" not in val:
                chk("error", f"Valeur non autorisée pour « {v.label or v.name} ».", "variable")
            if "\0" in val or len(val) > 20000:
                raise PlanError(f"valeur invalide pour {v.name}")
            if v.required and not val.strip():
                chk("error", f"À renseigner : {v.label or v.name}", "variable")
            values[v.name] = val
            if v.type == "password" and PUBLIC.search(v.name) and val and val == v.default and "$" not in val and val.strip("\"'").lower() not in ("", "true", "false"):
                chk("warn", f"« {v.label or v.name} » garde la valeur publique du modèle, connue de tous. Remplacez-la avant d'installer.", "variable")
            hidden = v.type in ("secret", "password")
            shown.append({"name": v.name, "label": v.label or v.name, "value": ("généré automatiquement" if gen else "••••••" if val else "") if hidden else val, "secret": hidden})

        # Ports
        used, visible = self.guard.used_ports(instance if current else "")
        if not visible:
            chk("warn", "Les ports du système ne sont pas visibles par NEXUS : seuls ceux de Docker sont vérifiés.", "ports")
        wanted = {str(k): v for k, v in (opts.get("ports") or {}).items()}
        ports, taken = [], set()
        custom = opts.get("custom") or {}
        moved = {n for n, x in (custom.get("services") or {}).items() if "ports" in x}  # ports choisis dans l'éditeur : contrôlés plus bas
        for s in services:
            for p in s.ports:
                key = f"{s.name}/{p.container}/{p.protocol}"
                req = wanted.get(key, "auto")
                if s.name in moved:
                    if str(req).isdigit() and int(req):
                        ports.append({"key": key, "service": s.name, "container": p.container, "protocol": p.protocol, "suggested": p.host, "host": int(req), "note": ""})
                    continue
                if req in (0, None, "", "none"):
                    ports.append({"key": key, "service": s.name, "container": p.container, "protocol": p.protocol, "suggested": p.host, "host": None, "note": "non publié"})
                    continue
                note = ""
                if req == "auto":
                    host = self.guard.free_port(p.host or p.container, p.protocol, used, taken)
                    if host is None:
                        chk("error", f"Aucun port libre pour {key}.", "ports")
                    elif p.host and host != p.host:
                        who = used.get((p.host, p.protocol))
                        note = f"port {p.host} déjà utilisé par {who[0]['who']}" if who else f"port {p.host} écarté"
                        chk("info", f"Port {p.host}/{p.protocol} remplacé par {host} ({note}).", "ports")
                else:
                    try:
                        host = int(req)
                    except (TypeError, ValueError):
                        raise PlanError(f"port invalide pour {key}") from None
                    if not 1 <= host <= 65535:
                        raise PlanError(f"port hors limites : {host}")
                    who = used.get((host, p.protocol))
                    if who:
                        chk("error", f"Le port {host}/{p.protocol} est déjà utilisé par {who[0]['who']} ({', '.join(sorted({w['family'] for w in who}))}).", "ports")
                    elif (host, p.protocol) in taken:
                        chk("error", f"Le port {host}/{p.protocol} est demandé deux fois.", "ports")
                if host:
                    taken.add((host, p.protocol))
                ports.append({"key": key, "service": s.name, "container": p.container, "protocol": p.protocol, "suggested": p.host, "host": host, "note": note})
        if not any(c["code"] == "ports" and c["level"] == "error" for c in checks):
            chk("ok", f"{len(taken)} port(s) vérifié(s), aucun conflit" if taken else "Aucun port publié sur le serveur", "ports")

        # Réseau
        network, subnet = f"nexus-{instance}", ""
        isolated = [s for s in services if s.network_mode != "host"]
        if current:
            subnet = json.loads(current["plan"])["network"].get("subnet", "")
        elif isolated:
            nets = {n["name"] for n in self.agent.get("/v1/networks")}
            if network in nets:
                chk("error", f"Le réseau {network} existe déjà.", "network")
            try:
                subnet = self.guard.free_subnet()
                chk("ok", f"Réseau dédié {subnet}, sans chevauchement avec les réseaux existants", "network")
            except RuntimeError as e:
                chk("error", str(e), "network")

        # Risques
        risk = analyse(m)
        grants = [g for g in opts.get("grants") or [] if isinstance(g, str)]
        for g in risk["grants"]:
            if g == "forbidden":
                chk("error", "Cette application demande un accès que NEXUS n'accorde jamais : " + " ".join(f["text"] for f in risk["findings"] if f["grant"] == "forbidden") + "", "risk")
            elif g not in info["allowed_grants"]:
                chk("error", f"Autorisation sensible « {g} » fermée. Un administrateur peut l'ouvrir dans le fichier .env du serveur (NEXUS_AGENT_ALLOW).", "risk")
            elif g not in grants:
                chk("error", f"Autorisation sensible « {g} » à confirmer.", "grant")
        if m.requires_gpu and not info.get("gpu"):
            chk("error", "Cette application exige une carte graphique NVIDIA, absente de ce serveur.", "gpu")
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(info.get("arch"), info.get("arch"))
        if m.architectures and arch not in {{"x86_64": "amd64"}.get(a, a) for a in m.architectures}:
            chk("error", f"Architecture {arch} non prise en charge par cette application.", "arch")

        # Résolution
        web = m.web if m.web and any(p["service"] == m.web.service and p["container"] == m.web.port and p["host"] for p in ports) else None
        web_port = next((p["host"] for p in ports if web and p["service"] == web.service and p["container"] == web.port and p["protocol"] == "tcp"), None)
        host_ip = self.cfg.host_ip or "localhost"
        env = {"NEXUS_TZ": self.cfg.timezone, "NEXUS_UID": str(self.cfg.uid), "NEXUS_GID": str(self.cfg.gid), "NEXUS_HOST": host_ip, "NEXUS_INSTANCE": instance, "NEXUS_APP_PORT": str(web_port or ""),
               "NEXUS_APP_HOSTPORT": f"{host_ip}:{web_port}" if web_port else host_ip, "NEXUS_APP_URL": f"{web.scheme if web else 'http'}://{host_ip}" + (f":{web_port}" if web_port else "")}
        resolving: list[str] = []

        def get(n: str) -> str | None:
            if n in env:
                return env[n]
            v = values.get(n)
            if v and "$" in v and n not in given and n not in resolving:
                resolving.append(n)
                try:
                    return interp.substitute(v, get)
                finally:
                    resolving.pop()
            return v

        def sub(s: str) -> str:
            try:
                return interp.substitute(s, get)
            except interp.InterpError as e:
                chk("error", str(e).capitalize(), "variable")
                return ""
        paths = {str(k): str(v) for k, v in (opts.get("paths") or {}).items() if v}
        kept = {str(k) for k in opts.get("saved_paths") or []}
        mem = {str(k): int(v) for k, v in (opts.get("memory") or {}).items() if str(v).isdigit()}
        root = f"{self.cfg.apps_root}/{instance}"
        file_paths = {f.path for f in m.files}
        specs, dirs, mounts_shown, shared = [], [], [], []
        for s in services:
            mounts = []
            for x in s.mounts:
                if x.kind == "tmpfs":
                    mounts.append({"type": "tmpfs", "target": x.target})
                    continue
                key = f"{s.name}:{x.target}"
                if x.kind == "volume":
                    src, typ = f"nexus-{instance}-{x.source}", "volume"
                elif x.kind == "host":
                    src, typ = x.source, "bind"
                elif key in paths and paths[key].rstrip("/") != f"{root}/{x.source}".rstrip("/"):
                    src, typ = paths[key].rstrip("/") or "/", "bind"
                    r = self.agent.call("POST", "/v1/folders/check", {"path": src, "instance": instance})
                    if not r["ok"]:
                        chk("error", f"{r['error'][:1].upper()}{r['error'][1:]}.", "path")
                    elif key not in kept:
                        chk("warn", f"{s.name} pourra {'lire' if x.read_only else 'lire, modifier et effacer'} tout ce que contient {src}{'' if x.read_only else ', et en changer les droits'}.", "path")
                        if r["used_by"]:
                            chk("warn", f"{src} est aussi utilisé par : {', '.join(r['used_by'])}.", "path")
                    shared.append({"path": src, "service": s.name, "key": key, "read_only": x.read_only, "personal": bool(x.user_path)})
                else:
                    paths.pop(key, None)
                    src, typ = f"{root}/{x.source}".rstrip("/"), "bind"
                    if x.source not in file_paths:
                        dirs.append({"path": src, "service": s.name})
                mounts.append({"type": typ, "source": src, "target": x.target, "read_only": x.read_only})
                mounts_shown.append({"key": key, "service": s.name, "type": typ, "source": src, "target": x.target, "read_only": x.read_only, "user_path": x.user_path, "customizable": x.kind == "app" and x.source not in file_paths})
            my = [p for p in ports if p["service"] == s.name and p["host"]]
            specs.append({
                "instance": instance, "service": s.name, "name": f"nexus-{instance}-{s.name}"[:128], "image": s.image, "command": [sub(x) for x in s.command] if s.command is not None else None,
                "entrypoint": [sub(x) for x in s.entrypoint] if s.entrypoint is not None else None, "environment": {k: sub(v) for k, v in s.environment.items()},
                "ports": [{"container": p["container"], "host": p["host"], "protocol": p["protocol"], "host_ip": self.cfg.app_bind_ip} for p in my], "mounts": mounts,
                "network": "" if s.network_mode else network, "ip": "", "network_mode": s.network_mode, "aliases": sorted({s.name, *s.aliases}), "restart": s.restart, "user": s.user, "working_dir": s.working_dir, "hostname": s.hostname,
                "privileged": s.privileged, "cap_add": s.cap_add, "cap_drop": s.cap_drop, "devices": s.devices, "security_opt": s.security_opt, "sysctls": s.sysctls, "ulimits": s.ulimits,
                "extra_hosts": [sub(x) for x in s.extra_hosts], "shm_size": s.shm_size, "memory": mem.get(s.name, 0) * 1024 * 1024 or s.memory, "init": s.init, "read_only": s.read_only, "tty": s.tty, "stdin_open": s.stdin_open,
                "healthcheck": {**s.healthcheck.model_dump(), "test": [sub(x) for x in s.healthcheck.test]} if s.healthcheck else None, "grants": [g for g in risk["grants"] if g in grants]})
        if shared and (n := nested(mounts_shown)):
            chk("error", f"Deux dossiers de l'application sont l'un dans l'autre : {n[0]} et {n[1]}. Séparez-les.", "path")
        files = [{"path": f.path, "mode": f.mode, "content": re.sub(r"\$\{(\w+)\}", lambda k: get(k[1]) if get(k[1]) is not None else k[0], f.content) if f.interpolate else f.content} for f in m.files]

        # Échanges internes et sorties vers Internet
        if subnet:
            ips = netplan.addresses(subnet, specs)
            for s in specs:
                s["ip"] = ips.get(s["service"], "")
        depends = {s.name: s.depends_on for s in services}
        choice = opts.get("internet") or "https"
        if choice not in netplan.INTERNET:
            raise PlanError("choix de sortie Internet inconnu")
        extra = sorted({int(p) for p in opts.get("internet_ports") or [] if str(p).isdigit() and 1 <= int(p) <= 65535})
        draft = None
        if custom:  # les réglages de la personne s'appliquent par-dessus le nouveau modèle
            draft = {"instance": instance, "services": specs, "depends": depends, "ports": ports, "mounts": mounts_shown, "shared": shared, "dirs": dirs, "volumes": [f"nexus-{instance}-{v}" for v in vols], "network": {"name": network, "subnet": subnet} if isolated else {},
                     "options": {"paths": paths, "saved_paths": sorted(kept & paths.keys())}, "web": {"port": web_port, "path": web.path, "scheme": web.scheme} if web_port else None}
            for x in edition.overlay(draft, custom, home=root, host_ip=self.cfg.host_ip):
                chk("warn", f"{x[:1].upper()}{x[1:]}.", "custom")
            specs, depends, ports, mounts_shown, shared, dirs = (draft[k] for k in ("services", "depends", "ports", "mounts", "shared", "dirs"))
            chk("ok", "Votre configuration personnalisée est conservée", "custom")
            for p in ports:
                if p["service"] in moved and p["host"]:
                    who = [w for w in used.get((p["host"], p["protocol"]), []) if edition.same_ip(w["ip"], p["host_ip"])]
                    if who:
                        chk("error", f"Le port {p['host']}/{p['protocol']} est déjà utilisé par {who[0]['who']}.", "ports")
        net = self.network(specs, depends, files, choice, extra)
        fw = info.get("firewall") or {}
        if net["flows"] or net["egress"]:
            if fw.get("active"):
                chk("ok", f"Pare-feu : le gardien ouvrira {len(net['flows'])} échange(s) interne(s) et {len(net['egress'])} sortie(s) Internet, et rien d'autre.", "firewall")
            elif self.guard.filtered():
                chk("warn", "Le pare-feu de ce serveur bloque les échanges entre conteneurs et le gardien de NEXUS n'est pas actif : l'installation peut échouer. Lancez « sudo sh scripts/gardien.sh » sur le serveur.", "firewall")
        for n in net["notes"]:
            chk("info", n, "network")

        # Ressources
        est = sum(next((v for rx, v in EST if re.search(rx, s.image)), 192) for s in services)
        res = self.agent.get("/v1/host")["resources"]
        need = max(est * 1024 * 1024, m.min_memory)
        if res["memory_total"]:
            free = res["memory_total"] - (res["memory_used"] or 0)
            chk("warn" if free < need else "ok", f"Mémoire estimée : {need >> 20} Mio pour {free >> 20} Mio libres" + ("" if m.min_memory else " (estimation indicative)"), "memory")
        if res["disk_free"] is not None and res["disk_free"] < 5 << 30:
            chk("warn", f"Espace disque faible : {res['disk_free'] >> 30} Gio libres.", "disk")
        present = {t for i in self.agent.get("/v1/images") for t in i["tags"]}
        images = [{"image": i, "present": i in present or f"{i}:latest" in present} for i in dict.fromkeys(s["image"] for s in specs)]
        material = json.dumps([[(s["name"], s["image"], s["ports"], s["mounts"], s["privileged"], s["cap_add"], s["devices"], s["network_mode"]) for s in specs], sorted(grants), subnet, [[f[k] for k in ("source", "target", "protocol", "port")] for f in net["flows"]], net["egress"]], sort_keys=True)
        plan = {
            "instance": instance, "name": opts.get("name") or m.name, "services": specs, "dirs": dirs, "files": files, "volumes": [f"nexus-{instance}-{v}" for v in vols], "network": {"name": network, "subnet": subnet} if isolated else {},
            "ports": ports, "mounts": mounts_shown, "variables": shown, "images": images, "risk": risk, "checks": checks, "estimate_memory": need, "reuse_data": reuse,
            "depends": depends, "net": net, "url": f"{env['NEXUS_APP_URL']}{web.path if web else ''}" if web_port else "", "web": {"port": web_port, "path": web.path, "scheme": web.scheme} if web_port else None,
            "options": {"ports": {p["key"]: p["host"] or 0 for p in ports if p["service"] not in moved} | {k: v for k, v in wanted.items() if k.split("/")[0] in moved}, "paths": paths, "grants": grants, "memory": mem, "internet": choice, "internet_ports": extra, "saved_paths": sorted(kept & paths.keys())}, "shared": shared, "ok": not any(c["level"] == "error" for c in checks), "fingerprint": hashlib.sha256(material.encode()).hexdigest()[:24], "notes": m.notes,
        }
        if current and (made := json.loads(current["plan"]).get("networks")):
            plan["networks"] = made
        if draft:
            plan |= {k: draft[k] for k in ("url", "web", "volumes", "base")}
            plan["options"] |= {"custom": custom, "saved_paths": draft["options"]["saved_paths"]}
        return plan, values

    def network(self, specs: list[dict], depends: dict, files: list[dict], choice: str, extra: list[int]) -> dict:
        """Plan réseau. Les ports déclarés par les images déjà téléchargées précisent l'analyse du modèle."""
        exposed = {}
        for i in {s["image"] for s in specs}:
            try:
                exposed[i] = self.agent.call("POST", "/v1/images/info", {"image": i})["ports"]
            except AgentError:
                pass
        net = netplan.analyse(specs, depends, files, exposed)
        mail = net.pop("mail")
        return {**net, "egress": netplan.egress(specs, choice, extra, mail), "internet": choice, "complete": len(exposed) == len({s["image"] for s in specs})}

    @staticmethod
    def public(plan: dict) -> dict:
        """Plan sans aucune valeur secrète, pour l'interface."""
        p = {k: v for k, v in plan.items() if k not in ("services", "files", "dirs", "base")}
        p["options"] = {k: v for k, v in plan["options"].items() if k != "custom"}
        p["customized"] = bool(plan["options"].get("custom"))
        p["services"] = [{"service": s["service"], "name": s["name"], "image": s["image"], "network_mode": s["network_mode"], "ip": s.get("ip", ""), "memory": s["memory"], "environment": sorted(s["environment"])} for s in plan["services"]]
        p["files"] = [f["path"] for f in plan["files"]]
        return p


__all__ = ["AgentError", "PlanError", "Planner", "generate"]
