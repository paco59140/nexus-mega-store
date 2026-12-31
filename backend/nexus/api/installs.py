import json
import re
import time

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..app import Services, admin, check_all, operator, svc, viewer
from ..edition import sensitive
from ..installer import compose_export
from ..planner import Planner

router = APIRouter(tags=["installations"])


class Options(BaseModel):
    template_id: int
    instance: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, max_length=120)
    values: dict[str, str] = {}
    ports: dict[str, int | str | None] = {}
    paths: dict[str, str] = {}
    internet: Literal["none", "https", "web"] = "https"
    internet_ports: list[int] = Field(default=[], max_length=20)
    memory: dict[str, int] = {}
    grants: list[str] = []
    reuse_data: bool = False
    fingerprint: str | None = None


def _grants(body: Options, u: dict) -> None:
    if (body.grants or body.paths) and u["role"] != "admin":
        raise HTTPException(403, "seul un administrateur peut accorder une autorisation sensible ou un dossier du serveur")


@router.get("/installs")
def installs(s: Services = Depends(svc), _: dict = viewer):
    return s.installer.list()


@router.post("/installs/plan")
def plan(body: Options, s: Services = Depends(svc), u: dict = operator):
    """Simulation : aucune modification."""
    _grants(body, u)
    m, _t = s.catalog.template(body.template_id)
    p, _v = s.planner.build(m, body.model_dump(exclude={"fingerprint", "template_id"}))
    return Planner.public(p)


@router.post("/installs", status_code=202)
def install(body: Options, s: Services = Depends(svc), u: dict = operator):
    _grants(body, u)
    m, t = s.catalog.template(body.template_id)
    if not body.fingerprint or not body.instance:
        raise HTTPException(422, "validez d'abord le plan d'installation")
    opts = body.model_dump(exclude={"fingerprint", "template_id"})
    return {"task": s.tasks.submit("install", f"Installation de {body.name or m.name}", lambda task: s.installer.install(task, m, opts, template=t, fingerprint=body.fingerprint), user=u["username"], target=body.instance)}


@router.get("/installs/{i}")
def detail(i: str, s: Services = Depends(svc), _: dict = viewer):
    r = s.installer.row(i)
    base = next((x for x in s.installer.list() if x["id"] == i), None)
    up = s.db.one("SELECT * FROM updates WHERE install_id=?", (i,))
    return {**base, "plan": Planner.public(json.loads(r["plan"])), "update": {**json.loads(up["detail"]), "available": bool(up["available"]), "checked": up["checked"]} if up else None, "history": s.db.all("SELECT * FROM update_history WHERE install_id=? ORDER BY id DESC LIMIT 20", (i,)),
            "checks": s.db.all("SELECT at,ok,status,ms,error FROM checks WHERE install_id=? ORDER BY at DESC LIMIT 60", (i,)), "backups": [b for b in s.backups.list() if b["target"] == i], "schedule": s.db.one("SELECT * FROM schedules WHERE target=?", (i,))}


@router.get("/installs/{i}/compose")
def compose(i: str, s: Services = Depends(svc), _: dict = operator):
    return PlainTextResponse(compose_export(json.loads(s.installer.row(i)["plan"])), headers={"Content-Disposition": f'attachment; filename="{i}.compose.yml"'})


@router.get("/installs/{i}/secrets")
def secrets(i: str, s: Services = Depends(svc), u: dict = admin):
    """Mots de passe générés, à la demande et tracés dans le journal."""
    r = s.installer.row(i)
    names = {v["name"]: v.get("label") or v["name"] for v in json.loads(r["manifest"]).get("variables", []) if v.get("type") in ("secret", "password")}
    s.db.audit(u["username"], "consultation des secrets", i)
    out = {k: {"name": k, "label": names[k], "value": v} for k, v in json.loads(r["secrets"]).items() if k in names and v}
    # Valeurs changées depuis dans l'éditeur : l'ancienne ne marcherait plus.
    for n, x in ((json.loads(r["plan"])["options"].get("custom") or {}).get("services") or {}).items():
        for k, v in ((x.get("env") or {}).get("set") or {}).items():
            if sensitive(k, v):
                out[k if k in out else f"{n}:{k}"] = {"name": k, "label": f"{(out.get(k) or {}).get('label') or k} ({n})", "value": v}
    return list(out.values())


class Settings(BaseModel):
    auto_update: bool | None = None
    critical: bool | None = None


@router.patch("/installs/{i}")
def settings(i: str, body: Settings, s: Services = Depends(svc), u: dict = operator):
    r = s.installer.row(i)
    crit = r["critical"] if body.critical is None else int(body.critical)
    auto = r["auto_update"] if body.auto_update is None else int(body.auto_update)
    if crit and body.auto_update:
        raise HTTPException(409, "les mises à jour automatiques sont interdites pour un service critique")
    s.db.run("UPDATE installs SET critical=?,auto_update=? WHERE id=?", (crit, 0 if crit else auto, i))
    s.db.audit(u["username"], "réglages d'application", i, detail=body.model_dump_json(exclude_none=True))
    return {"ok": True}


class Confirm(BaseModel):
    confirm: str = Field(default="", max_length=40)


@router.get("/installs/{i}/update-plan")
def update_plan(i: str, s: Services = Depends(svc), _: dict = operator):
    return s.updates.simulate(i)


@router.post("/installs/{i}/update", status_code=202)
def update(i: str, body: Confirm | None = None, s: Services = Depends(svc), u: dict = operator):
    r = s.installer.row(i)
    if r["critical"] and (not body or body.confirm != i):
        raise HTTPException(422, f"service critique : saisissez « {i} » pour confirmer la mise à jour")
    return {"task": s.tasks.submit("update", f"Mise à jour de {r['name']}", lambda t: s.updates.update(t, i), user=u["username"], target=i)}


@router.post("/installs/{i}/rollback", status_code=202)
def rollback(i: str, body: Confirm, s: Services = Depends(svc), u: dict = admin):
    r = s.installer.row(i)
    if body.confirm != i:
        raise HTTPException(422, f"saisissez « {i} » pour confirmer le retour à la version précédente")
    return {"task": s.tasks.submit("restore", f"Retour à la version précédente de {r['name']}", lambda t: s.updates.rollback(t, i), user=u["username"], target=i)}


class Folder(BaseModel):
    key: str = Field(max_length=1200)
    path: str = Field(default="", max_length=900)
    mode: Literal["copy", "use"] = "copy"


class FolderPath(BaseModel):
    path: str = Field(default="", max_length=900)


@router.post("/folders")
def folders(body: FolderPath, s: Services = Depends(svc), _: dict = admin):
    """Dossiers du serveur que l'on peut choisir. Seuls des noms de dossiers sont lus."""
    return s.agent.call("POST", "/v1/folders", {"path": body.path}, timeout=60)


@router.post("/installs/{i}/folder/check")
def folder_check(i: str, body: Folder, s: Services = Depends(svc), _: dict = admin):
    """Contrôle d'un nouvel emplacement, sans rien modifier."""
    return s.dossiers.check(i, body.key, body.path, body.mode)


@router.post("/installs/{i}/folder", status_code=202)
def folder(i: str, body: Folder, s: Services = Depends(svc), u: dict = admin):
    r = s.installer.row(i)
    return {"task": s.tasks.submit("move", f"Changement de dossier de {r['name']}", lambda t: s.dossiers.move(t, i, body.key, body.path, body.mode), user=u["username"], target=i)}


@router.post("/installs/{i}/{action}", status_code=202)
def control(i: str, action: str, s: Services = Depends(svc), u: dict = operator):
    r = s.installer.row(i)
    label = {"start": "Démarrage", "stop": "Arrêt", "restart": "Redémarrage"}.get(action)
    if action == "check-update":
        return s.updates.check(i)
    if action == "backup":
        return {"task": s.tasks.submit("backup", f"Sauvegarde de {r['name']}", lambda t: s.backups.backup_app(t, i), user=u["username"], target=i)}
    if not label:
        raise HTTPException(422, "action inconnue")
    return {"task": s.tasks.submit(action, f"{label} de {r['name']}", lambda t: s.installer.control(t, i, action), user=u["username"], target=i)}


class Uninstall(BaseModel):
    delete_data: bool = False
    confirm: str = ""


@router.delete("/installs/{i}", status_code=202)
def uninstall(i: str, body: Uninstall, s: Services = Depends(svc), u: dict = operator):
    r = s.installer.row(i)
    if body.delete_data:
        if u["role"] != "admin":
            raise HTTPException(403, "seul un administrateur peut effacer des données")
        if body.confirm != i:
            raise HTTPException(422, "saisissez exactement le nom de l'installation pour confirmer l'effacement des données")
    return {"task": s.tasks.submit("uninstall", f"Désinstallation de {r['name']}" + (" et de ses données" if body.delete_data else ""), lambda t: s.installer.uninstall(t, i, body.delete_data), user=u["username"], target=i)}


# --- mises à jour ------------------------------------------------------------
@router.get("/updates")
def updates(s: Services = Depends(svc), _: dict = viewer):
    rows = s.db.all("SELECT u.*,i.name,i.critical,i.auto_update,i.app_id FROM updates u JOIN installs i ON i.id=u.install_id WHERE i.status<>'removed' ORDER BY u.available DESC,i.name")
    return {"items": [{**r, "detail": json.loads(r["detail"])} for r in rows], "history": s.db.all("SELECT h.*,i.name FROM update_history h LEFT JOIN installs i ON i.id=h.install_id ORDER BY h.id DESC LIMIT 50")}


@router.post("/updates/check", status_code=202)
def check(s: Services = Depends(svc), u: dict = operator):
    return {"task": s.tasks.submit("update-check", "Recherche de mises à jour", lambda t: check_all(s, t), user=u["username"], lane="background")}


# --- sauvegardes -------------------------------------------------------------
@router.get("/backups")
def backups(s: Services = Depends(svc), _: dict = viewer):
    return {"items": s.backups.list(), "recovery_ready": bool(s.db.setting("recovery_key")), "schedules": s.db.all("SELECT * FROM schedules"), "targets": [{"id": "nexus", "name": "NEXUS MEGA STORE"}] + s.db.all("SELECT id,name FROM installs WHERE status<>'removed' ORDER BY name")}


@router.post("/backups/nexus", status_code=202)
def backup_nexus(s: Services = Depends(svc), u: dict = operator):
    return {"task": s.tasks.submit("backup", "Sauvegarde de NEXUS", lambda t: s.backups.backup_nexus(t), user=u["username"], target="nexus")}


@router.post("/backups/all", status_code=202)
def backup_all(s: Services = Depends(svc), u: dict = operator):
    return {"task": s.tasks.submit("backup", "Sauvegarde complète", lambda t: s.backups.backup_all(t), user=u["username"], target="tout")}


class Phrase(BaseModel):
    passphrase: str = Field(min_length=12, max_length=200)


@router.put("/backups/recovery")
def recovery(body: Phrase, s: Services = Depends(svc), u: dict = admin):
    s.db.set_setting("recovery_key", s.db.vault.wrap(body.passphrase))
    s.db.audit(u["username"], "phrase de récupération définie", "nexus")
    return {"ok": True}


@router.post("/backups/{b}/verify")
def verify(b: str, s: Services = Depends(svc), _: dict = operator):
    m = s.backups.verify(b)
    return {"ok": True, "files": len(m["files"])}


@router.get("/backups/{b}/simulate")
def simulate(b: str, s: Services = Depends(svc), _: dict = operator):
    return s.backups.simulate(b)


class Restore(BaseModel):
    only: list[str] | None = None
    confirm: str
    mode: Literal["replace", "config", "copy"] = "replace"
    name: str = ""
    passphrase: str = ""


@router.post("/backups/{b}/restore", status_code=202)
def restore(b: str, body: Restore, s: Services = Depends(svc), u: dict = admin):
    r = s.db.one("SELECT * FROM backups WHERE id=?", (b,))
    if not r:
        raise HTTPException(404, "sauvegarde introuvable")
    if body.confirm != r["target"]:
        raise HTTPException(422, f"saisissez « {r['target']} » pour confirmer la restauration")
    if r["kind"] == "nexus":
        if body.mode != "replace":
            raise HTTPException(422, "une sauvegarde de NEXUS se restaure en entier")
        s.backups._key_for(b, body.passphrase)  # refus immédiat si la phrase manque ou est fausse

        def fn(t):
            t.secrets.add(body.passphrase)
            return s.backups.restore_nexus(t, b, body.passphrase)
    elif body.mode == "copy":
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", body.name) or s.db.val("SELECT 1 FROM installs WHERE id=?", (body.name,)):
            raise HTTPException(422, "choisissez un nom libre pour la copie (minuscules, chiffres et tirets)")

        def fn(t):
            return s.backups.restore_copy(t, b, body.name)
    elif body.mode == "config":
        def fn(t):
            return s.backups.restore_config(t, b)
    else:
        def fn(t):
            return s.backups.restore_app(t, b, body.only)
    return {"task": s.tasks.submit("restore", f"Restauration de {r['target']}", fn, user=u["username"], target=r["target"])}


@router.delete("/backups/{b}")
def del_backup(b: str, s: Services = Depends(svc), u: dict = admin):
    s.backups.delete(b)
    s.db.audit(u["username"], "suppression de sauvegarde", b)
    return {"ok": True}


# --- coffre : export chiffré et copies extérieures -----------------------------
class Export(BaseModel):
    passphrase: str = Field(min_length=12, max_length=200)


@router.post("/backups/{b}/export", status_code=202)
def export(b: str, body: Export, s: Services = Depends(svc), u: dict = admin):
    s.backups.path(b)

    def fn(t):
        t.secrets.add(body.passphrase)
        for f in s.coffre.tmp.glob("*.nexus"):  # un export oublié ne reste pas sur le disque
            if time.time() - f.stat().st_mtime > 3600:
                f.unlink(missing_ok=True)
        r = s.coffre.pack(b, s.coffre.tmp / f"{b}.nexus", body.passphrase)
        return {**r, "download": f"/api/exports/{b}.nexus"}
    return {"task": s.tasks.submit("export", f"Export chiffré de {b}", fn, user=u["username"], target=b)}


@router.get("/exports/{name}")
def download(name: str, s: Services = Depends(svc), u: dict = admin):
    f = s.coffre.tmp / name
    if not re.fullmatch(r"[\w-][\w.-]{1,120}\.nexus", name) or not f.is_file():
        raise HTTPException(404, "export introuvable ou déjà effacé (il est gardé une heure)")
    s.db.audit(u["username"], "téléchargement d'une sauvegarde chiffrée", name)
    return FileResponse(f, media_type="application/octet-stream", filename=name)


class Destination(BaseModel):
    kind: Literal["folder", "sftp", "s3"]
    name: str = Field(min_length=1, max_length=80)
    config: dict[str, str | int] = {}
    secret: dict[str, str] = {}
    keep: int = Field(default=5, ge=1, le=365)


@router.get("/destinations")
def destinations(s: Services = Depends(svc), _: dict = operator):
    return {"items": s.coffre.all(), "folder_ready": s.cfg.copies_dir.is_dir(), "recovery_ready": bool(s.db.setting("recovery_key"))}


@router.post("/destinations")
def add_destination(body: Destination, s: Services = Depends(svc), u: dict = admin):
    d = s.coffre.save(body.kind, body.name, body.config, body.secret, body.keep)
    s.db.audit(u["username"], "destination de sauvegarde ajoutée", body.name)
    return {"id": d}


@router.put("/destinations/{d}")
def edit_destination(d: str, body: Destination, s: Services = Depends(svc), u: dict = admin):
    s.coffre.save(body.kind, body.name, body.config, body.secret, body.keep, d)
    s.db.audit(u["username"], "destination de sauvegarde modifiée", body.name)
    return {"id": d}


@router.post("/destinations/{d}/test")
def test_destination(d: str, s: Services = Depends(svc), _: dict = admin):
    return s.coffre.test(d)


class Enabled(BaseModel):
    enabled: bool


@router.patch("/destinations/{d}")
def switch_destination(d: str, body: Enabled, s: Services = Depends(svc), u: dict = admin):
    s.db.run("UPDATE destinations SET enabled=? WHERE id=?", (int(body.enabled), d))
    s.db.audit(u["username"], "destination " + ("activée" if body.enabled else "suspendue"), d)
    return {"ok": True}


@router.delete("/destinations/{d}")
def del_destination(d: str, s: Services = Depends(svc), u: dict = admin):
    """Oublie la destination. Les copies déjà envoyées y restent."""
    s.db.run("DELETE FROM destinations WHERE id=?", (d,))
    s.db.audit(u["username"], "destination de sauvegarde retirée", d)
    return {"ok": True}


@router.get("/destinations/{d}/files")
def remote_files(d: str, s: Services = Depends(svc), _: dict = operator):
    return s.coffre.remote(d)


class Fetch(BaseModel):
    name: str
    passphrase: str = Field(default="", max_length=200)


@router.post("/destinations/{d}/fetch", status_code=202)
def fetch_copy(d: str, body: Fetch, s: Services = Depends(svc), u: dict = admin):
    return {"task": s.tasks.submit("backup", f"Récupération de {body.name[:80]}", lambda t: s.coffre.fetch(t, d, body.name, body.passphrase), user=u["username"], target=d)}


@router.post("/backups/{b}/copy/{d}", status_code=202)
def copy_backup(b: str, d: str, s: Services = Depends(svc), u: dict = operator):
    s.backups.path(b)
    return {"task": s.tasks.submit("backup", f"Copie extérieure de {b}", lambda t: s.coffre.copy(t, b, d), user=u["username"], target=b)}


class Schedule(BaseModel):
    every_hours: int = Field(ge=0, le=24 * 31)
    keep: int = Field(default=7, ge=1, le=365)


@router.put("/schedules/{target}")
def schedule(target: str, body: Schedule, s: Services = Depends(svc), u: dict = operator):
    if target != "nexus":
        s.installer.row(target)
    if body.every_hours:
        s.db.run("INSERT OR REPLACE INTO schedules VALUES(?,?,?,?)", (target, body.every_hours, body.keep, time.time() + body.every_hours * 3600))
    else:
        s.db.run("DELETE FROM schedules WHERE target=?", (target,))
    s.db.audit(u["username"], "planification de sauvegarde", target, detail=body.model_dump_json())
    return {"ok": True}
