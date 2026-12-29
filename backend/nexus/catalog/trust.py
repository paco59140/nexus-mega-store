"""Indice de confiance sur 100 : un calcul simple, montré ligne par ligne.

Une donnée inconnue rapporte zéro point et fait baisser la couverture. L'indice aide à comparer ; il ne garantit pas la sécurité d'une application."""
from .badges import CLOSED, OPEN

INSTALLABLE = ("valid", "compatible", "tested", "verified")
# (identifiant, libellé, points possibles)
CRITERIA = [("sources", "Provenance", 20), ("maintenance", "Maintenance du projet", 20), ("risk", "Accès demandés au serveur", 20), ("model", "Modèle d'installation", 15), ("license", "Licence", 10), ("lab", "Essai réel par NEXUS", 10), ("trace", "Traçabilité", 5)]
NOTE = "Indice d'aide au choix, calculé à partir des catalogues lus et des essais de NEXUS. Ce n'est pas une garantie de sécurité."


def score(a: dict, lab: int = 0) -> dict:
    """a : ligne de la table « apps ». Rend {score, coverage, level, details, cap}."""
    out, known = {}, {}

    def put(k: str, pts: float, why: str, ok: bool = True) -> None:
        out[k], known[k] = (pts, why), ok
    n = a["sources"]
    put("sources", 20 if n >= 5 else 15 if n >= 3 else 11 if n == 2 else 6, f"{n} catalogue(s) publient cette application")
    if a["maintenance"] == "active":
        put("maintenance", 20, f"dernière publication connue le {a['released']}")
    elif a["maintenance"] == "abandoned":
        put("maintenance", 0, "projet archivé, obsolète ou sans publication depuis plus de trois ans")
    elif a["released"]:
        put("maintenance", 8, f"dernière publication connue le {a['released']}, il y a plus d'un an")
    else:
        put("maintenance", 0, "date de dernière publication inconnue", False)
    if a["services"]:
        put("risk", {"low": 20, "medium": 13, "high": 4}.get(a["risk"], 0), {"low": "aucun accès sensible demandé", "medium": "quelques accès à surveiller", "high": "accès étendus au serveur"}.get(a["risk"], "accès critiques au serveur"))
    else:
        put("risk", 0, "aucun modèle à analyser", False)
    full = a["state"] in INSTALLABLE
    put("model", 15 if full else 0, "modèle complet et valide" if full else "aucun modèle installable en l'état")
    lic = a["license"]
    if not lic:
        put("license", 0, "licence non indiquée par les catalogues", False)
    elif OPEN.search(lic) and not CLOSED.search(lic):
        put("license", 10, f"logiciel libre, licence {lic}"[:120])
    else:
        put("license", 5, f"licence déclarée : {lic}"[:120])
    if lab:
        put("lab", 10 if lab >= 5 else 6 if lab >= 4 else 3, f"niveau L{lab} atteint au laboratoire")
    else:
        put("lab", 0, "jamais essayée par NEXUS", False)
    links = (3 if a["repository"] else 0) + (2 if a["website"] or a["documentation"] else 0)
    put("trace", links, "code source et site officiels connus" if links == 5 else "liens officiels incomplets" if links else "aucun lien officiel connu", bool(links))
    total, cap = round(sum(p for p, _ in out.values())), None
    for bad, limit, why in ((a["state"] == "blocked", 15, "modèle bloqué par la politique de sécurité"), (a["risk"] == "critical", 30, "accès critiques au serveur"), (a["maintenance"] == "abandoned", 45, "projet abandonné")):
        if bad and total > limit:
            total, cap = limit, f"plafonné à {limit} : {why}"
            break
    cover = sum(w for k, _, w in CRITERIA if known[k])
    level = "insufficient" if cover < 50 else "high" if total >= 75 else "medium" if total >= 50 else "low"
    return {"score": total, "coverage": cover, "level": level, "cap": cap, "note": NOTE, "details": [{"id": k, "label": lb, "points": out[k][0], "max": w, "why": out[k][1], "known": known[k]} for k, lb, w in CRITERIA]}


assert sum(w for *_, w in CRITERIA) == 100
