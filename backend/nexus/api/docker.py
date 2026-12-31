import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..ai import redact
from ..app import Services, admin, operator, svc, viewer
from ..explain import container as diagnose_container

router = APIRouter(tags=["docker"])
CID = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$"


def cid(x: str) -> str:
    if not re.fullmatch(CID, x):
        raise HTTPException(422, "identifiant invalide")
    return x


@router.get("/docker/containers")
def containers(s: Services = Depends(svc), _: dict = viewer):
    return s.agent.get("/v1/containers")


@router.get("/docker/overview")
def centre(s: Services = Depends(svc), _: dict = viewer):
    """Centre Docker : une seule lecture pour toute la page. Les ressources des autres services sont seulement montrées."""
    cs, nets, vols, imgs = (s.agent.get(f"/v1/{k}") for k in ("containers", "networks", "volumes", "images"))
    stats, checks = {x["name"]: x for x in s.monitor.latest}, {x["install_id"]: x for x in s.monitor.overview()["checks"]}
    names = {r["id"]: r["name"] for r in s.db.all("SELECT id,name FROM installs WHERE status<>'removed'")}
    core = ("nexus-frontend", "nexus-backend", "nexus-docker-agent")
    groups: dict[str, dict] = {}
    for c in cs:
        own = c["name"] in core
        key = "nexus" if own else c["instance"] or c["stack"] or c["name"]
        g = groups.setdefault(key, {"id": key, "name": "NEXUS MEGA STORE" if own else names.get(c["instance"]) or key, "kind": "core" if own else "managed" if c["kind"] == "managed" else "adopted" if c["adopted"] else "external", "manager": "" if own else c["manager"], "containers": [], "networks": set(), "volumes": set(), "check": checks.get(c["instance"])})
        st = stats.get(c["name"]) or {}
        g["containers"].append({"id": c["id"], "name": c["name"], "service": c["service"], "image": c["image"], "state": c["state"], "status": c["status"], "ports": [p for p in c["ports"] if p["host"]], "can_control": c.get("can_control", False), **{k: st.get(k) for k in ("cpu", "memory", "rx", "tx")}})
        g["networks"] |= set(c["networks"])
        g["volumes"] |= {m["name"] or m["source"] for m in c["mounts"]}
    order = {"core": 0, "managed": 1, "adopted": 2}
    trouble = [{"name": c["name"], "text": c["status"], "id": c["id"]} for c in cs if "unhealthy" in str(c["status"]) or c["state"] in ("restarting", "dead")]
    return {"groups": [{**g, "networks": sorted(g["networks"]), "volumes": sorted(g["volumes"])} for g in sorted(groups.values(), key=lambda g: (order.get(g["kind"], 3), g["name"].lower()))], "trouble": trouble, "at": s.monitor.host.get("at"),
            "counts": {"containers": len(cs), "running": sum(c["state"] == "running" for c in cs), "external": sum(c["kind"] != "managed" and c["name"] not in core for c in cs), "networks": len(nets), "volumes": len(vols), "volumes_unused": sum(not v["used_by"] for v in vols), "images": len(imgs), "images_size": sum(i.get("size") or 0 for i in imgs)}}


@router.get("/docker/containers/{c}")
def container(c: str, s: Services = Depends(svc), u: dict = viewer):
    d = s.agent.get(f"/v1/containers/{cid(c)}")
    logs = s.agent.get(f"/v1/containers/{cid(c)}/logs", tail=60)["logs"] if d["state"] != "running" or d["restart_count"] >= 3 or d["health"] == "unhealthy" else ""
    x = diagnose_container(d, redact(logs))
    return {**d, "diagnosis": x and ({**x, "proof": ""} if u["role"] == "viewer" else x)}


@router.get("/docker/containers/{c}/logs")
def logs(c: str, tail: int = 300, s: Services = Depends(svc), _: dict = operator):
    return {"logs": redact(s.agent.get(f"/v1/containers/{cid(c)}/logs", tail=max(1, min(tail, 2000)))["logs"])}


@router.post("/docker/containers/{c}/{action}")
def control(c: str, action: str, s: Services = Depends(svc), u: dict = operator):
    if action not in ("start", "stop", "restart"):
        raise HTTPException(422, "action inconnue")
    try:
        r = s.agent.call("POST", f"/v1/containers/{cid(c)}/{action}")
    except Exception as e:
        s.db.audit(u["username"], f"conteneur : {action}", c, "refusé", str(e))
        raise
    s.db.audit(u["username"], f"conteneur : {action}", c)
    return r


class Adopt(BaseModel):
    confirm: str = Field(max_length=128)
    edit: bool = False


@router.get("/docker/containers/{c}/adoption")
def adoption(c: str, s: Services = Depends(svc), _: dict = admin):
    """Analyse préalable à une adoption volontaire."""
    x = next((k for k in s.agent.get("/v1/containers") if cid(c) in (k["id"], k["name"])), None)
    if not x:
        raise HTTPException(404, "conteneur introuvable")
    d = s.agent.get(f"/v1/containers/{x['id']}")
    warn = []
    if x["stack"]:
        warn.append(f"Il appartient à la stack « {x['stack']} » : l'arrêter peut casser les autres services.")
    if x["manager"]:
        warn.append(f"Gestionnaire actuel : {x['manager']}. Il peut annuler ou contredire vos actions.")
    if d["privileged"]:
        warn.append("Il fonctionne en mode privilégié.")
    if any("docker.sock" in str(m["source"]) for m in d["mounts"]):
        warn.append("Il a accès au socket Docker.")
    if d["network_mode"] == "host":
        warn.append("Il utilise le réseau du serveur.")
    return {"container": x, "detail": d, "warnings": warn, "allowed": x["can_adopt"], "scope": "Démarrer, arrêter et redémarrer uniquement. Ni suppression, ni recréation, ni mise à jour.", "edit_scope": "Modifier aussi sa configuration. Il est alors recréé à chaque changement ; l'ancien conteneur est gardé, arrêté, et revient seul en cas d'échec."}


@router.post("/docker/containers/{c}/adopt/confirm")
def adopt(c: str, body: Adopt, s: Services = Depends(svc), u: dict = admin):
    r = s.agent.call("POST", "/v1/adopt", {"name": cid(c), "confirm": body.confirm, "edit": body.edit})
    s.db.audit(u["username"], "adoption", c, detail="avec modification" if body.edit else "")
    return r


@router.delete("/docker/containers/{c}/adopt")
def release(c: str, s: Services = Depends(svc), u: dict = admin):
    r = s.agent.call("DELETE", f"/v1/adopt/{cid(c)}")
    s.db.audit(u["username"], "fin d'adoption", c)
    return r


@router.get("/docker/networks")
def networks(s: Services = Depends(svc), _: dict = viewer):
    return s.guard.overview()


@router.get("/docker/ports/free")
def free_ports(s: Services = Depends(svc), _: dict = viewer):
    return {"range": list(s.cfg.port_range), "free": s.guard.suggestions()}


@router.post("/docker/networks/diagnose", status_code=202)
def diagnose(s: Services = Depends(svc), u: dict = operator):
    return {"task": s.tasks.submit("diagnostic", "Diagnostic réseau", lambda t: s.guard.diagnose(), user=u["username"])}


class Report(BaseModel):
    report: str = Field(max_length=2_000_000)


@router.get("/docker/firewall")
def guard_state(s: Services = Depends(svc), _: dict = operator):
    """État du gardien du pare-feu, tel que l'agent le lit. Aucune écriture possible d'ici."""
    return s.guard.firewall()


@router.post("/docker/networks/firewall")
def firewall(body: Report, s: Services = Depends(svc), u: dict = admin):
    try:
        r = s.guard.import_firewall(body.report)
    except (ValueError, TypeError, AttributeError) as e:
        raise HTTPException(422, f"rapport illisible : {e}") from e
    s.db.audit(u["username"], "import du rapport de pare-feu")
    return r


@router.get("/docker/volumes")
def volumes(s: Services = Depends(svc), _: dict = viewer):
    kept = {r["id"] for r in s.db.all("SELECT id FROM installs WHERE status='removed'")}
    return [{**v, "orphan": v["managed"] and not v["used_by"], "kept": v["instance"] in kept} for v in s.agent.get("/v1/volumes")]


class Confirm(BaseModel):
    confirm: str = Field(max_length=300)


@router.post("/docker/volumes/{name}/remove")
def rm_volume(name: str, body: Confirm, s: Services = Depends(svc), u: dict = admin):
    if body.confirm != name:
        raise HTTPException(422, "saisissez exactement le nom du volume pour confirmer")
    r = s.agent.call("DELETE", f"/v1/volumes/{cid(name)}")
    s.db.audit(u["username"], "suppression de volume", name)
    return r


@router.get("/docker/images")
def images(s: Services = Depends(svc), _: dict = viewer):
    return s.agent.get("/v1/images")


class Image(BaseModel):
    image: str = Field(max_length=300)


@router.post("/docker/images/remove")
def rm_image(body: Image, s: Services = Depends(svc), u: dict = admin):
    r = s.agent.call("POST", "/v1/images/remove", {"image": body.image})
    s.db.audit(u["username"], "suppression d'image", body.image)
    return r
