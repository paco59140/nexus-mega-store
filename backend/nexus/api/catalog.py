import hashlib
import io
import json
import re
import tarfile
import time
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from .. import lab
from ..app import Services, admin, heavy, operator, svc, viewer
from ..catalog import dedupe
from ..catalog.adapters import REGISTRY, SourceTree
from ..catalog.badges import LABELS
from ..compose import ComposeError, Context, build, load_yaml
from ..models import STATES
from ..netsafe import FetchError, UnsafeURL, check_url, fetch
from ..security import analyse

router = APIRouter(tags=["catalogue"])
IMG = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "image/svg+xml": "svg", "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico"}


def sync_all(s: Services, t, only: list[str] | None, force: bool = False) -> dict:
    ids = [r["id"] for r in s.db.all("SELECT id FROM sources WHERE enabled=1 AND url<>'' ORDER BY priority DESC") if not only or r["id"] in only]
    return heavy(s, "sync_many", ids, force, t=t)


@router.get("/lab")
def laboratory(s: Services = Depends(svc), _: dict = viewer):
    return lab.overview(s.db)


@router.get("/catalog/meta")
def meta(s: Services = Depends(svc), _: dict = viewer):
    n = {r["category"]: r["n"] for r in s.db.all("SELECT category,COUNT(*) n FROM apps GROUP BY category")}
    return {"categories": [{**c, "count": n.get(c["id"], 0)} for c in s.db.all("SELECT id,fr,en,custom FROM categories ORDER BY position,fr")], "states": [{"id": k, "label": v} for k, v in STATES.items()],
            "sources": s.db.all("SELECT id,name FROM sources WHERE enabled=1 ORDER BY priority DESC"), "read": s.db.one("SELECT COUNT(*) n FROM sources WHERE enabled=1 AND url<>'' AND entries>0")["n"], "formats": [{"id": k, "label": a.label} for k, a in REGISTRY.items() if k not in ("linuxserver", "awesome", "truenas", "unraid")], "counts": s.catalog.counts(), "badges": [{"id": k, "fr": v[0], "en": v[1]} for k, v in LABELS.items()]}


@router.get("/catalog/apps")
def apps(q: str = "", category: str = "", state: str = "", source: str = "", risk: str = "", sort: str = "relevance", page: int = 1, size: int = 48, license: str = "", arch: str = "", gpu: str = "", max_memory: int = 0, containers: str = "", maintenance: str = "",
         french: bool = False, installed: str = "", favorite: bool = False, since: str = "", min_sources: int = 0, lab_min: int = 0, trust_min: int = 0, badge: str = "", s: Services = Depends(svc), u: dict = viewer):
    states = {"installable": ["valid", "compatible", "tested", "verified"]}.get(state, [x for x in state.split(",") if x])
    return s.catalog.search(q[:200], category, states, source, risk, sort, page, size, u["id"], license=license, arch=arch, gpu=gpu, max_memory=max_memory << 20, containers=containers, maintenance=maintenance, french=french, installed=installed, favorite=favorite,
                            since=since, min_sources=min_sources, lab_min=lab_min, trust_min=trust_min, badges=[b for b in badge.split(",") if b][:6])


@router.get("/catalog/shelves")
def shelves(s: Services = Depends(svc), u: dict = viewer):
    return s.catalog.shelves(u["id"])


@router.get("/catalog/compare")
def compare(ids: str, s: Services = Depends(svc), _: dict = viewer):
    return s.catalog.compare([i for i in ids[:600].split(",") if i][:4])


@router.get("/catalog/apps/{app_id}")
def app(app_id: str, s: Services = Depends(svc), u: dict = viewer):
    a = s.catalog.app(app_id)
    if not a:
        raise HTTPException(404, "application introuvable")
    a["favorite"] = bool(s.db.val("SELECT 1 FROM favorites WHERE user_id=? AND app_id=?", (u["id"], app_id)))
    a["installs"] = s.db.all("SELECT id,name,status FROM installs WHERE app_id=?", (app_id,))
    return a


@router.get("/catalog/apps/{app_id}/logo")
def logo(app_id: str, s: Services = Depends(svc), _: dict = viewer):
    """Logos relayés et mis en cache : le navigateur ne contacte jamais un site tiers."""
    url = s.db.val("SELECT logo FROM apps WHERE id=?", (app_id,))
    if not url:
        raise HTTPException(404, "pas de logo")
    d = s.cfg.data_dir / "logos"
    d.mkdir(exist_ok=True)
    h = hashlib.sha256(url.encode()).hexdigest()[:32]
    hit = next(d.glob(h + ".*"), None)
    if hit and hit.suffix == ".none" and time.time() - hit.stat().st_mtime < 86400:
        raise HTTPException(404, "logo indisponible")
    if not hit or hit.suffix == ".none":
        try:
            r = fetch(url, limit=600_000, timeout=8)
            ext = IMG.get(r.headers.get("content-type", "").split(";")[0].strip())
            if not ext and re.search(rb"<svg[\s>]", r.content[:1000]):
                ext = "svg"
            if r.status_code != 200 or not ext:
                raise FetchError("pas une image")
            hit and hit.unlink(missing_ok=True)
            hit = d / f"{h}.{ext}"
            hit.write_bytes(r.content)
        except (FetchError, UnsafeURL, OSError):
            (d / f"{h}.none").touch()
            raise HTTPException(404, "logo indisponible") from None
    mime = next(k for k, v in IMG.items() if v == hit.suffix[1:])
    return Response(hit.read_bytes(), media_type=mime, headers={"Cache-Control": "private, max-age=604800", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


@router.put("/catalog/apps/{app_id}/favorite")
def favorite(app_id: str, s: Services = Depends(svc), u: dict = viewer):
    if not s.db.val("SELECT 1 FROM apps WHERE id=?", (app_id,)):
        raise HTTPException(404, "application introuvable")
    s.db.run("INSERT OR IGNORE INTO favorites VALUES(?,?,?)", (u["id"], app_id, time.time()))
    return {"favorite": True}


@router.delete("/catalog/apps/{app_id}/favorite")
def unfavorite(app_id: str, s: Services = Depends(svc), u: dict = viewer):
    s.db.run("DELETE FROM favorites WHERE user_id=? AND app_id=?", (u["id"], app_id))
    return {"favorite": False}


# --- regroupement manuel -----------------------------------------------------
class Merge(BaseModel):
    app: str
    other: str


class Split(BaseModel):
    templates: list[int] = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=80)


def decide(s: Services, user: str, kind: str, templates: list[dict], name: str, detail: str) -> dict:
    s.db.run("INSERT INTO catalog_decisions(at,user,kind,data) VALUES(?,?,?,?)", (time.time(), user, kind, json.dumps({"templates": [[t["source_id"], t["entry"]] for t in templates], "name": name, "detail": detail}, ensure_ascii=False)))
    heavy(s, "rebuild")
    s.db.audit(user, "fusion de fiches" if kind == "merge" else "séparation de fiche", name or templates[0]["app_id"], detail=detail)
    return {"app": s.db.val("SELECT app_id FROM templates WHERE id=?", (templates[0]["id"],))}


@router.get("/catalog/decisions")
def decisions(s: Services = Depends(svc), _: dict = viewer):
    return [{**r, "data": json.loads(r["data"])} for r in s.db.all("SELECT * FROM catalog_decisions ORDER BY id DESC LIMIT 200")]


@router.post("/catalog/merge", status_code=201)
def merge(body: Merge, s: Services = Depends(svc), u: dict = operator):
    a, b = (s.db.all("SELECT id,source_id,entry,app_id FROM templates WHERE app_id=? ORDER BY id", (x,)) for x in (body.app, body.other))
    if not a or not b or body.app == body.other:
        raise HTTPException(422, "choisissez deux applications différentes du catalogue")
    return decide(s, u["username"], "merge", [*a, *b], "", f"{body.other} rejoint {body.app}")


@router.post("/catalog/split", status_code=201)
def split(body: Split, s: Services = Depends(svc), u: dict = operator):
    t = s.db.all(f"SELECT id,source_id,entry,app_id FROM templates WHERE id IN ({','.join('?' * len(body.templates))})", body.templates)
    if len(t) != len(set(body.templates)) or len({x["app_id"] for x in t}) != 1:
        raise HTTPException(422, "les modèles choisis doivent appartenir à la même application")
    if s.db.val("SELECT COUNT(*) FROM templates WHERE app_id=?", (t[0]["app_id"],)) == len(t):
        raise HTTPException(422, "laissez au moins un modèle dans l'application d'origine")
    return decide(s, u["username"], "split", t, body.name, f"{len(t)} modèle(s) quittent {t[0]['app_id']}")


@router.delete("/catalog/decisions/{did}")
def undo_decision(did: int, s: Services = Depends(svc), u: dict = operator):
    if not s.db.run("UPDATE catalog_decisions SET undone=? WHERE id=? AND undone IS NULL", (time.time(), did)).rowcount:
        raise HTTPException(404, "décision introuvable ou déjà annulée")
    heavy(s, "rebuild")
    s.db.audit(u["username"], "annulation d'un regroupement", str(did))
    return {"ok": True}


class AppEdit(BaseModel):
    category: str | None = None


@router.patch("/catalog/apps/{app_id}")
def edit(app_id: str, body: AppEdit, s: Services = Depends(svc), u: dict = operator):
    if body.category and not s.db.val("SELECT 1 FROM categories WHERE id=?", (body.category,)):
        raise HTTPException(422, "catégorie inconnue")
    s.db.run("INSERT INTO app_overrides(app_id,category) VALUES(?,?) ON CONFLICT(app_id) DO UPDATE SET category=excluded.category", (app_id, body.category))
    heavy(s, "rebuild")
    s.db.audit(u["username"], "changement de catégorie", app_id, detail=body.category or "automatique")
    return {"ok": True}


@router.post("/catalog/apps/{app_id}/translate")
def translate(app_id: str, s: Services = Depends(svc), u: dict = operator):
    a = s.db.one("SELECT description,description_fr FROM apps WHERE id=?", (app_id,))
    if not a or not a["description"]:
        raise HTTPException(404, "aucune description à traduire")
    try:
        text = s.ai.translate(a["description"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"traduction impossible : {e}") from e
    s.db.run("INSERT INTO app_overrides(app_id,description_fr,description_fr_by) VALUES(?,?,'ia') ON CONFLICT(app_id) DO UPDATE SET description_fr=excluded.description_fr,description_fr_by='ia'", (app_id, text))
    s.db.run("UPDATE apps SET description_fr=? WHERE id=?", (text, app_id))
    s.db.audit(u["username"], "traduction par IA", app_id)
    return {"description_fr": text}


# --- catégories --------------------------------------------------------------
class Category(BaseModel):
    fr: str = Field(min_length=2, max_length=60)
    en: str = Field(default="", max_length=60)


@router.post("/catalog/categories", status_code=201)
def add_category(body: Category, s: Services = Depends(svc), u: dict = operator):
    cid = dedupe.slug(body.fr)
    if not cid or s.db.val("SELECT 1 FROM categories WHERE id=?", (cid,)):
        raise HTTPException(409, "cette catégorie existe déjà")
    s.db.run("INSERT INTO categories VALUES(?,?,?,1,200)", (cid, body.fr, body.en or body.fr))
    s.db.audit(u["username"], "création de catégorie", cid)
    return {"id": cid}


@router.delete("/catalog/categories/{cid}")
def del_category(cid: str, s: Services = Depends(svc), u: dict = operator):
    if not s.db.run("DELETE FROM categories WHERE id=? AND custom=1", (cid,)).rowcount:
        raise HTTPException(409, "seules les catégories personnalisées peuvent être supprimées")
    s.db.run("UPDATE app_overrides SET category=NULL WHERE category=?", (cid,))
    heavy(s, "rebuild")
    s.db.audit(u["username"], "suppression de catégorie", cid)
    return {"ok": True}


# --- sources -----------------------------------------------------------------
class Source(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    format: str
    url: str = Field(max_length=500)
    ref: str = Field(default="", max_length=120)


class SourceEdit(BaseModel):
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=100)
    every_hours: int | None = Field(default=None, ge=0, le=8760)


@router.get("/sources")
def sources(s: Services = Depends(svc), _: dict = viewer):
    return s.db.all("SELECT s.*,(SELECT COUNT(DISTINCT app_id) FROM templates t WHERE t.source_id=s.id) apps FROM sources s ORDER BY priority DESC,name")


@router.get("/sources/{sid}/errors")
def source_errors(sid: str, s: Services = Depends(svc), _: dict = viewer):
    return s.db.all("SELECT entry,error FROM import_errors WHERE source_id=? LIMIT 500", (sid,))


@router.post("/sources", status_code=201)
def add_source(body: Source, s: Services = Depends(svc), u: dict = admin):
    if body.format not in REGISTRY or body.format == "linuxserver":
        raise HTTPException(422, "format inconnu")
    check_url(body.url)
    sid = "perso-" + (dedupe.slug(body.name)[:40] or "source")
    if s.db.val("SELECT 1 FROM sources WHERE id=? OR url=?", (sid, body.url)):
        raise HTTPException(409, "cette source existe déjà")
    s.db.run("INSERT INTO sources(id,name,format,url,ref,homepage,priority,note) VALUES(?,?,?,?,?,?,20,'Source ajoutée par un administrateur.')", (sid, body.name, body.format, body.url, body.ref, body.url))
    s.db.audit(u["username"], "ajout de source", sid, detail=body.url)
    return {"id": sid}


@router.patch("/sources/{sid}")
def edit_source(sid: str, body: SourceEdit, s: Services = Depends(svc), u: dict = admin):
    r = s.db.one("SELECT * FROM sources WHERE id=?", (sid,))
    if not r:
        raise HTTPException(404, "source introuvable")
    if body.enabled and r["license"].startswith("PolyForm Strict"):
        raise HTTPException(409, "source bloquée : sa licence n'autorise pas la conversion de ses modèles")
    s.db.run("UPDATE sources SET enabled=?,priority=? WHERE id=?", (r["enabled"] if body.enabled is None else int(body.enabled), r["priority"] if body.priority is None else body.priority, sid))
    if body.every_hours is not None:
        s.db.run("UPDATE sources SET every_hours=?,next_sync=? WHERE id=?", (body.every_hours, time.time() + body.every_hours * 3600, sid))
    if body.enabled is not None or body.priority is not None:
        heavy(s, "rebuild")
    s.db.audit(u["username"], "modification de source", sid, detail=body.model_dump_json(exclude_none=True))
    return {"ok": True}


@router.delete("/sources/{sid}")
def del_source(sid: str, s: Services = Depends(svc), u: dict = admin):
    if not s.db.run("DELETE FROM sources WHERE id=? AND builtin=0", (sid,)).rowcount:
        raise HTTPException(409, "une source intégrée se désactive, elle ne se supprime pas")
    heavy(s, "rebuild")
    s.db.audit(u["username"], "suppression de source", sid)
    return {"ok": True}


@router.post("/sources/{sid}/test")
def test_source(sid: str, s: Services = Depends(svc), _: dict = operator):
    return s.catalog.probe(sid)


@router.get("/sources/{sid}/snapshots")
def snapshots(sid: str, s: Services = Depends(svc), _: dict = viewer):
    return s.db.all("SELECT id,at,revision,entries,complete,length(data) size FROM source_snapshots WHERE source_id=? ORDER BY id DESC", (sid,))


@router.post("/sources/{sid}/snapshots/{snap}/restore", status_code=202)
def restore_snapshot(sid: str, snap: int, s: Services = Depends(svc), u: dict = admin):
    if not s.db.val("SELECT 1 FROM source_snapshots WHERE id=? AND source_id=?", (snap, sid)):
        raise HTTPException(404, "instantané introuvable")
    return {"task": s.tasks.submit("sync", f"Retour de la source {sid} à un contenu précédent", lambda t: heavy(s, "restore_snapshot", sid, snap, t=t), user=u["username"], target=sid, lane="background")}


class Sync(BaseModel):
    sources: list[str] | None = None
    force: bool = False  # relire même ce qui n’a pas changé


@router.post("/sources/sync", status_code=202)
def sync(body: Sync, s: Services = Depends(svc), u: dict = operator):
    if s.db.val("SELECT 1 FROM tasks WHERE kind='sync' AND status IN('queued','running')"):
        raise HTTPException(409, "une synchronisation est déjà en cours")
    return {"task": s.tasks.submit("sync", "Synchronisation du catalogue", lambda t: sync_all(s, t, body.sources, body.force), user=u["username"], lane="background")}


# --- import ------------------------------------------------------------------
class ComposeImport(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    yaml: str = Field(max_length=1_000_000)


def store_local(s: Services, files: dict[str, str], fmt: str, user: str) -> dict:
    """Ajoute des entrées à la source locale correspondante, sans toucher aux autres."""
    sid = f"local-{fmt}"
    s.db.run("INSERT OR IGNORE INTO sources(id,name,format,url,priority,note) VALUES(?,?,?,'',95,'Applications importées sur ce serveur.')", (sid, f"Mes imports ({REGISTRY[fmt].label})", fmt))
    d = s.cfg.data_dir / "imports" / fmt
    root = d.resolve()
    for p, c in files.items():
        f = (d / p).resolve()
        if not f.is_relative_to(root):
            raise HTTPException(422, "chemin refusé dans l'archive")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(c, encoding="utf-8", newline="\n")
    res = s.catalog.sync(sid, tree=SourceTree(d), rebuild=False)
    heavy(s, "rebuild")
    s.db.audit(user, "importation", sid, detail=", ".join(list(files)[:5]))
    return {**res, "source": sid, "errors": s.db.all("SELECT entry,error FROM import_errors WHERE source_id=?", (sid,))}


@router.post("/import/analyse")
def analyse_compose(body: ComposeImport, _: dict = operator):
    m = build(load_yaml(body.yaml), Context(), key=dedupe.slug(body.name) or "application", name=body.name)
    return {"manifest": m.model_dump(exclude={"files"}), "risk": analyse(m)}


@router.post("/import/compose", status_code=201)
def import_compose(body: ComposeImport, s: Services = Depends(svc), u: dict = operator):
    build(load_yaml(body.yaml), Context(), key="x", name=body.name)
    key = dedupe.slug(body.name)
    if not key:
        raise HTTPException(422, "nom invalide")
    res = store_local(s, {f"{key}/compose.yml": f"# nexus-name: {' '.join(body.name.split())}\n{body.yaml}"}, "compose", u["username"])
    t = s.db.one("SELECT id,app_id FROM templates WHERE source_id='local-compose' AND entry=?", (f"{key}/compose.yml",))
    return {**res, "template_id": t and t["id"], "app_id": t and t["app_id"]}


class ImageImport(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    image: str = Field(max_length=300, pattern=r"^[a-z0-9][a-zA-Z0-9._/:@-]+$")
    ports: list[str] = Field(default=[], max_length=30)
    volumes: list[str] = Field(default=[], max_length=30)
    environment: dict[str, str] = {}


@router.post("/import/image", status_code=201)
def import_image(body: ImageImport, s: Services = Depends(svc), u: dict = operator):
    """Une image n'est installable que si ses ports et volumes sont documentés par l'utilisateur."""
    if not body.ports and not body.volumes:
        raise HTTPException(422, "indiquez au moins un port ou un volume : une image seule ne suffit pas à décrire une application")
    import yaml
    doc = {"services": {dedupe.slug(body.name) or "app": {"image": body.image, "ports": body.ports, "volumes": body.volumes, "environment": body.environment, "restart": "unless-stopped"}}}
    return import_compose(ComposeImport(name=body.name, yaml=yaml.safe_dump(doc)), s, u)


MAX_ARCHIVE, MAX_FILES = 30_000_000, 5000


def read_archive(raw: bytes) -> dict[str, str]:
    """Lecture en mémoire : ni liens, ni chemins absolus, ni bombes de décompression."""
    out, total = {}, 0

    def add(name: str, size: int, read) -> None:
        nonlocal total
        name = name.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/") or ":" in name.split("/")[0] or "\0" in name:
            raise HTTPException(422, f"archive refusée : chemin dangereux ({name[:80]})")
        total += size
        if total > MAX_ARCHIVE or len(out) > MAX_FILES:
            raise HTTPException(413, "archive refusée : contenu trop volumineux une fois décompressé")
        if size > 1_000_000 or not re.search(r"\.(ya?ml|json|toml|md|conf|env|cfg|ini|sh)$|/data/|/config/", name):
            return
        data = read(1_000_001)
        if len(data) > 1_000_000:
            raise HTTPException(413, "archive refusée : taille annoncée fausse")
        try:
            out[name] = data.decode()
        except UnicodeDecodeError:
            pass
    try:
        if raw[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                for i in z.infolist():
                    if (i.external_attr >> 16) & 0o170000 == 0o120000:
                        raise HTTPException(422, "archive refusée : lien symbolique")
                    if not i.is_dir():
                        with z.open(i) as f:
                            add(i.filename, i.file_size, f.read)
        else:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r|*") as t:
                for i in t:
                    if i.issym() or i.islnk() or i.isdev():
                        raise HTTPException(422, "archive refusée : lien ou fichier spécial")
                    if i.isfile():
                        add(i.name, i.size, t.extractfile(i).read)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, RuntimeError, NotImplementedError) as e:
        raise HTTPException(422, f"archive illisible : {type(e).__name__}") from e
    return out


@router.post("/import/archive", status_code=201)
def import_archive(file: UploadFile, format: str = "compose", s: Services = Depends(svc), u: dict = admin):
    if format not in REGISTRY or format in ("linuxserver", "portainer"):
        raise HTTPException(422, "format inconnu")
    files = read_archive(file.file.read(5_000_001))
    if not list(REGISTRY[format].entries(SourceTree(files=files))):
        raise HTTPException(422, f"aucune application au format « {REGISTRY[format].label} » dans cette archive")
    return store_local(s, files, format, u["username"])


@router.post("/import/manifest", status_code=201)
async def import_manifest(request: Request, s: Services = Depends(svc), u: dict = operator):
    from starlette.concurrency import run_in_threadpool

    from ..models import Manifest
    raw = (await request.body()).decode("utf-8", "strict")
    try:
        m = Manifest.model_validate(json.loads(raw) if raw.lstrip().startswith("{") else load_yaml(raw))
    except (ValueError, ComposeError) as e:
        raise HTTPException(422, f"manifeste NEXUS invalide : {str(e)[:800]}") from e
    return await run_in_threadpool(store_local, s, {f"{dedupe.slug(m.key) or 'app'}/nexus.json": m.model_dump_json()}, "nexus", u["username"])
