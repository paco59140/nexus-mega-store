"""COMPATIBILITY ENGINE : reconnaît le système du serveur et dit ce qui est prouvé, et ce qui ne l'est pas."""
import re

LEVELS = {"certified": "Certifiée", "tested": "Essayée", "analysed": "Analysée", "theoretical": "Théorique"}
# (identifiant, nom, preuve disponible, priorité annoncée, particularités)
PLATFORMS = [
    ("ugos", "UGREEN UGOS Pro", "tested", "maximale", ["Le pare-feu d'UGOS peut couper les échanges entre conteneurs : le gardien facultatif de NEXUS pose les règles nécessaires.", "La V1.1.1 fonctionne sur un DXP4800 Pro. La V1.2.0 n'y a pas encore été essayée."]),
    ("debian", "Debian", "tested", "maximale", ["Essayée avec Debian 13 et Docker 29 sur un processeur AMD64."]),
    ("ubuntu", "Ubuntu", "analysed", "maximale", ["Même moteur Docker et mêmes scripts que Debian. Le paquet Docker « snap » limite l'accès aux dossiers : préférez le dépôt officiel de Docker."]),
    ("synology", "Synology DSM", "analysed", "élevée", ["Container Manager doit fournir Docker 24 ou plus récent, ce qui dépend du modèle et de la version de DSM.", "Les dossiers partagés sont sous /volume1. Le scanner et les scripts demandent un accès SSH administrateur."]),
    ("qnap", "QNAP QTS ou QuTS hero", "analysed", "élevée", ["Container Station doit fournir Compose v2. Les dossiers partagés sont sous /share."]),
    ("truenas", "TrueNAS SCALE", "analysed", "élevée", ["Placez NEXUS et ses données dans un jeu de données dédié. Le système lui-même se remet à zéro à chaque mise à jour."]),
    ("unraid", "Unraid", "analysed", "élevée", ["Compose demande l'extension « Compose Manager ». Placez les données dans /mnt/user/appdata."]),
    ("omv", "OpenMediaVault", "analysed", "élevée", ["OpenMediaVault repose sur Debian : NEXUS le voit comme un système Debian."]),
    ("raspberry", "Raspberry Pi OS (ARM64)", "theoretical", "élevée", ["Système 64 bits obligatoire. Les images ARM64 de NEXUS n'ont pas été essayées sur un vrai Raspberry Pi."]),
    ("desktop", "Docker Desktop", "theoretical", "normale", ["Prévu pour un essai, pas pour un serveur : adresses et dossiers du serveur sont ceux d'une machine virtuelle."]),
    ("proxmox", "Proxmox VE", "theoretical", "normale", ["Installez Docker dans une machine virtuelle Debian, pas sur l'hôte Proxmox."]),
    ("other", "Autre système Linux", "theoretical", "normale", ["Système non reconnu : seules les exigences générales ont été contrôlées."]),
]
BY = {p[0]: p for p in PLATFORMS}


def detect(i: dict) -> str:
    os, vendor, model, kernel = (str(i.get(k) or "").lower() for k in ("os", "vendor", "model", "kernel"))
    for pid, ok in (("desktop", "docker desktop" in os), ("ugos", "ugos" in os or "ugreen" in vendor), ("synology", "synology" in vendor + os), ("qnap", "qnap" in vendor + os or re.search(r"\b(qts|quts)\b", os)), ("truenas", "truenas" in os + kernel),
                    ("unraid", "unraid" in os + kernel), ("proxmox", "-pve" in kernel), ("raspberry", "raspb" in os + model or "+rpt" in kernel), ("ubuntu", "ubuntu" in os), ("debian", "debian" in os)):
        if ok:
            return pid
    return "other"


def arch(i: dict) -> str:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(i.get("arch") or "", i.get("arch") or "")


def version(s) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(s or ""))[:3])


def report(i: dict, host: dict | None = None) -> dict:
    """i : relevé de l'agent. Un relevé absent donne « inconnu », jamais « conforme »."""
    p, host, checks = BY[detect(i)], host or {}, []

    def add(k: str, label: str, ok: bool | None, value: str, need: str) -> None:
        checks.append({"id": k, "label": label, "status": "unknown" if ok is None else "ok" if ok else "bad", "value": value or "inconnu", "need": need})
    a, dv, cv = arch(i), version(i.get("docker_version")), version(i.get("compose_version"))
    add("arch", "Processeur", a in ("amd64", "arm64") if a else None, a.upper(), "AMD64 ou ARM64")
    add("docker", "Docker", dv >= (24,) if dv else None, i.get("docker_version") or "", "24 ou plus récent")
    add("compose", "Docker Compose", cv >= (2, 17) if cv else None, i.get("compose_version") or "", "2.17 ou plus récent")
    mem = i.get("memory") or 0
    add("memory", "Mémoire totale", mem >= 1_800_000_000 if mem else None, f"{mem / 2**30:.1f} Gio" if mem else "", "2 Gio au minimum")
    cpus = i.get("cpus") or 0
    add("cpu", "Cœurs du processeur", cpus >= 2 if cpus else None, str(cpus or ""), "2 au minimum")
    free = host.get("disk_free")
    add("disk", "Espace libre", free >= 5 << 30 if free is not None else None, f"{free / 2**30:.0f} Gio" if free is not None else "", "5 Gio au minimum")
    drv = i.get("storage_driver") or ""
    add("storage", "Stockage Docker", drv in ("overlay2", "overlayfs", "btrfs", "zfs", "fuse-overlayfs") if drv else None, drv, "overlay2, btrfs ou zfs")
    cg = str(i.get("cgroup") or "")
    add("cgroup", "Limites de ressources", cg in ("1", "2") if cg else None, f"cgroup v{cg}" if cg else "", "cgroup v1 ou v2")
    notes = list(p[4])
    if i.get("rootless"):
        notes.append("Docker fonctionne sans droits root : les ports inférieurs à 1024 et certaines limites de ressources ne sont pas disponibles.")
    if a == "arm64" and p[0] != "raspberry":
        notes.append("Les images ARM64 de NEXUS n'ont pas été essayées sur un vrai serveur ARM64.")
    level = p[2] if a != "arm64" else "theoretical"
    return {"platform": p[0], "name": p[1], "level": level, "level_label": LEVELS[level], "priority": p[3], "notes": notes, "checks": checks, "ok": not any(c["status"] == "bad" for c in checks), "system": {k: i.get(k) for k in ("os", "vendor", "model", "kernel", "docker_version", "compose_version", "arch", "cpus", "memory", "gpu")},
            "platforms": [{"id": x[0], "name": x[1], "level": x[2], "level_label": LEVELS[x[2]], "priority": x[3]} for x in PLATFORMS if x[0] != "other"]}
