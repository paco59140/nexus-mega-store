import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "docker-agent"), str(ROOT / "tests")]

from fake_docker import FakeDocker  # noqa: E402
from nexus.agent import Agent  # noqa: E402
from nexus.app import create_app, make_services  # noqa: E402
from nexus.catalog.adapters import SourceTree  # noqa: E402
from nexus.config import Config  # noqa: E402
from nexus_agent.app import create_app as create_agent  # noqa: E402
from nexus_agent.config import AgentConfig  # noqa: E402
from nexus_agent.docker import Docker  # noqa: E402
from nexus_agent.engine import Engine  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

TOKEN, PASSWORD = "t" * 40, "Une-phrase-de-test-42"
V = {"APP_PASSWORD": "mot-de-passe-app-123"}
FIX = ROOT / "catalog" / "fixtures"

SIMPLE = """
services:
  web:
    image: demo/web:1.0
    ports: ["8080:80"]
    environment: {APP_PASSWORD: "${APP_PASSWORD:?requis}"}
    volumes: ["./data:/data", "cache:/cache"]
volumes: {cache: {}}
"""
STACK = """
services:
  app:
    image: demo/app:2.0
    ports: ["9100:3000"]
    environment: {DB_HOST: db}
    depends_on: {db: {condition: service_healthy}}
  db:
    image: postgres:17
    volumes: ["dbdata:/var/lib/postgresql/data"]
    healthcheck: {test: [CMD, pg_isready], interval: 1s}
volumes: {dbdata: {}}
"""


class Env:
    """Backend réel + agent réel + moteur Docker simulé."""

    def __init__(self, tmp: Path, grants=(), bind_roots=()):
        self.docker = FakeDocker()
        (tmp / "net").mkdir(exist_ok=True)
        self.net = tmp / "net"
        (self.net / "tcp").write_text("h\n   0: 00000000:1F40 00000000:0000 0A 0 0 0\n")  # 8000 en écoute
        (self.net / "route").write_text("h\neth0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\n")
        self.fs = tmp / "fs"
        (self.fs / "data/apps").mkdir(parents=True, exist_ok=True)
        ac = AgentConfig(token=TOKEN, apps_root="/data/apps", state_dir=str(tmp / "state"), guard_dir=str(tmp / "guard"), host_net_dir=str(self.net), allowed_grants=set(grants), bind_roots=list(bind_roots), protected_names={"homepage"})
        self.engine = Engine(ac, Docker(transport=self.docker.transport()), fs_prefix=str(self.fs))
        self.agent_client = TestClient(create_agent(ac, self.engine), base_url="http://agent")
        agent = Agent("http://agent", TOKEN)
        self.agent_client.headers["Authorization"] = f"Bearer {TOKEN}"
        agent.http = self.agent_client
        self.cfg = Config(data_dir=tmp / "data", agent_token=TOKEN, host_ip="127.0.0.1", reserved_ports={5678}, inline_catalog=True)
        self.s = make_services(self.cfg, agent)
        self.s.installer.settle = 0.05
        self.s.installer.lookup = lambda image: ""
        self.s.installer.health_timeout = 1.5
        self.s.installer.probe_timeout = 0.1
        self.s.installer.probe = lambda web, timeout=4, inst="": {"ok": True, "status": 200, "ms": 1.0, "error": ""} if web else {"ok": None, "error": "aucune interface web"}
        self.app = create_app(self.cfg, self.s, background=False)
        self.c = TestClient(self.app, base_url="http://localhost")

    def setup(self):
        code = (self.cfg.data_dir / "setup-code").read_text()
        r = self.c.post("/api/auth/setup", json={"setup_code": code, "username": "chef", "password": PASSWORD})
        assert r.status_code == 201, r.text
        self.c.headers["X-CSRF-Token"] = r.json()["csrf"]
        return self

    def as_role(self, role: str) -> TestClient:
        name = f"user-{role}"
        assert self.c.post("/api/users", json={"username": name, "password": PASSWORD + "!", "role": role}).status_code == 201
        c = TestClient(self.app, base_url="http://localhost")
        r = c.post("/api/auth/login", json={"username": name, "password": PASSWORD + "!"})
        c.headers["X-CSRF-Token"] = r.json()["csrf"]
        return c

    def load(self, name: str, yaml: str) -> int:
        r = self.c.post("/api/import/compose", json={"name": name, "yaml": yaml})
        assert r.status_code == 201, r.text
        return r.json()["template_id"]

    def wait(self, tid: str, timeout: float = 20) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            t = self.c.get(f"/api/tasks/{tid}").json()
            if t["status"] not in ("queued", "running"):
                return t
            time.sleep(0.02)
        raise AssertionError("tâche trop longue")

    def run(self, r) -> dict:
        assert r.status_code == 202, r.text
        return self.wait(r.json()["task"])

    def install(self, template: int, instance: str, **opts) -> dict:
        body = {"template_id": template, "instance": instance, "values": V, **opts}
        p = self.c.post("/api/installs/plan", json=body).json()
        assert p.get("ok"), p.get("checks") or p
        return self.run(self.c.post("/api/installs", json={**body, "fingerprint": p["fingerprint"]}))


@pytest.fixture
def raw_env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def env(raw_env):
    return raw_env.setup()


@pytest.fixture
def make_env(tmp_path):
    return lambda **k: Env(tmp_path, **k).setup()


@pytest.fixture
def fixture_tree():
    return lambda fmt: SourceTree(FIX / fmt)
