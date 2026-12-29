"""NEXUS SECURITY SCANNER : analyse statique, expliquée, d'un manifeste."""
import posixpath
import re

from .models import Manifest, image_registry

LEVELS = ["low", "moderate", "high", "critical"]
LABELS = {"low": "Faible", "moderate": "Modéré", "high": "Élevé", "critical": "Critique", "unknown": "Inconnu"}
SOFT_CAPS = {"CHOWN", "DAC_OVERRIDE", "FSETID", "FOWNER", "MKNOD", "NET_RAW", "SETGID", "SETUID", "SETFCAP", "SETPCAP", "NET_BIND_SERVICE", "SYS_CHROOT", "KILL", "AUDIT_WRITE"}
HARD_CAPS = {"SYS_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_RAWIO", "ALL", "DAC_READ_SEARCH", "BPF", "SYS_BOOT"}
# Même liste que l'agent, qui applique le refus lui-même (égalité vérifiée par les tests).
REGISTRIES = {
    "docker.io", "index.docker.io", "registry-1.docker.io", "ghcr.io", "lscr.io", "quay.io", "gcr.io", "us-docker.pkg.dev", "registry.k8s.io", "mcr.microsoft.com", "public.ecr.aws", "cgr.dev", "registry.gitlab.com",
    "codeberg.org", "data.forgejo.org", "code.forgejo.org", "docker.elastic.co", "docker.n8n.io", "docker.gitea.com", "docker.redpanda.com", "docker.dragonflydb.io", "docker.flagsmith.com", "cr.weaviate.io", "docker.getoutline.com",
    "docker.stirlingpdf.com", "docker.flipt.io", "docker.all-hands.dev", "registry.rocket.chat", "registry.supertokens.io", "registry.cedalo.com", "budibase.docker.scarf.sh", "nvcr.io", "dhi.io",
}
REMOTE_SCRIPT = re.compile(r"(curl|wget)[^|;&]*\|\s*(sudo\s+)?(ba|z|a|da)?sh\b|base64\s+(-d|--decode)[^|]*\|\s*(ba|z|a|da)?sh\b|(ba|z|a|da)?sh\s+(-c\s+[\"']?\$|<)\(\s*(curl|wget)", re.I)
MAX_PORTS = 30
# Mêmes listes que l'agent, qui refuse lui-même (égalité vérifiée par les tests).
NEVER_CAPS = {"ALL", "SYS_MODULE", "SYS_RAWIO", "SYS_BOOT", "DAC_READ_SEARCH", "BPF", "MAC_ADMIN", "MAC_OVERRIDE"}
NEVER_DEVICES = re.compile(r"^/dev($|/(sd|hd|vd|xvd|nvme|mmcblk|md|dm-|loop|sg|bsg|mem$|kmem$|port$|kmsg$|mapper|disk|block|zvol|raw|watchdog|cpu|nst|st\d|vfio|pts|shm|mqueue))")
SECRET = re.compile(r"(PASS(WORD|WD)?|SECRET|TOKEN|API_?KEY|PRIVATE_KEY)$", re.I)
OLD = re.compile(r"(^|/)(postgres|mysql|mariadb|redis|mongo|node|python|php|nginx|elasticsearch):(\d+)(?:\.(\d+))?")
# Branches dont le support communautaire est terminé (vérifié en décembre 2026).
EOL = {"postgres": 13, "mysql": 7, "redis": 6, "mongo": 6, "node": 20, "elasticsearch": 7}


def nested(m: Manifest) -> tuple[str, str] | None:
    """Premier dossier de l'application monté à l'intérieur d'un autre dossier modifiable de la même application."""
    own = [(posixpath.normpath("/" + x.source), x.read_only) for s in m.services for x in s.mounts if x.kind == "app"]
    return next(((a, b) for a, _ in own for b, ro in own if a != b and not ro and a.startswith(b.rstrip("/") + "/")), None)


def analyse(m: Manifest) -> dict:
    f: list[dict] = []

    def add(level: str, code: str, text: str, service: str = "", grant: str = "") -> None:
        f.append({"level": level, "code": code, "text": text, "service": service, "grant": grant})
    for s in m.services:
        n = s.name
        if s.privileged:
            add("critical", "privileged", "Mode privilégié : le conteneur peut prendre le contrôle du serveur.", n, "privileged")
        if s.network_mode == "host":
            add("high", "host_network", "Réseau Host : le conteneur utilise directement le réseau du serveur.", n, "host_network")
        for x in s.mounts:
            if x.kind != "host":
                continue
            if x.source.endswith("docker.sock"):
                add("critical", "docker_socket", "Accès au socket Docker : équivaut à un accès administrateur complet au serveur, même en lecture seule.", n, "docker_socket")
            elif x.source == "/":
                add("critical", "host_root", "Montage de la racine du système.", n, "forbidden")
            elif x.source in ("/etc/localtime", "/etc/timezone") and x.read_only:
                continue
            else:
                add("high", "host_path", f"Accès à un dossier système du serveur : {x.source}", n, "forbidden")
        for c in s.cap_add:
            c = c.upper().removeprefix("CAP_")
            if c in NEVER_CAPS:
                add("critical", "capability", f"Capacité Linux jamais accordée : {c}", n, "forbidden")
            elif c not in SOFT_CAPS:
                add("critical" if c in HARD_CAPS else "high", "capability", f"Capacité Linux sensible : {c}", n, "capabilities")
        raw = [d for d in s.devices if NEVER_DEVICES.match(posixpath.normpath(d.split(":")[0]))]
        if raw:
            add("critical", "raw_device", f"Accès direct à un disque ou à la mémoire du serveur, jamais accordé : {', '.join(raw[:4])}", n, "forbidden")
        if s.devices:
            add("high", "devices", f"Accès à des périphériques du serveur : {', '.join(s.devices[:6])}", n, "devices")
        for o in s.security_opt:
            if not o.startswith("no-new-privileges"):
                add("high", "security_opt", f"Protection modifiée : {o}", n, "security_opt")
        reg = image_registry(s.image)
        if reg not in REGISTRIES:
            add("high", "unknown_registry", f"Image d'un registre non reconnu : {reg}. L'administrateur doit l'accepter avant toute installation.", n, "unknown_registry")
        tag = s.image.rsplit("/", 1)[-1]
        if "@" not in s.image and (":" not in tag or tag.endswith((":latest", ":main", ":master", ":nightly", ":edge", ":develop"))):
            add("moderate", "floating_tag", f"Version d'image non figée ({tag}) : le contenu peut changer sans prévenir.", n)
        old = OLD.search(s.image.split("@")[0])
        if old and old[2] in EOL and int(old[3]) <= EOL[old[2]] and not (old[2] == "mysql" and int(old[3]) == 8):
            add("moderate", "outdated", f"Image ancienne, branche plus maintenue : {old[2]} {old[3]}", n)
        for k, v in s.environment.items():
            if SECRET.search(k) and v and "$" not in v and v.lower() not in ("true", "false", "none", "null", "0", "1"):
                add("moderate", "plain_secret", f"Secret écrit en clair dans le modèle : {k} (valeur publique, à changer)", n)
        txt = " ".join([*(s.command or []), *(s.entrypoint or [])])
        if REMOTE_SCRIPT.search(txt):
            add("high", "suspicious_script", "La commande de démarrage télécharge et exécute un script distant.", n, "remote_script")
        if len(s.ports) > 15:
            add("moderate", "many_ports", f"Exposition réseau étendue : {len(s.ports)} ports.", n, "many_ports" if len(s.ports) > MAX_PORTS else "")
        if any(p.container in (5432, 3306, 6379, 27017, 9200, 1433) and p.host for p in s.ports) and len(m.services) > 1:
            add("moderate", "exposed_database", "Base de données publiée sur le réseau du serveur.", n)
    if x := nested(m):
        add("critical", "nested_mount", f"Dossier « {x[0]} » monté à l'intérieur de « {x[1]} », modifiable par l'application : un lien posé là donnerait accès au serveur.", "", "forbidden")
    level = max((x["level"] for x in f), key=LEVELS.index, default="low")
    if not m.services:
        level = "unknown"
    return {"level": level, "label": LABELS[level], "findings": f, "grants": sorted({x["grant"] for x in f if x["grant"]})}


def state(m: Manifest, risk: dict, server: dict | None) -> str:
    if m.deprecated:
        return "deprecated"
    if any("accès direct au système hôte" in x for x in m.missing) or {"forbidden", "privileged", "docker_socket"} & set(risk["grants"]):
        return "blocked"
    if not m.services:
        return "metadata" if m.description else "discovered"
    if m.missing:
        return "incomplete"
    archs = {{"x86_64": "amd64", "x86-64": "amd64", "aarch64": "arm64", "armv8": "arm64"}.get(a.lower().split("/")[-1], a.lower().split("/")[-1]) for a in m.architectures}
    if server:
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(server.get("arch", ""), server.get("arch", ""))
        if archs and arch not in archs:
            return "incompatible"
        if m.requires_gpu and not server.get("gpu"):
            return "incompatible"
        if m.min_memory and server.get("memory") and m.min_memory > server["memory"]:
            return "incompatible"
        if archs:
            return "compatible"
    return "valid"
