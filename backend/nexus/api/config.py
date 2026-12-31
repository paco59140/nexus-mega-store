"""Éditeur de configuration. Lire : opérateur. Tout ce qui change ou révèle : administrateur."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..app import Services, admin, operator, svc
from .docker import cid

router = APIRouter(tags=["configuration"])
MAX = 400_000


class Port(BaseModel):
    container: int = Field(ge=1, le=65535)
    host: int = Field(default=0, ge=0, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    host_ip: str = Field(default="", max_length=60)


class Mount(BaseModel):
    type: Literal["bind", "volume", "tmpfs"]
    source: str = Field(default="", max_length=900)
    target: str = Field(max_length=900)
    read_only: bool = False
    saved: bool = False


class Link(BaseModel):
    name: str = Field(max_length=128)
    ip: str = Field(default="", max_length=60)
    aliases: list[str] = Field(default=[], max_length=20)


class Health(BaseModel):
    test: list[str] = Field(min_length=1, max_length=60)
    interval: float = Field(default=30, ge=0, le=86400)
    timeout: float = Field(default=30, ge=0, le=86400)
    retries: int = Field(default=3, ge=0, le=1000)
    start_period: float = Field(default=0, ge=0, le=86400)


class Service(BaseModel):
    """Champs de edition.FIELDS. L'agent les contrôle une seconde fois avant de s'en servir."""
    service: str = Field(max_length=128)
    environment: dict[str, str] = Field(default={}, max_length=500)
    ports: list[Port] = Field(default=[], max_length=200)
    mounts: list[Mount] = Field(default=[], max_length=60)
    networks: list[Link] = Field(default=[], max_length=20)
    depends: dict[str, Literal["service_started", "service_healthy", "service_completed_successfully"]] = {}
    command: list[str] | None = None
    entrypoint: list[str] | None = None
    working_dir: str = Field(default="", max_length=500)
    user: str = Field(default="", max_length=80)
    hostname: str = Field(default="", max_length=63)
    restart: Literal["no", "always", "unless-stopped", "on-failure"] = "unless-stopped"
    restart_retries: int = Field(default=0, ge=0, le=100)
    healthcheck: Health | None = None
    stop_timeout: int | None = Field(default=None, ge=0, le=3600)
    stop_signal: str = Field(default="", max_length=20)
    cpus: float = Field(default=0, ge=0, le=1024)
    cpuset: str = Field(default="", max_length=100)
    cpu_shares: int = Field(default=0, ge=0, le=262144)
    memory: int = Field(default=0, ge=0)
    memory_reservation: int = Field(default=0, ge=0)
    memory_swap: int = Field(default=0, ge=-1)
    pids_limit: int = Field(default=0, ge=0, le=4_000_000)
    shm_size: int = Field(default=0, ge=0)
    devices: list[str] = Field(default=[], max_length=40)
    gpus: str = Field(default="", max_length=8)
    group_add: list[str] = Field(default=[], max_length=20)
    ip: str = Field(default="", max_length=60)
    aliases: list[str] = Field(default=[], max_length=40)
    dns: list[str] = Field(default=[], max_length=10)
    dns_search: list[str] = Field(default=[], max_length=10)
    extra_hosts: list[str] = Field(default=[], max_length=60)
    cap_add: list[str] = Field(default=[], max_length=50)
    cap_drop: list[str] = Field(default=[], max_length=50)
    privileged: bool = False
    security_opt: list[str] = Field(default=[], max_length=20)
    sysctls: dict[str, str] = {}
    ulimits: dict[str, list[int]] = {}
    read_only: bool = False
    init: bool = False
    tty: bool = False
    stdin_open: bool = False
    labels: dict[str, str] = Field(default={}, max_length=300)
    extra: dict = {}


class Web(BaseModel):
    service: str = Field(max_length=128)
    port: int = Field(ge=1, le=65535)
    path: str = Field(default="/", pattern=r"^/[^\s\"'<>\\]{0,300}$")
    scheme: Literal["http", "https"] = "http"


class Body(BaseModel):
    services: list[Service] = Field(min_length=1, max_length=60)
    web: Web | None = None
    extra: dict = {}


class Draft(BaseModel):
    config: Body
    source: str = Field(default="", max_length=20)


class Apply(Draft):
    fingerprint: str = Field(max_length=40)
    accept: list[str] = Field(default=[], max_length=300)
    backup: bool = False
    copy_data: list[str] = Field(default=[], max_length=40)
    confirm: str = Field(default="", max_length=128)


class Text(BaseModel):
    text: str = Field(max_length=MAX)
    env: dict[str, str] = Field(default={}, max_length=500)
    source: str = Field(default="", max_length=20)


class Key(BaseModel):
    service: str = Field(max_length=128)
    key: str = Field(max_length=300)


class LinkTest(BaseModel):
    service: str = Field(max_length=128)
    host: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
    port: int = Field(ge=1, le=65535)


class Claim(BaseModel):
    service: str = Field(max_length=128)
    confirm: str = Field(max_length=200)


@router.get("/installs/{i}/config")
def load(i: str, s: Services = Depends(svc), _: dict = operator):
    return s.editeur.load(i)


@router.get("/installs/{i}/config/version/{source}")
def recall(i: str, source: str, s: Services = Depends(svc), _: dict = operator):
    return s.editeur.recall(i, source)


@router.post("/installs/{i}/config/compose")
def to_text(i: str, body: Draft, s: Services = Depends(svc), _: dict = operator):
    return {"text": s.editeur.to_text(i, body.config.model_dump(), body.source)}


@router.post("/installs/{i}/config/parse")
def from_text(i: str, body: Text, s: Services = Depends(svc), _: dict = operator):
    return s.editeur.from_text(i, body.text, body.env, body.source)


@router.post("/installs/{i}/config/check")
def check(i: str, body: Draft, s: Services = Depends(svc), _: dict = admin):
    """Simulation complète : rien n'est modifié."""
    return s.editeur.check(i, body.config.model_dump(), body.source)


@router.post("/installs/{i}/config/apply", status_code=202)
def apply(i: str, body: Apply, s: Services = Depends(svc), u: dict = admin):
    r = s.installer.row(i)
    if r["critical"] and body.confirm != i:
        raise HTTPException(422, f"service critique : saisissez « {i} » pour confirmer la modification")
    cfg = body.config.model_dump()
    return {"task": s.tasks.submit("config", f"Modification de {r['name']}", lambda t: s.editeur.apply(t, i, cfg, fingerprint=body.fingerprint, accept=body.accept, source=body.source, backup=body.backup, copy_data=body.copy_data, user=u["username"]), user=u["username"], target=i)}


@router.post("/installs/{i}/config/reveal")
def reveal(i: str, body: Key, s: Services = Depends(svc), u: dict = admin):
    v = s.editeur.reveal(i, body.service, body.key)
    s.db.audit(u["username"], "consultation des secrets", i, detail=body.key)
    return {"value": v}


@router.get("/installs/{i}/config/drift")
def drift(i: str, s: Services = Depends(svc), _: dict = operator):
    return s.editeur.drift(i)


@router.post("/installs/{i}/config/adopt")
def adopt(i: str, s: Services = Depends(svc), u: dict = admin):
    r = s.editeur.adopt(i, u["username"])
    s.db.audit(u["username"], "configuration de Docker adoptée", i)
    return r


@router.post("/installs/{i}/config/realign", status_code=202)
def realign(i: str, s: Services = Depends(svc), u: dict = admin):
    r = s.installer.row(i)
    return {"task": s.tasks.submit("config", f"Configuration de NEXUS remise en place pour {r['name']}", lambda t: s.editeur.realign(t, i, u["username"]), user=u["username"], target=i)}


@router.post("/installs/{i}/config/claim")
def claim(i: str, body: Claim, s: Services = Depends(svc), u: dict = admin):
    r = s.editeur.claim(i, body.service, body.confirm)
    s.db.audit(u["username"], "conteneur repris", i, detail=body.service)
    return r


@router.post("/installs/{i}/config/web")
def web(i: str, s: Services = Depends(svc), _: dict = operator):
    """Cherche les interfaces web réellement servies. Rien n'est publié."""
    return s.editeur.web(i)


@router.post("/installs/{i}/config/link")
def link(i: str, body: LinkTest, s: Services = Depends(svc), _: dict = admin):
    return s.editeur.test_link(i, body.service, body.host, body.port)


@router.get("/installs/{i}/config/devices")
def devices(i: str, s: Services = Depends(svc), _: dict = operator):
    return s.editeur.devices(i)


# --- conteneurs externes adoptés --------------------------------------------------
@router.get("/docker/containers/{c}/config")
def ext_load(c: str, s: Services = Depends(svc), _: dict = admin):
    return s.editeur.ext_load(cid(c))


@router.post("/docker/containers/{c}/config/compose")
def ext_text(c: str, body: Draft, s: Services = Depends(svc), _: dict = admin):
    return {"text": s.editeur.ext_text(cid(c), body.config.model_dump())}


@router.post("/docker/containers/{c}/config/parse")
def ext_parse(c: str, body: Text, s: Services = Depends(svc), _: dict = admin):
    return s.editeur.ext_parse(cid(c), body.text, body.env)


@router.post("/docker/containers/{c}/config/check")
def ext_check(c: str, body: Draft, s: Services = Depends(svc), _: dict = admin):
    r = s.editeur.ext_check(cid(c), body.config.model_dump())
    r.pop("spec")
    return r


@router.post("/docker/containers/{c}/config/apply", status_code=202)
def ext_apply(c: str, body: Apply, s: Services = Depends(svc), u: dict = admin):
    if body.confirm != cid(c):
        raise HTTPException(422, f"saisissez « {c} » pour confirmer")
    cfg = body.config.model_dump()
    return {"task": s.tasks.submit("config", f"Modification du conteneur {c}", lambda t: s.editeur.ext_apply(t, c, cfg, fingerprint=body.fingerprint, accept=body.accept, user=u["username"]), user=u["username"], target=c)}
