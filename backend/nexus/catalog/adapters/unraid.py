"""Flux public « Community Applications » d'Unraid : un modèle Docker par entrée."""
import json
import re
import shlex
from collections import defaultdict
from datetime import UTC, datetime

from ...compose import Context, build, safe_name
from ...models import Manifest, Variable
from .base import Adapter, Skip, adapter, clean, https

FEED = "templates.json"
IGNORED = {"--restart", "--log-opt", "--log-driver", "--stop-timeout", "--cpus", "--cpu-shares", "--cpuset-cpus", "--label", "-l", "--name", "--pull", "--platform", "--health-cmd", "--health-interval", "--health-timeout", "--health-retries", "--health-start-period", "--oom-score-adj", "--memory-swap", "--memory-reservation", "-d", "--detach", "--network-alias", "--no-healthcheck", "--ip", "--mac-address", "--dns", "--pids-limit", "--rm"}
NEEDS = re.compile(r"postgres|mysql|mariadb|mongo|redis|valkey|database|elasticsearch|must be (running|installed)|install .{0,60}(first|before)|separate|part of the|all \w+ .{0,30}templates|mounted|docker network|backend container|api container|companion", re.I)
SOFT = re.compile(r"\boptional|no (special|external|separate|database)|not required|built[- ]in|bundled|embedded|includes? (its own|a)\b", re.I)
HOST_VAR = re.compile(r"(^|_)(DB|DATABASE|MYSQL|MARIADB|POSTGRES(QL)?|PG|MONGO(DB)?|REDIS|VALKEY|SQL)_?(HOST(NAME)?|SERVER|URL|URI|ADDR(ESS)?|DSN)$|^DATABASE_URL$|^PGHOST$", re.I)
PIECE = re.compile(r"[-_ ](db|database|postgres(ql)?\d*|mysql|mariadb|mongo(db)?|redis|valkey|worker|web|webui|ui|api|frontend|backend|nginx|proxy|celery([-_]\w+)?|cron|scheduler|queue|runner|runtime|ingester|gateway|search|minio|ml|transactor|collaborator|collector|supervisor)([-_]unraid)?$", re.I)
SITE = re.compile(r"^https?://(www\.)?(github\.com|gitlab\.com|codeberg\.org)/", re.I)


def day(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), UTC).date().isoformat() if 0 < int(ts) < 4e9 else ""
    except (TypeError, ValueError, OSError):
        return ""


def flags(line: str) -> list[tuple[str, str]]:
    """Options « docker run » : liste (option, valeur)."""
    try:
        w = shlex.split(line)
    except ValueError:
        return [("illisible", line[:60])]
    out, i, alone = [], 0, {"--init", "--read-only", "--privileged", "-t", "-i", "-it", "-d", "--rm", "--no-healthcheck", "--tty", "--interactive"}
    while i < len(w):
        k, sep, v = w[i].partition("=")
        if k.startswith("-") and not sep and k not in alone and i + 1 < len(w) and not w[i + 1].startswith("--"):
            v, i = w[i + 1], i + 1
        out.append((k, v))
        i += 1
    return out


@adapter
class Unraid(Adapter):
    format, label = "unraid", "Unraid Community Applications"

    def _load(self, tree) -> dict[str, dict]:
        if getattr(self, "_cache", (0,))[0] != id(tree):
            out = {}
            for a in json.loads(tree.read(FEED) or "{}").get("applist") or []:
                if not isinstance(a, dict) or not a.get("Repository") or a.get("Plugin") or a.get("Language") or a.get("Blacklist") or not a.get("Name"):
                    continue
                key = re.sub(r"^/tmp/GitHub/AppFeed/", "", str(a.get("TemplatePath") or a["Name"]))
                out.setdefault(key, a)
            # Une application découpée en plusieurs modèles : chaque morceau, seul, ne fonctionne pas.
            groups = defaultdict(list)
            for k, a in out.items():
                groups[(k.split("/")[0], str(a.get("Project") or "").rstrip("/").lower(), re.split(r"[-_ ]", str(a["Name"]).lower())[0])].append(a)
            for g in groups.values():
                if len(g) > 1 and any(PIECE.search(str(a["Name"])) for a in g) and len({str(a["Repository"]).split(":")[0] for a in g}) > 1:
                    for a in g:
                        a["_pieces"] = [str(x["Name"]) for x in g if x is not a]
            self._cache = (id(tree), out)
        return self._cache[1]

    def run(self, tree):
        try:
            yield from super().run(tree)
        finally:
            self._cache = (0, {})

    def entries(self, tree):
        return iter(sorted(self._load(tree)))

    def parse(self, tree, entry):
        a = self._load(tree)[entry]
        raw = str(a["Name"]).strip()
        name = re.sub(r"^(binhex|hotio|linuxserver|lsio|ich777|imagegenius|official)[-_ ]+(?=\w)", "", raw, flags=re.I).replace("---", " - ").replace("_", " ").strip() or raw
        project = str(a.get("Project") or "").strip().split()[0:1]
        project = https(project[0]) if project else ""
        desc = clean(re.sub(r"\[/?[a-z]+[^\]]{0,80}\]", " ", str(a.get("Overview") or a.get("Description") or "")))
        img = str(a["Repository"]).strip()
        svc = safe_name(re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "app")
        d: dict = {"image": img, "ports": [], "volumes": [], "environment": {}, "devices": [], "cap_add": [], "cap_drop": [], "security_opt": [], "tmpfs": [], "extra_hosts": []}
        vs, missing, notes, seen = {}, [], [], set()
        conf = a.get("Config")
        for c in (conf if isinstance(conf, list) else [conf] if isinstance(conf, dict) else []):
            at = c.get("@attributes") if isinstance(c, dict) else None
            if not at or not at.get("Type"):
                continue
            typ, tgt, req = at["Type"], str(at.get("Target") or "").strip(), at.get("Required") == "true"
            val = str(c.get("value") or at.get("Default") or "").strip()
            if typ == "Port" and tgt.isdigit():
                d["ports"].append(f"{val + ':' if val.isdigit() else ''}{tgt}/{'udp' if at.get('Mode') == 'udp' else 'tcp'}")
            elif typ == "Path" and tgt.startswith("/"):
                if not val:
                    if not req:
                        continue
                    val = f"/mnt/user/appdata/{svc}/{safe_name(tgt.strip('/').replace('/', '-'))}"
                d["volumes"].append(f"{val}:{tgt}{':ro' if str(at.get('Mode', '')).startswith('ro') else ''}")
            elif typ == "Device":
                if val or tgt:
                    d["devices"].append(val or tgt)
            elif typ == "Variable" and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,120}", tgt) and tgt not in seen:
                seen.add(tgt)
                choices = [x.strip() for x in str(at.get("Default") or "").split("|")] if "|" in str(at.get("Default") or "") else []
                value = str(c.get("value") or "").strip() or (choices[0] if choices else val)
                if tgt.upper() in ("PUID", "PGID", "UID", "GID", "TZ"):
                    d["environment"][tgt] = {"PUID": "${NEXUS_UID}", "UID": "${NEXUS_UID}", "PGID": "${NEXUS_GID}", "GID": "${NEXUS_GID}", "TZ": "${NEXUS_TZ}"}[tgt.upper()]
                    continue
                if not value and not req:
                    continue
                if HOST_VAR.search(tgt) and req and (not value or re.search(r"\[?IP\]?|192\.168\.|x\.x|your|host:", value, re.I)):
                    missing.append(f"base de données séparée requise ({tgt})")
                secret = at.get("Mask") == "true" or bool(re.search(r"PASS|SECRET|TOKEN|API_?KEY", tgt))
                vs[tgt] = Variable(name=tgt, label=clean(at.get("Name") or tgt, 200), description=clean(at.get("Description"), 500), default="" if "[IP]" in value else value, required=req, options=choices if len(choices) > 1 and all(choices) else [],
                                   type="select" if len(choices) > 1 and all(choices) else "password" if secret else "text")
                d["environment"][tgt] = f"${{{tgt}}}"
        net = str(a.get("Network") or "bridge").strip()
        if net == "host":
            d["network_mode"] = "host"
        elif net == "none":
            d["network_mode"] = "none"
        elif net.startswith("container:"):
            missing.append("réseau partagé avec un autre conteneur")
        elif net not in ("bridge", "None", "br0", "") :
            missing.append(f"réseau Docker partagé avec d'autres modèles : {net[:40]}")
        d["privileged"] = str(a.get("Privileged")) == "true"
        for k, v in flags(str(a.get("ExtraParams") or "")):
            if k in ("--cap-add", "--cap-drop", "--security-opt"):
                d[k[2:].replace("-", "_")].append(v)
            elif k == "--device":
                d["devices"].append(v)
            elif k == "--tmpfs":
                d["tmpfs"].append(v)
            elif k == "--add-host":
                d["extra_hosts"].append(v)
            elif k in ("--shm-size", "--user", "-u", "--hostname", "-h", "--entrypoint", "--runtime", "--workdir", "-w"):
                d[{"--shm-size": "shm_size", "-u": "user", "-h": "hostname", "--workdir": "working_dir", "-w": "working_dir"}.get(k, k[2:])] = v
            elif k in ("--memory", "-m"):
                d["mem_limit"] = v
            elif k == "--gpus":
                d["gpus"] = v
            elif k in ("--init", "--read-only", "--privileged"):
                d[k[2:].replace("-", "_")] = v != "false"
            elif k == "--sysctl":
                d.setdefault("sysctls", []).append(v)
            elif k in ("--pid", "--ipc", "--uts", "--userns") and v == "host":
                d[{"--userns": "userns_mode"}.get(k, k[2:])] = "host"
            elif k in ("-e", "--env") and "=" in v:
                d["environment"].setdefault(*v.split("=", 1))
            elif k in ("-t", "--tty"):
                d["tty"] = True
            elif k in ("-v", "--volume") and ":" in v:
                d["volumes"].append(v)
            elif k in ("-p", "--publish"):
                d["ports"].append(v)
            elif k not in IGNORED:
                missing.append(f"option Docker non prise en charge : {k[:40]}")
        if a.get("PostArgs"):
            d["command"] = str(a["PostArgs"])
        if a.get("_pieces"):
            missing.append("application en plusieurs modèles séparés, à installer ensemble : " + ", ".join(a["_pieces"][:6]))
        elif re.search(r"[-_ ](db|postgres(ql)?|redis|mariadb|mysql|mongodb)$", raw, re.I) and "/" not in raw:
            notes.append("base de données destinée à une autre application")
        need = clean(a.get("Requires"), 400)
        if need and need.lower() != "none":
            (missing if NEEDS.search(need) and not SOFT.search(need) else notes).append(f"prérequis indiqué par l'auteur : {' '.join(need.split())[:300]}")
        ui = re.search(r"\[PORT:(\d+)\](/[^\s\"'<>]*)?", str(a.get("WebUI") or ""))
        appdata = re.compile(r"^/mnt/(?:user|cache|disk\d+|\w+)/appdata/?[^/]*(?:/(.*))?$", re.I)
        tag = img.split("@")[0].rsplit("/", 1)[-1].partition(":")[2]
        lic = a.get("License")
        m = build({"services": {svc: d}}, Context(variables=vs, app_path=lambda p: (appdata.match(p)[1] or "data") if appdata.match(p) else None, web=(svc, int(ui[1])) if ui else None),
                  key=svc, name=name, description=desc, categories=[str(x) for x in a.get("CategoryList") or [] if x not in ("Tools-Utilities", "Other", "Tools", "Tools-System")], logo=https(a.get("Icon")), repository=project if SITE.match(project) else "", website="" if SITE.match(project) else project,
                  version=tag, license=clean(lic, 60) if isinstance(lic, str) else "", template_url=https(a.get("TemplateURL")), documentation=https(a.get("ReadMe")) or https(a.get("Support")), released=day(a.get("LastUpdate")), pulls=int(a["downloads"]) if str(a.get("downloads", "")).isdigit() else 0)
        if m.web and str(a.get("WebUI", "")).startswith("https://"):
            m.web.scheme = "https"
        if m.web and ui and ui[2]:
            m.web.path = ui[2]
        m.deprecated = m.deprecated or bool(a.get("Deprecated"))
        m.missing = list(dict.fromkeys([*m.missing, *missing]))
        m.notes += notes + ([f"note des modérateurs Unraid : {clean(a['ModeratorComment'], 300)}"] if a.get("ModeratorComment") else [])
        if not m.services:
            raise Skip
        return m


@adapter
class Awesome(Adapter):
    """awesome-selfhosted-data : fiches de découverte. Jamais installables par elles-mêmes."""
    format, label = "awesome", "Awesome-Selfhosted (découverte)"
    sparse = ["/software/*.yml"]

    def entries(self, tree):
        return iter(tree.match(r"software/[^/]+\.ya?ml"))

    def parse(self, tree, entry):
        from ...compose import load_yaml
        d = load_yaml(tree.read(entry) or "")
        rel = d.get("current_release") or {}
        return Manifest(key=entry.split("/")[-1].rsplit(".", 1)[0], name=str(d["name"]), description=clean(d.get("description")), categories=[str(x) for x in d.get("tags") or []], license=", ".join(str(x) for x in d.get("licenses") or [])[:200],
                        website=https(d.get("website_url")), repository=https(d.get("source_code_url")), logo=https(d.get("icon_url")), template_url=tree.file_url(entry), version=str(rel.get("tag") or ""), released=str(rel.get("published_at") or d.get("updated_at") or "")[:10],
                        stars=int(d.get("stargazers_count") or 0), archived=d.get("archived") is True, missing=["fiche de découverte : aucun modèle d'installation dans cette source"])


@adapter
class TrueNAS(Adapter):
    """Catalogue TrueNAS : métadonnées seulement. Ses modèles dépendent d'une bibliothèque propre à TrueNAS."""
    format, label = "truenas", "TrueNAS Apps (métadonnées)"
    sparse = ["/ix-dev/*/*/app.yaml"]

    def entries(self, tree):
        return iter(tree.match(r"ix-dev/[^/]+/[^/]+/app\.yaml"))

    def parse(self, tree, entry):
        from ...compose import load_yaml
        if entry.split("/")[1] in ("dev", "test"):
            raise Skip
        d = load_yaml(tree.read(entry) or "")
        src = [https(x) for x in d.get("sources") or []]
        return Manifest(key=str(d["name"]), name=str(d.get("title") or d["name"]), description=clean(d.get("description")), categories=[str(x) for x in d.get("categories") or []], website=https(d.get("home")), logo=https(d.get("icon")), version=str(d.get("app_version") or ""),
                        repository=next((x for x in src if SITE.match(x)), ""), template_url=tree.file_url(entry), missing=["modèle propre à TrueNAS, non convertible"])
