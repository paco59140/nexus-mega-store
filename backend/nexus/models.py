"""Modèle normalisé d'une application (manifeste NEXUS)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

VarType = Literal["text", "password", "secret", "select", "bool", "number", "path", "email", "url"]
# États exigés par le cahier des charges, du moins avancé au plus avancé.
STATES = {
    "discovered": "Référence découverte", "metadata": "Métadonnées importées", "incomplete": "Modèle incomplet",
    "valid": "Modèle syntaxiquement valide", "compatible": "Modèle compatible avec le serveur",
    "tested": "Installation testée", "verified": "Application opérationnelle vérifiée",
    "incompatible": "Application incompatible", "deprecated": "Application dépréciée", "blocked": "Application bloquée pour raison de sécurité",
}
INSTALLABLE = ("valid", "compatible", "tested", "verified")


def image_registry(image: str) -> str:
    first, sep, _ = image.partition("/")
    return first.lower() if sep and "$" not in first and ("." in first or ":" in first or first == "localhost") else "docker.io"


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Variable(M):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,120}$")
    label: str = ""
    description: str = ""
    type: VarType = "text"
    default: str = ""
    required: bool = False
    options: list[str] = []
    # Pour type=secret : valeur aléatoire générée à l'installation.
    generator: Literal["", "hex", "alnum", "base64", "uuid"] = ""
    length: int = Field(default=32, ge=1, le=512)


class PortSpec(M):
    container: int = Field(ge=1, le=65535)
    host: int | None = Field(default=None, ge=1, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    description: str = ""


class MountSpec(M):
    # app : dossier de l'application ; volume : volume Docker nommé ; host : chemin du serveur.
    kind: Literal["app", "volume", "host", "tmpfs"]
    source: str = ""
    target: str = Field(pattern=r"^/")
    read_only: bool = False
    # Chemin utilisateur d'origine (médiathèque…) que l'on peut remplacer à l'installation.
    user_path: str = ""


class Health(M):
    test: list[str]
    interval: float = 30
    timeout: float = 30
    retries: int = 3
    start_period: float = 0


class ServiceSpec(M):
    name: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
    image: str
    command: list[str] | None = None
    entrypoint: list[str] | None = None
    environment: dict[str, str] = {}
    ports: list[PortSpec] = []
    mounts: list[MountSpec] = []
    depends_on: dict[str, str] = {}
    aliases: list[str] = []
    healthcheck: Health | None = None
    restart: Literal["no", "always", "unless-stopped", "on-failure"] = "unless-stopped"
    network_mode: Literal["", "host", "none"] = ""
    user: str = ""
    working_dir: str = ""
    hostname: str = ""
    privileged: bool = False
    cap_add: list[str] = []
    cap_drop: list[str] = []
    devices: list[str] = []
    security_opt: list[str] = []
    sysctls: dict[str, str] = {}
    ulimits: dict[str, list[int]] = {}
    extra_hosts: list[str] = []
    shm_size: int = 0
    memory: int = 0
    init: bool = False
    read_only: bool = False
    tty: bool = False
    stdin_open: bool = False


class FileSpec(M):
    path: str
    content: str
    mode: int = 0o644
    # Remplace ${NOM} par la valeur des variables connues (jamais $NOM, courant dans les configurations).
    interpolate: bool = False


class WebSpec(M):
    service: str
    port: int
    path: str = "/"
    scheme: Literal["http", "https"] = "http"


class Manifest(M):
    """Format « manifeste NEXUS » : aussi accepté tel quel à l'import."""
    schema_version: Literal[1] = 1
    key: str = Field(max_length=120)
    name: str = Field(min_length=1, max_length=200)
    logo: str = ""
    description: str = ""
    description_fr: str = ""
    categories: list[str] = []
    version: str = ""
    publisher: str = ""
    website: str = ""
    repository: str = ""
    license: str = ""
    architectures: list[str] = []
    services: list[ServiceSpec] = []
    variables: list[Variable] = []
    files: list[FileSpec] = []
    web: WebSpec | None = None
    min_memory: int = 0
    requires_gpu: bool = False
    deprecated: bool = False
    # Renseignés seulement si la source les publie.
    documentation: str = ""
    released: str = ""
    stars: int = 0
    pulls: int = 0
    archived: bool = False
    template_url: str = ""
    # Raisons qui empêchent l'installation / remarques non bloquantes.
    missing: list[str] = []
    notes: list[str] = []
