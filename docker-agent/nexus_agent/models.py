"""Schéma strict des demandes acceptées par l'agent. Tout champ inconnu est refusé."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

NAME = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$"
INSTANCE = r"^[a-z0-9][a-z0-9-]{0,47}$"
# Grammaire officielle des références d'image. Un « .. » permettait en V1.0.0 de viser une autre route de l'API Docker.
IMAGE = r"^(?:[a-zA-Z0-9]+(?:[.-]+[a-zA-Z0-9]+)*(?::[0-9]{1,5})?/)?[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*(?::[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127})?(?:@sha256:[a-f0-9]{64})?$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Port(Strict):
    container: int = Field(ge=1, le=65535)
    host: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    host_ip: str = ""


class Mount(Strict):
    type: Literal["bind", "volume", "tmpfs"]
    source: str = ""
    target: str = Field(pattern=r"^/.{0,1000}$")
    read_only: bool = False


class Healthcheck(Strict):
    test: list[str]
    interval: float = 30
    timeout: float = 30
    retries: int = 3
    start_period: float = 0


class NetLink(Strict):
    """Réseau supplémentaire. « foreign » : réseau d'une autre application ou d'un autre outil, demandé explicitement."""
    name: str = Field(pattern=NAME)
    ip: str = ""
    aliases: list[str] = Field(default=[], max_length=20)
    foreign: bool = False

    @field_validator("aliases")
    @classmethod
    def names(cls, v):
        if any(not re.fullmatch(NAME, x) for x in v):
            raise ValueError("alias réseau invalide")
        return v


class Resources(Strict):
    """Limites que Docker sait changer sans recréer le conteneur. 0 : aucune limite demandée."""
    memory: int = Field(default=0, ge=0, le=1 << 46)
    memory_reservation: int = Field(default=0, ge=0, le=1 << 46)
    memory_swap: int = Field(default=0, ge=-1, le=1 << 46)
    cpus: float = Field(default=0, ge=0, le=1024)
    cpuset: str = Field(default="", pattern=r"^(\d{1,4}(-\d{1,4})?(,\d{1,4}(-\d{1,4})?)*)?$")
    cpu_shares: int = Field(default=0, ge=0, le=262144)
    pids_limit: int = Field(default=0, ge=0, le=65535)
    restart: Literal["no", "always", "unless-stopped", "on-failure"] = "unless-stopped"
    restart_retries: int = Field(default=0, ge=0, le=1000)


class ContainerCreate(Resources):
    instance: str = Field(pattern=INSTANCE)
    service: str = Field(pattern=NAME)
    name: str = Field(pattern=NAME)
    image: str = Field(pattern=IMAGE, max_length=300)
    command: list[str] | None = None
    entrypoint: list[str] | None = None
    environment: dict[str, str] = {}
    labels: dict[str, str] = {}
    ports: list[Port] = Field(default=[], max_length=300)
    mounts: list[Mount] = []
    network: str = ""
    ip: str = ""
    aliases: list[str] = []
    network_mode: Literal["", "host", "none"] = ""
    networks: list[NetLink] = Field(default=[], max_length=10)
    dns: list[str] = Field(default=[], max_length=5)
    dns_search: list[str] = Field(default=[], max_length=10)
    group_add: list[str] = Field(default=[], max_length=20)
    gpus: str = Field(default="", pattern=r"^(all|[1-9]\d?)?$")
    stop_timeout: int | None = Field(default=None, ge=0, le=3600)
    stop_signal: str = Field(default="", pattern=r"^([A-Z0-9+]{1,20})?$")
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
    init: bool = False
    read_only: bool = False
    tty: bool = False
    stdin_open: bool = False
    healthcheck: Healthcheck | None = None
    # Autorisations sensibles explicitement confirmées par l'administrateur.
    grants: list[str] = []

    @field_validator("labels")
    @classmethod
    def no_reserved_labels(cls, v):
        for k in v:
            if k.startswith("com.nexus."):
                raise ValueError("les étiquettes com.nexus.* sont réservées à l'agent")
        return v

    @field_validator("environment")
    @classmethod
    def env_names(cls, v):
        for k in v:
            if not re.fullmatch(r"[^\s=\0]{1,200}", k):
                raise ValueError(f"nom de variable invalide : {k!r}")
        return v


class NetworkCreate(Strict):
    instance: str = Field(pattern=INSTANCE)
    name: str = Field(pattern=NAME)
    subnet: str
    internal: bool = False


class VolumeCreate(Strict):
    instance: str = Field(pattern=INSTANCE)
    name: str = Field(pattern=NAME)


class Probe(Strict):
    port: int = Field(ge=1, le=65535)
    path: str = Field(default="/", max_length=500, pattern=r"^/[^\s]*$")
    scheme: str = Field(default="http", pattern=r"^https?$")


class ImageRef(Strict):
    image: str = Field(pattern=IMAGE, max_length=300)


class FileWrite(Strict):
    path: str = Field(max_length=500)
    content: str = Field(max_length=2_000_000)
    mode: int = 0o644


class PrepareDirs(Strict):
    directories: list[str] = []
    files: list[FileWrite] = []
    uid: int | None = Field(default=None, ge=0, le=2**31)
    gid: int | None = Field(default=None, ge=0, le=2**31)


class Folder(Strict):
    source: str = Field(default="", max_length=1000)
    target: str = Field(max_length=1000)
    uid: int = Field(default=0, ge=0, le=2**31)
    gid: int = Field(default=0, ge=0, le=2**31)
    write: bool = True


class FolderPath(Strict):
    path: str = Field(default="", max_length=1000)
    instance: str = Field(default="", max_length=40)


class Link(Strict):
    source: str = Field(pattern=NAME)
    host: str = Field(pattern=NAME)
    port: int = Field(ge=1, le=65535)


class Links(Strict):
    links: list[Link] = Field(max_length=60)


class Flow(Strict):
    source: str = Field(pattern=NAME)
    target: str = Field(pattern=NAME)
    protocol: Literal["tcp", "udp"] = "tcp"
    port: int = Field(ge=1, le=65535)


class Egress(Strict):
    service: str = Field(pattern=NAME)
    protocol: Literal["tcp", "udp"] = "tcp"
    port: int = Field(ge=1, le=65535)


class FlowPlan(Strict):
    flows: list[Flow] = Field(default=[], max_length=300)
    egress: list[Egress] = Field(default=[], max_length=100)


class Rename(Strict):
    name: str = Field(pattern=NAME)


class Adopt(Strict):
    name: str = Field(pattern=NAME)
    confirm: str
    # Vrai : la personne accepte aussi que NEXUS recrée ce conteneur avec une autre configuration.
    edit: bool = False


class Claim(Strict):
    service: str = Field(pattern=NAME)
    confirm: str


class Unlink(Strict):
    name: str = Field(pattern=NAME)


class PathStat(Strict):
    path: str = Field(max_length=1000)


class DryRun(Strict):
    spec: ContainerCreate
    replaces: str = Field(default="", max_length=128)


class ExternalEdit(Resources):
    """Nouvelle configuration d'un conteneur externe adopté. Ce que ce modèle ne connaît pas est repris tel quel de Docker."""
    confirm: str
    dry: bool = False  # contrôles seulement
    environment: dict[str, str] = {}
    command: list[str] | None = None
    entrypoint: list[str] | None = None
    ports: list[Port] = Field(default=[], max_length=300)
    mounts: list[Mount] = []
    networks: list[NetLink] = Field(default=[], max_length=10)
    dns: list[str] = Field(default=[], max_length=5)
    dns_search: list[str] = Field(default=[], max_length=10)
    extra_hosts: list[str] = []
    user: str = ""
    working_dir: str = ""
    stop_timeout: int | None = Field(default=None, ge=0, le=3600)
    grants: list[str] = []
