import asyncio
import json
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from .. import __version__, compat, inventory
from ..agent import AgentError
from ..app import Services, admin, is_https, operator, sse, svc, unread, viewer
from ..explain import explain
from ..models import Manifest
from ..security import analyse
from ..vault import VaultError

CORE = ("nexus-frontend", "nexus-backend", "nexus-docker-agent")  # NEXUS lui-même n'est pas un conteneur externe
router = APIRouter(tags=["système"])


@router.get("/health")
def health(s: Services = Depends(svc)):
    s.db.val("SELECT 1")
    return {"status": "ok", "version": __version__}


STARTED = time.time()


@router.get("/status")
def status(s: Services = Depends(svc), _: dict = viewer):
    """État court, relu souvent par la barre supérieure. Le relevé du serveur est celui de la surveillance : aucune mesure n'est refaite ici."""
    keep = "id,kind,title,target,status,step,steps,message,error,created,finished"
    out = {"version": __version__, "docker": True, "error": "", "guard": None, "running": s.db.all(f"SELECT {keep} FROM tasks WHERE status IN('queued','running') ORDER BY created"),
           "recent": s.db.all(f"SELECT {keep} FROM tasks WHERE finished IS NOT NULL AND kind NOT IN('startup','update-check') ORDER BY finished DESC LIMIT 12"),
           "updates": s.db.val("SELECT COUNT(*) FROM updates u JOIN installs i ON i.id=u.install_id WHERE u.available=1 AND i.status<>'removed'"), "broken": s.backups.broken(), "unread": len(unread(s)), "host": s.monitor.host}
    try:
        g = s.agent.get("/v1/firewall")
        out["guard"] = {"active": g.get("active"), "message": (g.get("status") or {}).get("message", "")}
    except AgentError as e:
        out.update(docker=False, error=str(e))
    return out


@router.get("/dashboard")
def dashboard(s: Services = Depends(svc), _: dict = viewer):
    out = {"counts": s.catalog.counts(), "docker": None, "docker_error": "", "containers": {}, "resources": {}, "sources": s.db.all("SELECT id,name,status,last_sync,entries,complete,error FROM sources WHERE enabled=1 ORDER BY priority DESC"),
           "updates": s.db.val("SELECT COUNT(*) FROM updates u JOIN installs i ON i.id=u.install_id WHERE u.available=1 AND i.status<>'removed'"), "installs": s.db.val("SELECT COUNT(*) FROM installs WHERE status NOT IN('removed','installing')"),
           "tasks": s.db.all("SELECT id,title,status,progress,message,finished FROM tasks ORDER BY created DESC LIMIT 6")}
    try:
        out["docker"] = s.agent.get("/v1/info")
        out["resources"] = s.monitor.host or s.agent.get("/v1/host")["resources"]
        cs = s.agent.get("/v1/containers")
        out["containers"] = {"running": sum(c["state"] == "running" for c in cs), "stopped": sum(c["state"] != "running" for c in cs), "external": sum(c["kind"] != "managed" and c["name"] not in CORE for c in cs), "total": len(cs)}
    except AgentError as e:
        out["docker_error"] = str(e)
    out["key_ok"] = s.db.vault.can_open(s.db.setting("vault_check", ""))
    try:
        out["firewall"] = s.agent.get("/v1/firewall")
    except AgentError:
        out["firewall"] = None
    out["broken"] = s.backups.broken()
    out["nexus"] = {"version": __version__, "started": STARTED, "schema": s.db.val("PRAGMA user_version"), "database": s.db.path.stat().st_size, "unread": len(unread(s)),
                    "last_backup": s.db.one("SELECT target,created,ok,reason FROM backups ORDER BY created DESC LIMIT 1"), "last_sync": s.db.val("SELECT MAX(last_sync) FROM sources WHERE enabled=1"),
                    "certified": s.db.val("SELECT COUNT(DISTINCT app_id) FROM lab_runs WHERE level>=5 AND status='réussi'"), "tested": out["counts"]["tested"], "categories": s.db.val("SELECT COUNT(DISTINCT category) FROM apps")}
    out["alerts"] = [a for a in alerts(s) if a["level"] in ("high", "critical")]
    return out


def alerts(s: Services) -> list[dict]:
    out = []
    for r in s.db.all("SELECT id,name,manifest FROM installs WHERE status<>'removed'"):
        for f in analyse(Manifest.model_validate_json(r["manifest"]))["findings"]:
            out.append({"install": r["id"], "name": r["name"], **f})
    for r in s.db.all("SELECT image,result FROM scans"):
        n = json.loads(r["result"])["counts"].get("CRITICAL", 0)
        if n:
            out.append({"install": "", "name": r["image"], "level": "critical", "code": "cve", "text": f"{n} vulnérabilité(s) critique(s) connue(s)", "service": "", "grant": ""})
    order = ["critical", "high", "moderate", "low"]
    return sorted(out, key=lambda a: order.index(a["level"]))


@router.get("/security")
def security(s: Services = Depends(svc), _: dict = viewer):
    try:
        info = s.agent.get("/v1/info")
        ext = []
        for c in s.agent.get("/v1/containers"):
            if c["kind"] != "managed" and any("docker.sock" in m["source"] for m in c["mounts"]):
                ext.append({"name": c["name"], "text": "accès au socket Docker"})
    except AgentError:
        info, ext = None, []
    try:
        images = sorted({i["image"] for r in s.db.all("SELECT plan FROM installs WHERE status<>'removed'") for i in json.loads(r["plan"])["images"]})
    except VaultError:  # signalé par « vault » : la page de sécurité doit rester lisible
        images = []
    return {"alerts": alerts(s), "scanner": bool(info and info["scanner"]), "grants": info["allowed_grants"] if info else [], "bind_roots": info["bind_roots"] if info else [], "bind_free": bool(info and info["bind_free"]), "external": ext, "images": images,
            "scans": [{"image": r["image"], "at": r["at"], **json.loads(r["result"])} for r in s.db.all("SELECT * FROM scans ORDER BY at DESC")], "cookie_secure": s.cfg.cookie_secure,
            "vault": {"ok": s.db.vault.can_open(s.db.setting("vault_check", "")), "recovery": bool(s.db.setting("recovery_key"))}, "broken": s.backups.broken()}


@router.get("/security/shield")
def shield(request: Request, fresh: bool = False, s: Services = Depends(svc), _: dict = operator):
    return s.shield.report(is_https(request), fresh)


@router.get("/https/ca")
def local_authority(s: Services = Depends(svc), _: dict = viewer):
    """Certificat public de l'autorité locale, à installer sur ses appareils. La clé n'est jamais accessible d'ici."""
    f = s.cfg.data_dir / "https" / "ca.pem"
    if not f.is_file():
        raise HTTPException(404, "aucune autorité locale")
    return Response(f.read_bytes(), media_type="application/x-x509-ca-cert", headers={"Content-Disposition": 'attachment; filename="nexus-autorite-locale.crt"'})


@router.get("/compatibility")
def compatibility(s: Services = Depends(svc), _: dict = viewer):
    """Système reconnu et exigences contrôlées. Sans réponse de Docker, tout est « inconnu »."""
    try:
        info, err = s.agent.get("/v1/info"), ""
    except AgentError as e:
        info, err = {}, str(e)
    return {**compat.report(info, s.monitor.host), "error": err}


@router.get("/search")
def search(q: str = "", s: Services = Depends(svc), u: dict = viewer):
    """Recherche unique : applications du catalogue, installations, puis ressources Docker en lecture seule."""
    q = q.strip()[:80]
    if len(q) < 2:
        return {"apps": [], "total": 0, "installs": [], "docker": []}
    low, r = q.lower(), s.catalog.search(q, size=6, user=u["id"])
    out = {"apps": [{k: a[k] for k in ("id", "name", "has_logo", "state", "summary", "trust")} for a in r["items"]], "total": r["total"],
           "installs": [x for x in s.db.all("SELECT id,name,status FROM installs WHERE status<>'removed' ORDER BY name") if low in x["name"].lower() or low in x["id"]][:6], "docker": []}
    try:
        for kind, path in (("container", "containers"), ("network", "networks"), ("volume", "volumes")):
            out["docker"] += [{"kind": kind, "id": x.get("id") or x["name"], "name": x["name"], "detail": x.get("image") or x.get("driver") or ""} for x in s.agent.get(f"/v1/{path}") if low in x["name"].lower() or low in str(x.get("image", "")).lower()][:6]
    except AgentError:
        pass  # Docker arrêté : le catalogue reste consultable
    return out


class Image(BaseModel):
    image: str = Field(max_length=300)


@router.post("/security/scan", status_code=202)
def scan(body: Image, s: Services = Depends(svc), u: dict = operator):
    def job(t):
        t.log(f"Analyse de {body.image} par Trivy (la première exécution télécharge la base de vulnérabilités)")
        r = s.agent.call("POST", "/v1/images/scan", {"image": body.image}, timeout=httpx.Timeout(10, read=660))
        s.db.run("INSERT OR REPLACE INTO scans VALUES(?,?,?)", (body.image, time.time(), json.dumps(r)))
        note = {"none": " Aucun paquet n'a pu être lu : ce résultat ne dit rien de la sécurité de l'image.", "partial": " Analyse partielle : système non reconnu ou en fin de vie."}.get(r["confidence"], "")
        t.log(f"Base de vulnérabilités du {r['db_updated'][:10] or 'date inconnue'}. Résultat : {r['counts'] or 'aucune vulnérabilité connue de cette base'}.{note}")
        return {"counts": r["counts"]}
    return {"task": s.tasks.submit("scan", f"Analyse de {body.image}", job, user=u["username"], target=body.image)}


@router.get("/monitoring")
def monitoring(s: Services = Depends(svc), _: dict = viewer):
    return s.monitor.overview()


@router.get("/monitoring/history")
def history(name: str, hours: float = 3, s: Services = Depends(svc), _: dict = viewer):
    return s.monitor.history(name, hours)


@router.get("/integrations")
def integrations(_: dict = operator):
    return [{"id": k, "name": n} for k, n in inventory.INTEGRATIONS]


@router.get("/integrations/{kind}")
def integration(kind: str, s: Services = Depends(svc), _: dict = operator):
    """Configurations à copier soi-même : rien n'est envoyé aux services existants."""
    r = inventory.integration(s, kind)
    if not r:
        raise HTTPException(404, "intégration inconnue")
    return r


@router.get("/inventory")
def full_inventory(format: str = "json", s: Services = Depends(svc), u: dict = operator):
    if format not in ("json", "csv", "svg"):
        raise HTTPException(422, "format attendu : json, csv ou svg")
    inv = inventory.build(s)
    s.db.audit(u["username"], "export de l'inventaire", format)
    if format == "json":
        return inv
    body, kind = (inventory.as_csv(inv), "text/csv") if format == "csv" else (inventory.svg(inv), "image/svg+xml")
    return Response(body, media_type=f"{kind}; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="nexus-inventaire.{format}"', "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


# --- tâches ------------------------------------------------------------------
@router.get("/tasks")
def tasks(kind: str = "", limit: int = 100, s: Services = Depends(svc), _: dict = viewer):
    return s.db.all("SELECT id,kind,title,target,user,status,step,steps,progress,message,error,created,started,finished FROM tasks WHERE (?='' OR kind=?) ORDER BY created DESC LIMIT ?", (kind, kind, max(1, min(limit, 500))))


@router.get("/tasks/{tid}")
def task(tid: str, s: Services = Depends(svc), _: dict = viewer):
    t = s.tasks.get(tid)
    if not t:
        raise HTTPException(404, "tâche introuvable")
    logs = s.tasks.logs(tid)
    return {**t, "logs": logs, "diagnosis": explain(t["error"], "\n".join(x["text"] for x in logs if x["level"] in ("warn", "error"))[-8000:]) if t["status"] == "failed" else None}


@router.post("/tasks/{tid}/cancel")
def cancel(tid: str, s: Services = Depends(svc), u: dict = operator):
    if not s.tasks.cancel(tid):
        raise HTTPException(409, "cette tâche n'est plus en cours")
    s.db.audit(u["username"], "annulation", tid)
    return {"ok": True}


@router.get("/tasks/{tid}/stream")
async def stream(tid: str, request: Request, s: Services = Depends(svc), _: dict = viewer):
    if not s.tasks.get(tid):
        raise HTTPException(404, "tâche introuvable")

    async def gen():
        last, prev, beat = 0, None, time.monotonic()
        while not await request.is_disconnected():
            t = await asyncio.to_thread(s.tasks.get, tid)
            logs = await asyncio.to_thread(s.tasks.logs, tid, last)
            for x in logs:
                last = x["id"]
                yield sse("log", x)
            cur = {k: t[k] for k in ("status", "step", "steps", "progress", "message", "error", "result")}
            if cur != prev:
                yield sse("task", cur)
                prev = cur
            if t["status"] not in ("queued", "running") and not logs:
                yield sse("end", {})
                return
            if time.monotonic() - beat > 15:
                beat = time.monotonic()
                yield ": ping\n\n"
            await asyncio.sleep(0.4)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


# Regroupement des actions du journal, pour les filtres du centre d'activité.
GROUPS = {
    "config": ["config", "configuration de Docker adoptée", "conteneur repris"],
    "install": ["install", "uninstall", "recover"], "control": ["start", "stop", "restart", "conteneur : start", "conteneur : stop", "conteneur : restart", "adoption", "fin d'adoption"], "update": ["update", "update-check"],
    "backup": ["backup", "planification de sauvegarde", "suppression de sauvegarde", "phrase de récupération définie"], "restore": ["restore", "move"], "sync": ["sync"],
    "security": ["refus de sécurité", "connexion", "consultation des secrets", "scan", "import du rapport de pare-feu", "création d'utilisateur", "modification d'utilisateur", "suppression d'utilisateur", "changement de mot de passe", "double authentification activée", "double authentification désactivée", "création du premier administrateur"],
}


@router.get("/activity")
def activity(group: str = "", q: str = "", since: float = 0, until: float = 0, failed: bool = False, before: int = 0, s: Services = Depends(svc), _: dict = operator):
    names = GROUPS.get(group, [])
    rows = s.db.all(f"""SELECT * FROM audit WHERE (?=0 OR id<?) AND (?='' OR action IN ({','.join('?' * len(names)) or "''"})) AND (?='' OR instr(lower(coalesce(user,'')||' '||action||' '||coalesce(target,'')||' '||coalesce(detail,'')),lower(?)))
        AND at>=? AND (?=0 OR at<?) AND (?=0 OR result<>'ok') ORDER BY id DESC LIMIT 100""", (before, before, group, *names, q[:100], q[:100], since, until, until, int(failed)))
    where = {a: g for g, l in GROUPS.items() for a in l}
    return [{**r, "group": where.get(r["action"], "other")} for r in rows]


@router.get("/security/events")
def events(s: Services = Depends(svc), _: dict = operator):
    """Refus et opérations sensibles. Le journal ne contient ni mot de passe ni jeton."""
    return {"refused": s.db.all("SELECT * FROM audit WHERE result IN('refusé','refusée') ORDER BY id DESC LIMIT 30"), "refused_week": s.db.val("SELECT COUNT(*) FROM audit WHERE result IN('refusé','refusée') AND at>?", (time.time() - 7 * 86400,)),
            "sensitive": s.db.all("SELECT * FROM audit WHERE result NOT IN('refusé','refusée') AND action IN('uninstall','restore','update','adoption','consultation des secrets','paramètres','suppression de sauvegarde','suppression de volume','création d''utilisateur','modification d''utilisateur','suppression d''utilisateur') ORDER BY id DESC LIMIT 30")}


@router.get("/audit")
def audit(before: int = 0, q: str = "", s: Services = Depends(svc), _: dict = operator):
    return s.db.all("SELECT * FROM audit WHERE (?=0 OR id<?) AND (?='' OR instr(lower(coalesce(user,'')||' '||action||' '||coalesce(target,'')||' '||result),lower(?))) ORDER BY id DESC LIMIT 100", (before, before, q, q))


# --- assistant ---------------------------------------------------------------
class Msg(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class Chat(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=40)
    container: str = Field(default="", max_length=128)
    model: str = Field(default="", max_length=200)
    # « new » ouvre une conversation, un identifiant la poursuit, vide : rien n'est enregistré.
    conversation: str = Field(default="", pattern="^(new|[0-9a-f]{16})?$")


@router.get("/ai/status")
def ai_status(s: Services = Depends(svc), _: dict = viewer):
    return s.ai.status()


@router.post("/ai/chat")
def chat(body: Chat, s: Services = Depends(svc), u: dict = viewer):
    if body.container and u["role"] == "viewer":
        raise HTTPException(403, "la lecture des journaux exige le rôle opérateur")
    cid, ask = body.conversation, body.messages[-1].content
    seal, now = s.db.vault.seal, time.time()
    if cid == "new":
        cid = uuid.uuid4().hex[:16]
        s.db.run("INSERT INTO conversations VALUES(?,?,?,?,?)", (cid, u["id"], seal(" ".join(ask.split())[:80]), now, now))
        s.db.run("DELETE FROM conversations WHERE user_id=? AND id NOT IN (SELECT id FROM conversations WHERE user_id=? ORDER BY updated DESC LIMIT 100)", (u["id"], u["id"]))
    elif cid and not s.db.val("SELECT 1 FROM conversations WHERE id=? AND user_id=?", (cid, u["id"])):
        raise HTTPException(404, "conversation introuvable")
    if cid:
        s.db.run("INSERT INTO messages(conversation_id,role,content,at) VALUES(?,'user',?,?)", (cid, seal(ask), now))

    def gen():
        text, extra = "", {}
        if cid:
            yield sse("conversation", {"type": "conversation", "id": cid})
        try:
            for e in s.ai.chat([m.model_dump() for m in body.messages], body.container, u["role"] != "viewer", body.model):
                if e["type"] == "text":
                    text += e["text"]
                elif e["type"] == "facts":
                    extra["facts"] = {"answer": e["answer"], "actions": e["actions"]}
                elif e["type"] != "done":
                    extra[e["type"]] = e.get("apps") or e.get("text") or e.get("model") or ""
                yield sse(e["type"], e)
        finally:  # une réponse interrompue garde ce qui a été reçu
            if cid and s.db.val("SELECT 1 FROM conversations WHERE id=?", (cid,)):
                s.db.run("INSERT INTO messages(conversation_id,role,content,extra,at) VALUES(?,'assistant',?,?,?)", (cid, seal(text), seal(json.dumps(extra, ensure_ascii=False)), time.time()))
                s.db.run("UPDATE conversations SET updated=? WHERE id=?", (time.time(), cid))
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@router.get("/ai/conversations")
def conversations(s: Services = Depends(svc), u: dict = viewer):
    return s.db.all("SELECT id,title,created,updated FROM conversations WHERE user_id=? ORDER BY updated DESC", (u["id"],))


@router.get("/ai/conversations/{cid}")
def conversation(cid: str, s: Services = Depends(svc), u: dict = viewer):
    """Chacun ne lit que ses propres conversations."""
    c = s.db.one("SELECT id,title,created,updated FROM conversations WHERE id=? AND user_id=?", (cid, u["id"]))
    if not c:
        raise HTTPException(404, "conversation introuvable")
    return {**c, "messages": [{**m, "extra": json.loads(m["extra"])} for m in s.db.all("SELECT role,content,extra,at FROM messages WHERE conversation_id=? ORDER BY id", (cid,))]}


@router.delete("/ai/conversations/{cid}")
def forget(cid: str, s: Services = Depends(svc), u: dict = viewer):
    if not s.db.run("DELETE FROM conversations WHERE id=? AND user_id=?", (cid, u["id"])).rowcount:
        raise HTTPException(404, "conversation introuvable")
    return {"ok": True}


# --- paramètres --------------------------------------------------------------
class Settings(BaseModel):
    ai_enabled: bool | None = None
    ai_model: str | None = Field(default=None, max_length=200)
    ollama_url: str | None = Field(default=None, max_length=300, pattern=r"^(https?://[^\s/@]+/?)?$")


@router.get("/settings")
def settings(s: Services = Depends(svc), _: dict = viewer):
    c = s.cfg
    try:
        info = s.agent.get("/v1/info")
    except AgentError:
        info = None
    return {"version": __version__, "host_ip": c.host_ip, "app_bind_ip": c.app_bind_ip or "0.0.0.0", "apps_root": c.apps_root, "subnet_pool": c.subnet_pool, "port_range": c.port_range, "reserved_ports": sorted(c.reserved_ports), "timezone": c.timezone, "cookie_secure": c.cookie_secure,
            "ai_enabled": s.db.setting("ai_enabled", True), "ai_model": s.db.setting("ai_model", ""), "ollama_url": s.ai.url, "agent": info}


@router.patch("/settings")
def edit(body: Settings, s: Services = Depends(svc), u: dict = admin):
    for k, v in body.model_dump(exclude_none=True).items():
        s.db.set_setting(k, v.rstrip("/") if k == "ollama_url" else v)
    s.db.audit(u["username"], "paramètres", detail=body.model_dump_json(exclude_none=True))
    return {"ok": True}
