"""NEXUS APPLICATION LAB : résultats des essais réels livrés avec NEXUS, et ceux faits sur ce serveur."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

LEVELS = ["Application découverte", "Métadonnées vérifiées", "Modèle valide", "Images disponibles", "Installation réussie", "Service vérifié", "Sauvegarde et restauration vérifiées", "Mise à jour et retour arrière vérifiés", "Vérifiée sur un UGREEN réel"]
FILE = Path(__file__).parent / "catalog" / "lab.jsonl"


def load(db, catalog, file: Path = FILE) -> int:
    """Charge les essais du laboratoire. Un essai ne vaut que pour le modèle exact qui a été essayé (empreinte identique)."""
    if not file.exists():
        return 0
    raw = file.read_bytes()
    sig = hashlib.sha256(raw).hexdigest()
    if db.setting("lab_file") == sig:
        return 0
    runs = [json.loads(x) for x in raw.decode("utf-8").splitlines() if x.strip()]
    with db.tx() as c:
        c.execute("DELETE FROM lab_runs WHERE host<>'ici'")
        for r in runs:
            c.execute("INSERT INTO lab_runs(template_hash,app_id,name,category,at,host,level,status,detail) VALUES(?,?,?,?,?,?,?,?,?)", (r.get("hash") or "", r.get("app"), r["nom"], r["categorie"], datetime.fromisoformat(r["date"]).timestamp(), r.get("hote", "laboratoire"), r["niveau"], r["etat"],
                      json.dumps({"levels": r["niveaux"], "error": r.get("erreur", ""), "seconds": r.get("secondes", 0), "memory": r.get("memoire", 0), "source": r.get("source", "")}, ensure_ascii=False)))
    catalog.retrust()
    best: dict[str, dict] = {}
    for r in runs:
        if r.get("hash") and r["niveau"] >= 4 and r["niveau"] >= best.get(r["hash"], {"niveau": 0})["niveau"]:
            best[r["hash"]] = r
    for h, r in best.items():
        if not db.val("SELECT 1 FROM tests WHERE template_hash=?", (h,)):
            catalog.record_test(h, r["app"], "verified" if r["niveau"] >= 5 else "tested", f"laboratoire : {r.get('hote', '')}", "ugreen" if "L8" in r["niveaux"] else "laboratoire", r.get("memoire", 0) or 0)
    db.set_setting("lab_file", sig)
    return len(runs)


def overview(db) -> dict:
    rows = db.all("SELECT l.*,a.name app_name,a.logo<>'' has_logo FROM lab_runs l LEFT JOIN apps a ON a.id=l.app_id ORDER BY l.at DESC")
    last: dict[str, dict] = {}
    for r in rows:
        r["detail"] = json.loads(r["detail"])
        k = r["app_id"] or r["name"]
        if k not in last or r["level"] > last[k]["level"]:
            last[k] = r
    apps = sorted(last.values(), key=lambda r: (-r["level"], r["name"].lower()))
    return {"levels": LEVELS, "apps": apps, "runs": len(rows), "reached": [sum(f"L{n}" in r["detail"]["levels"] for r in apps) for n in range(len(LEVELS))]}
