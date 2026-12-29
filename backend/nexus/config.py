import os
import time
from dataclasses import dataclass, field
from pathlib import Path


def read_token(path: str, wait: float = 60) -> str:
    """Clé créée par l'agent (installation depuis un magasin). L'agent peut démarrer après le backend : on l'attend un peu."""
    end = time.monotonic() + wait
    while True:
        try:
            if len(t := Path(path).read_text().strip()) >= 32:
                return t
        except OSError:
            pass
        if time.monotonic() >= end:
            return ""
        time.sleep(1)


@dataclass
class Config:
    data_dir: Path = Path("/data")
    agent_url: str = "http://docker-agent:8900"
    agent_token: str = ""
    host_ip: str = ""
    public_port: int = 13400
    app_bind_ip: str = ""
    apps_root: str = "/data/apps"
    subnet_pool: str = "10.213.0.0/16"
    port_range: tuple[int, int] = (20000, 29999)
    reserved_ports: set[int] = field(default_factory=set)
    ollama_url: str = ""
    copies_dir: Path = Path("/copies")
    timezone: str = "Europe/Paris"
    uid: int = 1000
    gid: int = 1000
    cookie_secure: bool = False
    allowed_hosts: list[str] = field(default_factory=list)
    sync_on_start: bool = False
    # Installation depuis un magasin : le code du premier compte est écrit dans le journal du conteneur.
    setup_log: bool = False
    # Tests : garde le travail du catalogue dans le même processus.
    inline_catalog: bool = False
    key_file: Path | None = None
    sources_file: Path = Path(__file__).parent / "catalog" / "sources.json"

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ.get
        token = e("NEXUS_AGENT_TOKEN", "") or (read_token(e("NEXUS_TOKEN_FILE", "")) if e("NEXUS_TOKEN_FILE", "") else "")
        if len(token) < 32:
            raise SystemExit("NEXUS_AGENT_TOKEN absent ou trop court (32 caractères minimum)")
        lo, _, hi = e("NEXUS_PORT_RANGE", "20000-29999").partition("-")
        return cls(
            data_dir=Path(e("NEXUS_DATA", "/data")), copies_dir=Path(e("NEXUS_COPIES", "/copies")), agent_url=e("NEXUS_AGENT_URL", cls.agent_url), agent_token=token,
            host_ip=e("NEXUS_HOST_IP", ""), public_port=int(e("NEXUS_PUBLIC_PORT", "") or 13400), app_bind_ip=e("NEXUS_APP_BIND_IP", ""), apps_root=e("NEXUS_APPS_ROOT", cls.apps_root).rstrip("/"),
            subnet_pool=e("NEXUS_SUBNET_POOL", cls.subnet_pool), port_range=(int(lo), int(hi)),
            reserved_ports={int(x) for x in e("NEXUS_RESERVED_PORTS", "").replace(" ", "").split(",") if x},
            ollama_url=e("NEXUS_OLLAMA_URL", "").rstrip("/"), timezone=e("TZ", "Europe/Paris"),
            uid=int(e("NEXUS_APP_UID", "1000")), gid=int(e("NEXUS_APP_GID", "1000")),
            cookie_secure=e("NEXUS_COOKIE_SECURE", "false") == "true",
            allowed_hosts=[x.strip().lower() for x in e("NEXUS_ALLOWED_HOSTS", "").split(",") if x.strip()],
            key_file=Path(e("NEXUS_KEY_FILE", "")) if e("NEXUS_KEY_FILE", "") else None,
            setup_log=e("NEXUS_SETUP_LOG", "false") == "true",
            sync_on_start=e("NEXUS_SYNC_ON_START", "false") == "true",
        )
