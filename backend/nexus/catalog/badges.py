"""Badges d'une application. Chacun repose sur une donnée vérifiable et donne sa raison ; sans donnée, pas de badge."""
import re
from datetime import date

OPEN = re.compile(r"\b(A?GPL|LGPL|GNU|MIT|APACHE|BSD|MPL|ISC|EUPL|UNLICENSE|WTFPL|ZLIB|ARTISTIC|CC0|EPL|CECILL|OSL|0BSD|POSTGRESQL|AFL|BLUEOAK|VIM|NCSA|CDDL|CPAL|BEERWARE)\b", re.I)
CLOSED = re.compile(r"proprietary|⊘|commons.clause|\bBUSL?\b|business source|SSPL|elastic.?(license|v2)|PolyForm|fair.?(code|source)|sustainable|source.?available|non.?commercial|-NC\b", re.I)
FREEMIUM = re.compile(r"\bfreemium\b|\bfree tier\b|\bpaid (plan|version|tier|features?)\b|\b(premium|pro|enterprise) (licen[cs]e|subscription|plan|version|features?) (is |are )?(required|available|needed)\b", re.I)
HOME = {"casaos", "umbrel", "runtipi", "unraid", "linuxserver", "truenas", "cosmos", "dockstarter"}
LABELS = {
    "open-source": ("Open source", "Open source"), "free": ("Gratuit", "Free"), "freemium": ("Freemium", "Freemium"), "nas": ("Compatible NAS", "NAS compatible"), "ugreen": ("Compatible UGREEN", "UGREEN compatible"),
    "arm64": ("ARM64", "ARM64"), "amd64": ("AMD64", "AMD64"), "intel-gpu": ("Intel iGPU", "Intel iGPU"), "gpu-optional": ("GPU recommandé", "GPU recommended"), "gpu-required": ("GPU obligatoire", "GPU required"),
    "light": ("Faible consommation", "Low footprint"), "tested": ("Application testée", "Tested"), "ugreen-verified": ("Installation vérifiée sur UGREEN", "Verified on UGREEN"), "multi": ("Installation multiconteneur", "Multi-container"),
    "active": ("Maintenance active", "Actively maintained"), "abandoned": ("Projet abandonné", "Abandoned"), "high-risk": ("Risque élevé", "High risk"), "insufficient": ("Informations insuffisantes", "Insufficient information"),
}


def age(day: str, today: date) -> int | None:
    try:
        return max(0, (today - date.fromisoformat(day[:10])).days)
    except ValueError:
        return None


def compute(a: dict, formats: set[str], ms: list, tests: list[dict], today: date) -> list[dict]:
    """a : champs réunis de l'application ; ms : ses modèles ; tests : essais réels enregistrés."""
    out = []

    def add(bid: str, why: str) -> None:
        out.append({"id": bid, "why": why})
    lic, installable = a["license"], a["state"] in ("valid", "compatible", "tested", "verified")
    if lic and OPEN.search(lic) and not CLOSED.search(lic):
        add("open-source", f"licence {lic}")
        add("free", f"logiciel libre, licence {lic}")
    elif FREEMIUM.search(a["description"]):
        add("freemium", "offre payante citée dans la description de la source")
    best = a["best"]
    devices = " ".join(d for s in best.services for d in s.devices)
    if installable and formats & HOME:
        add("nas", "modèle installable publié par un catalogue pour serveurs domestiques")
    if installable and "amd64" in a["architectures"] and a["risk"] != "critical" and not best.requires_gpu:
        add("ugreen", "compatible par déduction : architecture amd64 déclarée, aucun accès interdit, pas de GPU exigé. Non essayé sur UGREEN")
    for x in ("amd64", "arm64"):
        if x in a["architectures"]:
            add(x, "architecture déclarée par une source")
    if "/dev/dri" in devices:
        add("intel-gpu", "le modèle utilise /dev/dri, l'accélération des puces Intel")
    if best.requires_gpu:
        add("gpu-required", "le modèle réserve un GPU")
    elif any(m.requires_gpu or any("/dev/dri" in d or "nvidia" in d for s in m.services for d in s.devices) for m in ms):
        add("gpu-optional", "une variante du modèle utilise un GPU")
    mem = next((t["memory"] for t in tests if t.get("memory")), 0)
    if 0 < mem <= 256 << 20:
        add("light", f"{mem >> 20} Mio mesurés pendant un essai réel")
    elif not mem and 0 < a["min_memory"] <= 256 << 20:
        add("light", f"{a['min_memory'] >> 20} Mio demandés par la source")
    if tests:
        add("tested", "installation réelle réussie avec NEXUS")
    if any(t.get("host") == "ugreen" and t["level"] == "verified" for t in tests):
        add("ugreen-verified", "installée et vérifiée sur un serveur UGREEN")
    if len(best.services) > 1:
        add("multi", f"{len(best.services)} conteneurs")
    n = age(a["released"], today)
    if a["archived"]:
        add("abandoned", "dépôt archivé par ses auteurs")
    elif a["state"] == "deprecated":
        add("abandoned", "modèle déclaré obsolète par sa source")
    elif n is not None and n > 3 * 365:
        add("abandoned", f"dernière publication connue le {a['released']}")
    elif n is not None and n <= 365:
        add("active", f"dernière publication connue le {a['released']}")
    if a["risk"] in ("high", "critical"):
        add("high-risk", "voir l'analyse de sécurité")
    if a["state"] in ("discovered", "metadata", "incomplete"):
        add("insufficient", "aucun modèle complet : installation impossible en l'état")
    return out
