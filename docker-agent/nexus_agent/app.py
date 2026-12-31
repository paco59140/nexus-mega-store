import hmac
import json
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .config import AgentConfig
from .docker import Docker, DockerError
from .engine import Engine
from .models import INSTANCE, Adopt, ContainerCreate, FlowPlan, Folder, FolderPath, ImageRef, Links, NetworkCreate, PrepareDirs, Probe, Rename, VolumeCreate
from .policy import PolicyError, check_registry
from pydantic import BaseModel
import re


class Diag(BaseModel):
    subnet: str


def create_app(cfg: AgentConfig, engine: Engine | None = None) -> FastAPI:
    e = engine or Engine(cfg, Docker(cfg.docker_socket))

    def auth(authorization: str = Header(default="")):
        if not hmac.compare_digest(authorization.encode(), f"Bearer {cfg.token}".encode()):
            raise HTTPException(401, "jeton d'agent invalide")

    app = FastAPI(title="NEXUS docker-agent", docs_url=None, redoc_url=None, openapi_url=None)
    v1 = [Depends(auth)]

    @app.exception_handler(PolicyError)
    def on_policy(_, exc: PolicyError):
        return JSONResponse({"detail": str(exc), "code": "policy", "grant": exc.grant}, 403)

    @app.exception_handler(DockerError)
    def on_docker(_, exc: DockerError):
        return JSONResponse({"detail": str(exc), "code": "docker"}, exc.status if exc.status in (404, 409, 503) else 502)

    @app.exception_handler(OSError)
    def on_disk(_, exc: OSError):
        """Disque plein, dossier protégé, volume en lecture seule : la cause est dite, sans trace interne."""
        why = {13: "accès refusé", 1: "opération refusée par le système de fichiers", 28: "plus de place sur le disque", 30: "volume en lecture seule"}.get(exc.errno, exc.strerror or type(exc).__name__)
        return JSONResponse({"detail": f"dossier inutilisable sur le serveur : {why}" + (f" ({exc.filename})" if exc.filename else ""), "code": "disk"}, 507 if exc.errno == 28 else 500)

    def inst(instance: str) -> str:
        if not re.fullmatch(INSTANCE, instance):
            raise HTTPException(422, "nom d'application invalide")
        return instance

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    app.get("/v1/info", dependencies=v1)(e.info)
    app.get("/v1/containers", dependencies=v1)(e.containers)
    app.get("/v1/networks", dependencies=v1)(e.networks)
    app.get("/v1/volumes", dependencies=v1)(e.volumes)
    app.get("/v1/images", dependencies=v1)(e.images)
    app.get("/v1/host", dependencies=v1)(e.host)
    app.get("/v1/stats", dependencies=v1)(e.stats)

    @app.get("/v1/containers/{cid}", dependencies=v1)
    def inspect(cid: str):
        return e.inspect(cid)

    @app.get("/v1/containers/{cid}/logs", dependencies=v1)
    def logs(cid: str, tail: int = 200, since: int = 0):
        return {"logs": e.logs(cid, max(1, min(tail, 5000)), since)}

    @app.post("/v1/containers", dependencies=v1)
    def create(spec: ContainerCreate):
        return e.create_container(spec)

    @app.post("/v1/containers/{cid}/rename", dependencies=v1)
    def rename(cid: str, body: Rename):
        return e.rename(cid, body.name)

    @app.post("/v1/containers/{cid}/{action}", dependencies=v1)
    def control(cid: str, action: str):
        return e.control(cid, action)

    @app.delete("/v1/containers/{cid}", dependencies=v1)
    def remove(cid: str):
        return e.remove(cid)

    @app.get("/v1/containers/{cid}/data", dependencies=v1)
    def export(cid: str, path: str):
        gen = e.export_mount(cid, path)
        try:
            first = next(gen)
        except StopIteration:
            first = b""

        def body():
            yield first
            yield from gen
        return StreamingResponse(body(), media_type="application/x-tar")

    @app.put("/v1/containers/{cid}/data", dependencies=v1)
    async def import_(cid: str, path: str, request: Request):
        import anyio
        from starlette.concurrency import run_in_threadpool
        body = aiter(request.stream())

        async def following() -> bytes | None:
            return await anext(body, None)

        def chunks():
            """Les données passent directement à Docker : le stockage temporaire de l'agent (64 Mio) ne limite plus la restauration."""
            while (b := anyio.from_thread.run(following)) is not None:
                if b:
                    yield b
        return await run_in_threadpool(e.import_mount, cid, path, chunks())

    @app.post("/v1/networks", dependencies=v1)
    def net_create(body: NetworkCreate):
        return e.create_network(body)

    @app.delete("/v1/networks/{name}", dependencies=v1)
    def net_remove(name: str):
        return e.remove_network(name)

    @app.post("/v1/volumes", dependencies=v1)
    def vol_create(body: VolumeCreate):
        return e.create_volume(body)

    @app.delete("/v1/volumes/{name}", dependencies=v1)
    def vol_remove(name: str):
        return e.remove_volume(name)

    @app.post("/v1/images/pull", dependencies=v1)
    def pull(body: ImageRef):
        check_registry(cfg, body.image)

        def gen():
            try:
                for ev in e.pull(body.image):
                    yield json.dumps(ev) + "\n"
            except (DockerError, PolicyError) as exc:
                yield json.dumps({"error": str(exc)}) + "\n"
        return StreamingResponse(gen(), media_type="application/x-ndjson")

    @app.post("/v1/images/info", dependencies=v1)
    def image_info(body: ImageRef):
        return e.image_info(body.image)

    @app.post("/v1/images/owner", dependencies=v1)
    def image_owner(body: ImageRef):
        return e.image_owner(body.image)

    @app.post("/v1/images/remove", dependencies=v1)
    def image_remove(body: ImageRef):
        return e.remove_image(body.image)

    @app.post("/v1/images/scan", dependencies=v1)
    def scan(body: ImageRef):
        return e.scan(body.image)

    @app.post("/v1/apps/{instance}/prepare", dependencies=v1)
    def prepare(instance: str, body: PrepareDirs):
        return e.prepare(inst(instance), body)

    @app.get("/v1/apps/{instance}/data", dependencies=v1)
    def data_state(instance: str):
        return e.data_state(inst(instance))

    @app.delete("/v1/apps/{instance}/data", dependencies=v1)
    def purge(instance: str, path: str = ""):
        return e.purge_data(inst(instance), path)

    @app.post("/v1/folders", dependencies=v1)
    def folders(body: FolderPath):
        return e.folders(body.path)

    @app.post("/v1/folders/check", dependencies=v1)
    def folder_check(body: FolderPath):
        return e.folder_check(body.path, inst(body.instance or "nouvelle"))

    @app.post("/v1/apps/{instance}/folder/{action}", dependencies=v1)
    def folder(instance: str, action: str, body: Folder):
        if action in ("look", "undo", "finish", "aside", "ensure"):
            return getattr(e, f"folder_{action}")(inst(instance), body)
        if action != "copy":
            raise HTTPException(422, "action inconnue")
        steps = e.folder_copy(inst(instance), body)
        first = next(steps)  # un refus répond avant le début du flux

        def gen():
            try:
                yield json.dumps(first) + "\n"
                for ev in steps:
                    yield json.dumps(ev) + "\n"
            except (DockerError, PolicyError) as exc:
                yield json.dumps({"error": str(exc)}) + "\n"
            finally:
                steps.close()
        return StreamingResponse(gen(), media_type="application/x-ndjson")

    @app.post("/v1/adopt", dependencies=v1)
    def adopt(body: Adopt):
        return e.adopt(body.name, body.confirm)

    @app.delete("/v1/adopt/{name}", dependencies=v1)
    def release(name: str):
        return e.release(name)

    @app.post("/v1/apps/{instance}/probe", dependencies=v1)
    def probe(instance: str, body: Probe):
        return e.probe(inst(instance), body.port, body.path, body.scheme)

    @app.put("/v1/apps/{instance}/flows", dependencies=v1)
    def flows(instance: str, body: FlowPlan):
        return e.firewall.set(inst(instance), body)

    @app.post("/v1/apps/{instance}/links", dependencies=v1)
    def links(instance: str, body: Links):
        return e.test_links(inst(instance), body.links)

    @app.get("/v1/firewall", dependencies=v1)
    def firewall():
        return e.firewall.status()

    @app.get("/v1/journal", dependencies=v1)
    def journal(lines: int = 200):
        return e.read_journal(max(1, min(lines, 1000)))

    @app.post("/v1/diagnostics/network", dependencies=v1)
    def diag(body: Diag):
        return e.network_diagnostic(body.subnet)

    return app


def main():
    import uvicorn
    uvicorn.run(create_app(AgentConfig.from_env()), host="0.0.0.0", port=int(os.environ.get("NEXUS_AGENT_PORT", "8900")), access_log=False, server_header=False)


if __name__ == "__main__":
    main()
