"""NEXUS API : assemblage des modules et contrôle d'accès."""
import ipaddress
import json
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from . import __version__, lab
from .agent import Agent, AgentError
from .ai import Assistant
from .auth import ROLES, Auth, AuthError
from .backup import BackupError, Backups, apply_pending_restore, purge_old_databases
from .catalog.service import Catalog
from .coffre import Coffre
from .compose import ComposeError
from .config import Config
from .db import DB
from .dossiers import Dossiers
from .editeur import Editeur
from .guard import Guard
from .installer import InstallError, Installer
from .monitor import Monitor
from .netsafe import FetchError, UnsafeURL
from .planner import Planner, PlanError
from .shield import Shield
from .tasks import Tasks
from .updates import Updates
from .vault import VaultError

COOKIE = "nexus_session"


@dataclass
class Services:
    cfg: Config
    db: DB
    agent: Agent
    auth: Auth
    tasks: Tasks
    catalog: Catalog
    guard: Guard
    planner: Planner
    installer: Installer
    backups: Backups
    dossiers: Dossiers
    coffre: Coffre
    updates: Updates
    monitor: Monitor
    ai: Assistant
    shield: Shield | None = None
    editeur: Editeur | None = None


def host_allowed(cfg: Config, header: str) -> bool:
    """Protège contre le « DNS rebinding » : adresse IP, localhost ou nom déclaré."""
    name = header.rsplit(":", 1)[0].strip("[]").lower() if not header.endswith("]") else header.strip("[]")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        # « *.local » : noms annoncés sur le réseau de la maison, qu'un serveur DNS public ne sert pas.
        return name == "localhost" or ("*" not in name and name in cfg.allowed_hosts) or ("*.local" in cfg.allowed_hosts and bool(re.fullmatch(r"[a-z0-9-]{1,63}\.local", name)))


def learn_host(cfg: Config, info: dict | None) -> None:
    """Adresse du serveur donnée par l'agent quand personne ne l'a réglée. Une donnée de l'agent reste contrôlée ici."""
    if cfg.host_ip:
        return
    try:
        ip = ipaddress.IPv4Address(str((info or {}).get("host_ip") or ""))
    except ValueError:
        return
    if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local):
        cfg.host_ip = str(ip)


def make_services(cfg: Config, agent: Agent | None = None) -> Services:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    apply_pending_restore(cfg.data_dir, cfg.key_file)
    purge_old_databases(cfg.data_dir)
    os.umask(0o077)
    db = DB(cfg.data_dir / "nexus.db", cfg.key_file)
    agent = agent or Agent(cfg.agent_url, cfg.agent_token)

    def server():
        try:
            i = agent.get("/v1/info")
            db.set_setting("server_info", i)
            learn_host(cfg, i)
            return i
        except AgentError:
            return db.setting("server_info")
    catalog = Catalog(db, cfg.data_dir / "sources", cfg.sources_file, server)
    auth, tasks, guard = Auth(db, cfg.data_dir), Tasks(db), Guard(cfg, db, agent)
    if not cfg.host_ip:
        learn_host(cfg, server())
    if cfg.setup_log and auth.needs_setup() and auth.setup_file.exists():
        print(f"NEXUS : code d'installation / setup code : {auth.setup_file.read_text().strip()}", flush=True)
    planner = Planner(cfg, db, agent, guard)
    installer = Installer(cfg, db, agent, guard, planner, catalog)
    backups = Backups(cfg, db, agent, installer)
    coffre = Coffre(backups, cfg.copies_dir)
    updates = Updates(db, installer, planner, backups, catalog)
    s: Services

    def tick(now: float) -> None:
        if not cfg.host_ip:
            server()
        for r in db.all("SELECT * FROM schedules WHERE next<=?", (now,)):
            db.run("UPDATE schedules SET next=? WHERE target=?", (now + r["every_hours"] * 3600, r["target"]))

            def job(t, r=r):
                res = backups.backup_nexus(t, "planifiée") if r["target"] == "nexus" else backups.backup_app(t, r["target"], "planifiée")
                res["pruned"] = backups.prune(r["target"], r["keep"])
                res |= coffre.after(t, res["backup"])
                return res
            tasks.submit("backup", f"Sauvegarde planifiée de {r['target']}", job, user="planificateur", target=r["target"])
        due = [r["id"] for r in db.all("SELECT id FROM sources WHERE enabled=1 AND every_hours>0 AND url<>'' AND next_sync<=?", (now,))]
        if due and not db.val("SELECT 1 FROM tasks WHERE kind='sync' AND status IN('queued','running')"):
            db.run(f"UPDATE sources SET next_sync=?+every_hours*3600 WHERE id IN ({','.join('?' * len(due))})", (now, *due))
            tasks.submit("sync", f"Synchronisation planifiée ({len(due)} source(s))", lambda t: heavy(s, "sync_many", due, t=t), user="planificateur", lane="background")
        if db.val("SELECT 1 FROM installs WHERE status='installing'") and not db.val("SELECT 1 FROM tasks WHERE status IN('queued','running') AND kind IN('install','restore','startup','recover')"):
            tasks.submit("recover", "Nettoyage d'une installation inachevée", lambda t: installer.recover(t.log), user="système")
        if now >= db.setting("next_update_check", 0):
            db.set_setting("next_update_check", now + 6 * 3600)
            if db.val("SELECT 1 FROM installs WHERE status='running' LIMIT 1"):
                tasks.submit("update-check", "Recherche de mises à jour", lambda t: check_all(s, t), user="planificateur", lane="background")
    monitor = Monitor(db, agent, installer, tick)
    s = Services(cfg, db, agent, auth, tasks, catalog, guard, planner, installer, backups, Dossiers(cfg, db, agent, installer, backups), coffre, updates, monitor, Assistant(cfg, db, catalog, agent))
    s.shield = Shield(s)
    s.editeur = Editeur(cfg, db, agent, guard, installer, backups)
    return s


def heavy(s: Services, op: str, *args, t=None) -> dict:
    """Travail lourd du catalogue : processus séparé, sauf dans les tests."""
    if s.cfg.inline_catalog:
        return getattr(s.catalog, op)(*args, **({"log": t.log, "step": t.step} if t else {})) or {}
    from .catalog.worker import run
    return run({"db": str(s.db.path), "key": str(s.db.vault.file), "cache": str(s.catalog.cache), "sources": str(s.cfg.sources_file), "server": s.catalog.server(), "op": op, "args": list(args)}, t)


def unread(s: Services) -> list[str]:
    """Sources actives jamais lues : leurs applications manquent au catalogue."""
    return [r["id"] for r in s.db.all("SELECT id FROM sources WHERE enabled=1 AND url<>'' AND last_sync IS NULL ORDER BY priority DESC")]


def catch_up(s: Services) -> str | None:
    """Une nouvelle version peut apporter des sources ou mieux lire les anciennes. Sans cette lecture, le catalogue resterait celui d'avant, sans le dire."""
    first = not s.db.val("SELECT 1 FROM templates LIMIT 1")
    if not first and s.db.setting("catalog_version") == __version__ and not unread(s):
        return None
    from .api.catalog import sync_all

    def job(t):
        r = sync_all(s, t, None)
        s.db.set_setting("catalog_version", __version__)
        return r
    return s.tasks.submit("sync", "Première synchronisation du catalogue" if first else f"Mise à niveau du catalogue pour NEXUS {__version__}", job, user="système", lane="background")


def check_all(s: Services, t) -> dict:
    n = 0
    for r in s.db.all("SELECT id,auto_update,critical FROM installs WHERE status='running'"):
        t.check()
        res = s.updates.check(r["id"])
        n += res["available"]
        t.log(f"{r['id']} : {'mise à jour disponible' if res['available'] else 'à jour'}")
        if res["available"] and r["auto_update"] and not r["critical"] and not res["blocking"]:
            s.tasks.submit("update", f"Mise à jour automatique de {r['id']}", lambda t, i=r["id"]: s.updates.update(t, i), user="planificateur", target=r["id"])
    return {"available": n}


def current(request: Request) -> dict:
    s: Services = request.app.state.s
    u = s.auth.session(request.cookies.get(COOKIE))
    if not u:
        raise HTTPException(401, "connexion requise")
    return u


def role(minimum: str):
    def dep(u: dict = Depends(current)) -> dict:
        if ROLES.index(u["role"]) < ROLES.index(minimum):
            raise HTTPException(403, "droits insuffisants pour cette action")
        return u
    return dep


viewer, operator, admin = Depends(role("viewer")), Depends(role("operator")), Depends(role("admin"))


def svc(request: Request) -> Services:
    return request.app.state.s


def create_app(cfg: Config, services: Services | None = None, background: bool = True) -> FastAPI:
    s = services or make_services(cfg)

    @asynccontextmanager
    async def life(app: FastAPI):
        if background:
            def boot(t):
                s.installer.recover(t.log)
                s.updates.recover(t)
                s.backups.recover(t)
                s.dossiers.recover(t)
                s.editeur.recover(t)
                s.installer.sync_network(t.log)
                heavy(s, "refresh_states", t=t)
                if n := lab.load(s.db, s.catalog):
                    t.log(f"Laboratoire : {n} essai(s) réel(s) chargé(s)")
                if not s.db.vault.can_open(s.db.setting("vault_check", "")):
                    t.log("La clé de chiffrement ne correspond pas à cette base : les secrets sont illisibles. Restaurez la clé avec votre phrase de récupération.", "warn")
            if s.db.val("SELECT 1 FROM installs LIMIT 1") or s.db.val("SELECT 1 FROM templates LIMIT 1"):
                s.tasks.submit("startup", "Vérification au démarrage", boot, user="système")
            if cfg.sync_on_start:
                catch_up(s)
            s.monitor.start()
        yield
        s.monitor.stop()

    app = FastAPI(title="NEXUS MEGA STORE", version=__version__, lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.s = s

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path != "/api/health" and not host_allowed(cfg, request.headers.get("host", "")):
            return JSONResponse({"detail": "nom d'hôte non autorisé (NEXUS_ALLOWED_HOSTS)"}, 421)
        if int(request.headers.get("content-length") or 0) > 6_000_000:
            return JSONResponse({"detail": "requête trop volumineuse"}, 413)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
                return JSONResponse({"detail": "origine refusée"}, 403)
            if request.url.path not in ("/api/auth/login", "/api/auth/setup"):
                import hmac

                from starlette.concurrency import run_in_threadpool
                u = await run_in_threadpool(s.auth.session, request.cookies.get(COOKIE))
                if not u:
                    return JSONResponse({"detail": "connexion requise"}, 401)
                if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), u["csrf"].encode()):
                    return JSONResponse({"detail": "jeton CSRF absent ou invalide"}, 403)
            elif not request.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse({"detail": "format JSON exigé"}, 415)
        r = await call_next(request)
        h = r.headers
        h.setdefault("Cache-Control", "no-store")
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "no-referrer"
        h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        return r

    def err(status, exc, **extra):
        return JSONResponse({"detail": str(exc.args[0]) if exc.args else str(exc), **extra}, status)
    app.add_exception_handler(AuthError, lambda _, e: err(e.status, e, code=e.code))

    def refused(request: Request, e: AgentError):
        """Un refus de la politique de sécurité est gardé dans le journal, avec sa raison."""
        if e.code == "policy":
            u = s.auth.session(request.cookies.get(COOKIE))
            s.db.audit(u and u["username"], "refus de sécurité", request.url.path.removeprefix("/api")[:200], "refusé", str(e))
        return JSONResponse({"detail": str(e), "code": e.code}, e.status if e.status in (403, 404, 409, 503) else 502)
    app.add_exception_handler(AgentError, refused)
    for cls, code in ((PlanError, 422), (ComposeError, 422), (BackupError, 409), (VaultError, 409), (InstallError, 409), (KeyError, 404), (UnsafeURL, 422), (FetchError, 502)):
        app.add_exception_handler(cls, lambda _, e, code=code: err(code, e))

    from .api import account, catalog, config, docker, installs, system
    for m in (config, account, catalog, docker, installs, system):
        app.include_router(m.router, prefix="/api")

    @app.get("/api/openapi.json", include_in_schema=False)
    def openapi(_: dict = viewer):
        return app.openapi()
    return app


def main():
    import uvicorn
    uvicorn.run(create_app(Config.from_env()), host="0.0.0.0", port=int(os.environ.get("NEXUS_PORT", "8000")), access_log=False, server_header=False, proxy_headers=False, timeout_graceful_shutdown=8)


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def is_https(request: Request) -> bool:
    """X-Forwarded-Proto est posé par le frontend NEXUS. Un mensonge du client ne pourrait que protéger davantage son propre cookie."""
    return request.headers.get("x-forwarded-proto", "") == "https"


def client_ip(request: Request) -> str:
    """X-Real-IP est posé par le frontend NEXUS, seul à pouvoir joindre le backend."""
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


__all__ = ["admin", "client_ip", "create_app", "current", "is_https", "operator", "sse", "svc", "time", "viewer"]

if __name__ == "__main__":
    main()
