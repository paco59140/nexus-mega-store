import ipaddress
import os
import posixpath
import secrets
import stat
from dataclasses import dataclass, field

# Autorisations sensibles que l'administrateur peut ouvrir dans .env. Tout est fermé par défaut.
KNOWN_GRANTS = {"host_network", "devices", "capabilities", "docker_socket", "privileged", "security_opt", "unknown_registry", "remote_script", "many_ports"}
# Registres publics reconnus et registres officiels d'éditeurs. Un autre registre doit être ajouté par l'administrateur.
REGISTRIES = {
    "docker.io", "index.docker.io", "registry-1.docker.io", "ghcr.io", "lscr.io", "quay.io", "gcr.io", "us-docker.pkg.dev", "registry.k8s.io", "mcr.microsoft.com", "public.ecr.aws", "cgr.dev", "registry.gitlab.com",
    "codeberg.org", "data.forgejo.org", "code.forgejo.org", "docker.elastic.co", "docker.n8n.io", "docker.gitea.com", "docker.redpanda.com", "docker.dragonflydb.io", "docker.flagsmith.com", "cr.weaviate.io", "docker.getoutline.com",
    "docker.stirlingpdf.com", "docker.flipt.io", "docker.all-hands.dev", "registry.rocket.chat", "registry.supertokens.io", "registry.cedalo.com", "budibase.docker.scarf.sh", "nvcr.io", "dhi.io",
}
# Dossiers du serveur qui ne peuvent jamais être ouverts aux applications, même par une erreur de configuration.
SYSTEM_DIRS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/overlay", "/proc", "/root", "/run", "/sbin", "/sys", "/usr", "/var")


def _csv(name: str) -> list[str]:
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


def shared_token(path: str, uid: int, gid: int) -> str:
    """Installation depuis un magasin : personne ne remplit de clé. L'agent la crée une fois, lisible par le backend seulement."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd) as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SystemExit(f"{path} n'est pas un fichier ordinaire")
        if hasattr(os, "fchown"):
            os.fchown(fd, uid, gid)
            os.fchmod(fd, 0o400)
        return f.read(200).strip()


def prepare(paths: list[str], uid: int, gid: int) -> None:
    """Un magasin crée les dossiers au nom de root : ils sont rendus au backend. Un dossier qui a déjà un autre propriétaire n'est pas touché."""
    for p in paths:
        fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_uid == 0:
                os.fchown(fd, uid, gid)
        finally:
            os.close(fd)


@dataclass
class AgentConfig:
    token: str = ""
    docker_socket: str = "/var/run/docker.sock"
    apps_root: str = "/data/apps"
    state_dir: str = "/state"
    host_net_dir: str = "/host/net"
    allowed_grants: set[str] = field(default_factory=set)
    bind_roots: list[str] = field(default_factory=list)
    bind_free: bool = False  # vrai si aucune liste n'est imposée : l'administrateur choisit, hors dossiers protégés
    protected_names: set[str] = field(default_factory=set)
    trivy_image: str = ""
    registries: set[str] = field(default_factory=lambda: set(REGISTRIES))
    guard_dir: str = "/guard"
    subnet_pool: str = "10.213.0.0/16"

    @classmethod
    def from_env(cls) -> "AgentConfig":
        token = os.environ.get("NEXUS_AGENT_TOKEN", "")
        ids = int(os.environ.get("NEXUS_APP_UID") or 1000), int(os.environ.get("NEXUS_APP_GID") or 1000)
        if not token and os.environ.get("NEXUS_TOKEN_FILE"):
            token = shared_token(os.environ["NEXUS_TOKEN_FILE"], *ids)
        prepare(_csv("NEXUS_PREPARE"), *ids)
        if len(token) < 32:
            raise SystemExit("NEXUS_AGENT_TOKEN absent ou trop court (32 caractères minimum)")
        grants = set(_csv("NEXUS_AGENT_ALLOW"))
        unknown = grants - KNOWN_GRANTS
        if unknown:
            raise SystemExit(f"NEXUS_AGENT_ALLOW contient des valeurs inconnues : {sorted(unknown)}")
        apps_root = os.environ.get("NEXUS_APPS_ROOT", cls.apps_root).rstrip("/")
        roots = []
        asked = _csv("NEXUS_AGENT_BIND_ROOTS")
        for p in asked if asked != ["aucun"] else []:
            q = posixpath.normpath(p)
            if not p.startswith("/") or ".." in p.split("/") or q in ("/", "//") or any(q == d or q.startswith(d + "/") for d in SYSTEM_DIRS) or (apps_root + "/").startswith(q + "/"):
                raise SystemExit(f"NEXUS_AGENT_BIND_ROOTS : « {p} » est un dossier système ou contient les données de toutes les applications")
            roots.append(q)
        pool = os.environ.get("NEXUS_SUBNET_POOL") or cls.subnet_pool
        try:
            n = ipaddress.ip_network(pool)
        except ValueError as e:
            raise SystemExit(f"NEXUS_SUBNET_POOL invalide : {pool}") from e
        if n.version != 4 or not n.is_private or not 8 <= n.prefixlen <= 24:
            raise SystemExit("NEXUS_SUBNET_POOL : réseau IPv4 privé entre /8 et /24 exigé")
        return cls(
            token=token,
            docker_socket=os.environ.get("NEXUS_DOCKER_SOCKET", cls.docker_socket),
            apps_root=apps_root,
            state_dir=os.environ.get("NEXUS_AGENT_STATE", cls.state_dir),
            host_net_dir=os.environ.get("NEXUS_HOST_NET", cls.host_net_dir),
            allowed_grants=grants,
            bind_roots=roots,
            bind_free=not asked,
            protected_names=set(_csv("NEXUS_PROTECTED_CONTAINERS")),
            registries=REGISTRIES | {x.lower() for x in _csv("NEXUS_AGENT_REGISTRIES")},
            guard_dir=os.environ.get("NEXUS_GUARD_DIR", cls.guard_dir),
            trivy_image=os.environ.get("NEXUS_TRIVY_IMAGE", ""),
            subnet_pool=pool,
        )
