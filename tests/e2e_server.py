"""Serveur des tests de navigateur : vrai backend, vrai agent, interface compilée. Seul le moteur Docker est simulé.

Usage : python tests/e2e_server.py [port] [base catalogue réelle facultative]
"""
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import conftest as c
import uvicorn
from nexus_agent import host
from starlette.responses import FileResponse

DIST = c.ROOT / "frontend/dist"
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"


def build(tmp: Path, db: Path | None = None):
    if db:
        (tmp / "data").mkdir(parents=True)
        shutil.copy(db, tmp / "data/nexus.db")
    env = c.Env(tmp)
    env.engine.cfg.bind_free = True
    # Disque simulé : sinon l'alerte « espace faible », et donc le parcours, dépendent du PC qui lance les tests.
    host.shutil = SimpleNamespace(disk_usage=lambda p: SimpleNamespace(total=500 << 30, used=400 << 30, free=100 << 30))
    env.docker.dossier["folders"] = {"folders": ["Projets", "volume1"]}
    env.docker.add_external("homepage", "ghcr.io/gethomepage/homepage:latest", {8091: 3000})
    env.docker.add_external("portainer", "portainer/portainer-ce:latest", {9444: 9443}, mounts=[{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock", "RW": True}])
    env.docker.add_external("n8n", "n8nio/n8n:latest", {5678: 5678})
    if not db:
        for src in env.s.catalog.db.all("SELECT id,format FROM sources WHERE builtin=1"):
            if (c.FIX / src["format"]).is_dir():
                env.s.catalog.sync(src["id"], tree=c.SourceTree(c.FIX / src["format"]), rebuild=False)
        env.s.catalog.rebuild()
    code = env.cfg.data_dir / "setup-code"
    if code.exists():
        code.write_text("code-de-test-e2e")

    @env.app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = (DIST / path).resolve()
        ok = path and f.is_relative_to(DIST.resolve()) and f.is_file()
        return FileResponse(f if ok else DIST / "index.html", headers={"Content-Security-Policy": CSP})

    return env


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8011
    env = build(Path(tempfile.mkdtemp(prefix="nexus-e2e-")), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
    uvicorn.run(env.app, host="127.0.0.1", port=port, log_level="warning")
