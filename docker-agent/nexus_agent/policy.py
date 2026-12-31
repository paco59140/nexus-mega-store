"""Politique de l'agent : appliquée quoi que demande le backend."""
import ipaddress
import posixpath
import re

from .config import SYSTEM_DIRS, AgentConfig
from .models import ContainerCreate

MANAGED = "com.nexus.managed"
INSTANCE = "com.nexus.instance"
SERVICE = "com.nexus.service"
CORE = "com.nexus.core"
OWNER = "com.nexus.owner"

# Capacités accordées par défaut par Docker : les redemander n'ajoute aucun droit.
DEFAULT_CAPS = {
    "CHOWN", "DAC_OVERRIDE", "FSETID", "FOWNER", "MKNOD", "NET_RAW", "SETGID", "SETUID",
    "SETFCAP", "SETPCAP", "NET_BIND_SERVICE", "SYS_CHROOT", "KILL", "AUDIT_WRITE",
}
SAFE_SYSCTL = re.compile(r"^net\.[a-z0-9_.-]+$")
REMOTE_SCRIPT = re.compile(r"(curl|wget)[^|;&]*\|\s*(sudo\s+)?(ba|z|a|da)?sh\b|base64\s+(-d|--decode)[^|]*\|\s*(ba|z|a|da)?sh\b|(ba|z|a|da)?sh\s+(-c\s+[\"']?\$|<)\(\s*(curl|wget)", re.I)
READONLY_HOST_FILES = {"/etc/localtime", "/etc/timezone"}
# Refus définitifs : aucune autorisation ne les ouvre, car chacun donne le contrôle du serveur ou de ses disques.
NEVER_CAPS = {"ALL", "SYS_MODULE", "SYS_RAWIO", "SYS_BOOT", "DAC_READ_SEARCH", "BPF", "MAC_ADMIN", "MAC_OVERRIDE"}
NEVER_DEVICES = re.compile(r"^/dev($|/(sd|hd|vd|xvd|nvme|mmcblk|md|dm-|loop|sg|bsg|mem$|kmem$|port$|kmsg$|mapper|disk|block|zvol|raw|watchdog|cpu|nst|st\d|vfio|pts|shm|mqueue))")
# Étiquettes lues par d'autres outils : une application ne doit pas se faire passer pour un autre projet ni ouvrir une route ailleurs.
FOREIGN_LABELS = re.compile(r"^(com\.docker\.|io\.docker\.|traefik\.|com\.centurylinklabs\.|io\.portainer|runtipi\.|cosmos[-.]|caddy|homepage\.|com\.ugreen|ugos|org\.nexus)", re.I)
SYSTEM_NAMES = re.compile(r"^(ugos|ugreen|ug[_-]|portainer|homedock|runtipi|tipi|cosmos|tailscale)", re.I)


class PolicyError(Exception):
    def __init__(self, message: str, grant: str | None = None):
        super().__init__(message)
        self.grant = grant


def norm(path: str) -> str:
    if "\0" in path or not path.startswith("/"):
        raise PolicyError(f"chemin invalide : {path!r}")
    if ".." in path.split("/"):
        raise PolicyError(f"traversée de chemin refusée : {path!r}")
    return posixpath.normpath("/" + path.lstrip("/"))


def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def app_dir(cfg: AgentConfig, instance: str) -> str:
    return f"{cfg.apps_root}/{instance}"


def registry_host(image: str) -> str:
    first, sep, _ = image.partition("/")
    return first.lower() if sep and ("." in first or ":" in first or first == "localhost") else "docker.io"


def check_registry(cfg: AgentConfig, image: str) -> None:
    h = registry_host(image)
    if h not in cfg.registries and "unknown_registry" not in cfg.allowed_grants:
        raise PolicyError(f"registre d'images inconnu : {h}. Un administrateur peut l'ajouter dans NEXUS_AGENT_REGISTRIES.", "unknown_registry")


def check_container(cfg: AgentConfig, spec: ContainerCreate) -> None:
    def need(grant: str, why: str) -> None:
        if grant not in cfg.allowed_grants:
            raise PolicyError(f"{why} : interdit par la politique de l'agent (NEXUS_AGENT_ALLOW ne contient pas « {grant} »)", grant)
        if grant not in spec.grants:
            raise PolicyError(f"{why} : confirmation explicite « {grant} » manquante", grant)

    if not spec.name.startswith("nexus-"):
        raise PolicyError("le nom des conteneurs gérés doit commencer par « nexus- »")
    if registry_host(spec.image) not in cfg.registries:
        need("unknown_registry", f"registre d'images inconnu ({registry_host(spec.image)})")
    if REMOTE_SCRIPT.search(" ".join([*(spec.entrypoint or []), *(spec.command or [])])):
        need("remote_script", "téléchargement puis exécution d'un script distant")
    if len(spec.ports) > 30:
        need("many_ports", f"exposition de {len(spec.ports)} ports")
    if spec.privileged:
        need("privileged", "mode privilégié")
    if spec.network_mode == "host":
        need("host_network", "réseau Host")
    for k in spec.labels:
        if FOREIGN_LABELS.match(k):
            raise PolicyError(f"étiquette réservée à un autre outil : {k}")
    if spec.devices:
        for d in spec.devices:
            if not re.fullmatch(r"/dev/[\w./-]+(:/dev/[\w./-]+)?(:[rwm]{1,3})?", d) or ".." in d:
                raise PolicyError(f"périphérique invalide : {d!r}")
            if NEVER_DEVICES.match(posixpath.normpath(d.split(":")[0])):
                raise PolicyError(f"accès direct à un disque ou à la mémoire du serveur refusé : {d.split(':')[0]}")
        need("devices", "accès aux périphériques")
    extra = {c.upper().removeprefix("CAP_") for c in spec.cap_add} - DEFAULT_CAPS
    if extra & NEVER_CAPS:
        raise PolicyError(f"capacités Linux jamais accordées : {sorted(extra & NEVER_CAPS)}")
    if extra:
        need("capabilities", f"capacités Linux sensibles {sorted(extra)}")
    for opt in spec.security_opt:
        if opt.replace("=", ":") not in ("no-new-privileges:true", "no-new-privileges"):
            need("security_opt", f"option de sécurité {opt!r}")
    for k in spec.sysctls:
        if not SAFE_SYSCTL.match(k):
            raise PolicyError(f"sysctl refusé : {k}")
    if spec.sysctls and spec.network_mode == "host":
        raise PolicyError("sysctl réseau refusé en mode Host : il modifierait le serveur")
    for p in spec.ports:
        if p.host_ip:
            try:
                ipaddress.ip_address(p.host_ip)
            except ValueError as e:
                raise PolicyError(f"adresse d'écoute invalide : {p.host_ip!r}") from e
    if spec.gpus:
        need("devices", "accès à la carte graphique")
    for ip in spec.dns:
        try:
            ipaddress.ip_address(ip)
        except ValueError as e:
            raise PolicyError(f"serveur DNS invalide : {ip!r}") from e
    for g in spec.group_add:
        if not re.fullmatch(r"\d{1,10}|[a-z_][a-z0-9_-]{0,31}", g):
            raise PolicyError(f"groupe invalide : {g!r}")
    if spec.networks and spec.network_mode:
        raise PolicyError("des réseaux supplémentaires sont incompatibles avec le réseau du serveur ou l'absence de réseau")
    for m in spec.mounts:
        t = norm(m.target)
        if t == "/" or under(t, "/proc"):
            raise PolicyError(f"emplacement refusé dans le conteneur : {t}")
        if m.type == "volume":
            if not m.source.startswith(f"nexus-{spec.instance}-"):
                raise PolicyError(f"volume hors de l'application : {m.source!r}")
        elif m.type == "bind":
            src = norm(m.source)
            if src in ("/var/run/docker.sock", "/run/docker.sock"):
                need("docker_socket", "montage du socket Docker")
                continue
            if src in READONLY_HOST_FILES and m.read_only:
                continue
            if under(src, app_dir(cfg, spec.instance)):
                continue
            share_root(cfg, src)


# Dossiers où d'autres outils rangent les données et les secrets de leurs services.
SERVICE_DIRS = {"docker", "appdata", "containers", "containerd", "stacks", "compose", "portainer", "appstore", "casaos", "runtipi", "cosmos"}


def share_root(cfg: AgentConfig, path: str) -> str:
    """Dossier partagé qui contient ce chemin, ou refus. Sans liste imposée, tout dossier est permis sauf ceux qui sont protégés."""
    p = norm(path)
    # La racine des autres applications n'est jamais accessible, même via BIND_ROOTS.
    if under(p, cfg.apps_root) or under(cfg.apps_root, p):
        raise PolicyError(f"accès aux données d'une autre application refusé : {p}")
    root = next((r for r in sorted(cfg.bind_roots, key=len, reverse=True) if under(p, r)), "")
    if root:
        return root
    if not cfg.bind_free:
        raise PolicyError(f"dossier hors de la liste imposée sur ce serveur (NEXUS_AGENT_BIND_ROOTS) : {p}")
    parts = p.strip("/").split("/")
    if any(under(p, d) for d in SYSTEM_DIRS):
        raise PolicyError(f"dossier du système refusé : {p}")
    if len(parts) < 2:
        raise PolicyError(f"« {p} » est un volume entier : choisissez un dossier à l'intérieur")
    if any(x[0] in ".@#" or x == "lost+found" for x in parts):
        raise PolicyError(f"dossier caché ou réservé au système refusé : {p}")
    if any(x.lower() in SERVICE_DIRS for x in parts[:3]):
        raise PolicyError(f"ce dossier contient les données d'autres services Docker : {p}")
    home = cfg.apps_root.rsplit("/", 1)[0]
    if home.count("/") > 1 and (under(p, home) or under(home, p)):
        raise PolicyError(f"dossier de NEXUS refusé : {p}")
    return "/" + "/".join(parts[:2])


def check_folder(cfg: AgentConfig, instance: str, path: str) -> tuple[str, str]:
    """Nouveau dossier de données d'une application : (dossier autorisé qui le contient, chemin relatif)."""
    p = norm(path)
    home = app_dir(cfg, instance)
    if under(p, home) and p != home:
        return home, p[len(home) + 1:]
    root = share_root(cfg, p)
    return root, p[len(root):].strip("/")


def check_nested(mounts: list[tuple[str, bool]], others: list[tuple[str, bool]] = ()) -> None:
    """mounts, others : (dossier du serveur, écriture permise). Refuse un dossier monté à l'intérieur d'un autre dossier modifiable.

    Celui qui écrit dans le parent peut remplacer le sous-dossier par un lien. Docker relance le conteneur seul, suit le lien,
    et donne accès à n'importe quel dossier du serveur. Reproduit avec un vrai Docker le 29/12/2026."""
    allm = [*mounts, *others]
    for a, writable in mounts:
        for b, w in allm:
            if a != b and ((w and under(a, b)) or (writable and under(b, a))):
                inner, outer = (a, b) if under(a, b) else (b, a)
                raise PolicyError(f"dossiers imbriqués refusés : {inner} est monté à l'intérieur de {outer}, modifiable par une application")


def check_subnet(subnet: str, pool: str = "10.213.0.0/16", used: list[str] = ()) -> None:
    try:
        n = ipaddress.ip_network(subnet)
    except ValueError as e:
        raise PolicyError(f"sous-réseau invalide : {subnet!r}") from e
    if n.version != 4 or not n.is_private or not 16 <= n.prefixlen <= 29:
        raise PolicyError("sous-réseau IPv4 privé entre /16 et /29 exigé")
    if not n.subnet_of(ipaddress.ip_network(pool)):
        raise PolicyError(f"sous-réseau hors de la plage réservée à NEXUS ({pool}) : {subnet}")
    for u in used:
        x = ipaddress.ip_network(u, strict=False)
        if x.version == 4 and x.overlaps(n):
            raise PolicyError(f"le sous-réseau {subnet} chevauche un réseau existant : {u}")


def check_address(ip: str, subnets: list) -> None:
    try:
        a = ipaddress.ip_address(ip)
        ok = any(s and a in ipaddress.ip_network(s) and a not in (ipaddress.ip_network(s)[0], ipaddress.ip_network(s)[1], ipaddress.ip_network(s)[-1]) for s in subnets)
    except ValueError:
        ok = False
    if not ok:
        raise PolicyError(f"adresse hors du réseau de l'application : {ip!r}")


def check_link(name: str, driver: str, labels: dict | None, own: bool, foreign: bool) -> None:
    """Réseau existant auquel une application peut être reliée. Son contenu et ses réglages ne sont jamais modifiés."""
    if (labels or {}).get(CORE) == "true" or name.startswith("nexus-core"):
        raise PolicyError(f"« {name} » est un réseau interne de NEXUS")
    if name in ("bridge", "host", "none", "ingress", "docker_gwbridge") or driver != "bridge":
        raise PolicyError(f"« {name} » ne peut pas être partagé avec une application (pilote {driver or 'inconnu'})")
    if not own and not foreign:
        raise PolicyError(f"« {name} » appartient à une autre application : confirmation explicite manquante", "foreign_network")


def is_managed(labels: dict | None) -> bool:
    return (labels or {}).get(MANAGED) == "true"


def classify(cfg: AgentConfig, name: str, labels: dict, adopted: bool, owned: bool) -> dict:
    """Classe un conteneur et dit ce que NEXUS peut en faire. owned vient du registre interne, jamais des étiquettes."""
    project = labels.get("com.docker.compose.project", "")
    if labels.get(CORE) == "true":
        kind, manager = "protected", "NEXUS (cœur)"
    elif owned:
        kind, manager = "managed", "NEXUS"
    else:
        wd = (labels.get("com.docker.compose.project.working_dir", "") + " " + project + " " + name).lower()
        manager = next((label for key, label in (
            ("homedock", "HomeDock"), ("runtipi", "Runtipi"), ("tipi", "Runtipi"), ("cosmos", "Cosmos"),
            ("portainer", "Portainer"), ("casaos", "CasaOS"), ("ugos", "UGOS"), ("ugreen", "UGOS")) if key in wd), "")
        if any(k.startswith("cosmos-") for k in labels):
            manager = "Cosmos"
        if any(k.startswith("runtipi.") for k in labels):
            manager = "Runtipi"
        if name in cfg.protected_names:
            kind = "protected"
        elif manager == "UGOS" or SYSTEM_NAMES.match(name):
            kind = "system"
        elif project:
            kind, manager = "stack", manager or "Docker Compose"
        elif manager:
            kind = "external"
        else:
            kind, manager = "unidentified", "Inconnu (script manuel ou autre outil)"
    if kind != "managed" and is_managed(labels):
        manager = "Étiquette NEXUS absente du registre"
    is_adopted = adopted and kind not in ("protected", "system", "managed")
    return {
        "kind": kind, "manager": manager, "stack": project, "adopted": is_adopted,
        "can_control": kind == "managed" or is_adopted, "can_remove": kind == "managed",
        "can_adopt": kind in ("stack", "external", "unidentified") and not is_adopted,
    }
