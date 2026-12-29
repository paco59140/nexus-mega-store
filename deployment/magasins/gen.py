"""Fabrique les entrées de magasin à partir de docker-compose.yml : un seul fichier fait foi.   python deployment/magasins/gen.py

Aucune valeur à remplir : l'agent crée la clé, rend les dossiers au backend et donne l'adresse du serveur.
"""
import json
import re
from pathlib import Path

import yaml

ICI = Path(__file__).resolve().parent
RACINE = ICI.parent.parent
V = re.search(r'__version__ = "(.+)"', (RACINE / "backend/nexus/__init__.py").read_text(encoding="utf-8"))[1]
IMG, DEPOT, AUTEUR = "docker.io/pecque/nexus-mega-store-", "https://github.com/paco59140/nexus-mega-store", "paco59140"
BRUT = "https://raw.githubusercontent.com/paco59140/nexus-mega-store/main"
FR = "Magasin d'applications Docker : catalogues publics réunis, installations guidées, sauvegardes chiffrées, mises à jour avec retour arrière."
EN = "Docker app store: public catalogues merged, guided installs, encrypted backups, updates with rollback."
CODE_FR = "Premier démarrage : le code d'installation est dans le journal du conteneur nexus-backend."
CODE_EN = "First start: the setup code is in the log of the nexus-backend container."
SOCKET_FR = "NEXUS utilise le socket Docker, ce qui équivaut à un accès administrateur du serveur. Gardez-le sur un réseau privé."
SOCKET_EN = "NEXUS uses the Docker socket, which is equivalent to root access on the server. Keep it on a private network."


def base(data: str, apps: str, hotes: str = "*.local") -> dict:
    c = yaml.safe_load((RACINE / "docker-compose.yml").read_text(encoding="utf-8"))
    c.pop("x-common")
    for n, s in c["services"].items():
        s.pop("build", None)
        s["image"] = f"{IMG}{n}:{V}"
        s["volumes"] = [v.replace("./data", data) for v in s.get("volumes", [])]
        if not s["volumes"]:
            del s["volumes"]
    b, a = c["services"]["backend"], c["services"]["docker-agent"]
    for s in (b, a):
        del s["environment"]["NEXUS_AGENT_TOKEN"]
        s["environment"]["NEXUS_TOKEN_FILE"] = "/jeton/agent"
    del b["environment"]["NEXUS_HOST_IP"]
    b["environment"] |= {"NEXUS_SETUP_LOG": "true", "NEXUS_ALLOWED_HOSTS": hotes}
    a["environment"] |= {"NEXUS_APP_UID": "1000", "NEXUS_APP_GID": "1000", "NEXUS_PREPARE": "/prepare/nexus,/prepare/copies"}
    b["volumes"].append(f"{data}/jeton:/jeton:ro")
    a["volumes"] += [f"{data}/jeton:/jeton", f"{data}/nexus:/prepare/nexus", f"{data}/copies:/prepare/copies"]
    t = yaml.safe_dump(c, allow_unicode=True, sort_keys=False, width=1000).replace("${NEXUS_COPIES_DIR:-" + data + "/copies}", data + "/copies")
    for k, v in {"NEXUS_BIND_IP": "0.0.0.0", "NEXUS_APPS_ROOT": apps, "NEXUS_UID": "1000", "NEXUS_GID": "1000"}.items():
        t = re.sub(r"\$\{" + k + r"(:[-?][^}]*)?\}", lambda _, v=v: v, t)
    t = re.sub(r"\$\{NEXUS_[A-Z_]+:-([^}]*)\}", r"\1", t).replace("${TZ:-Europe/Paris}", "Europe/Paris")
    c = yaml.safe_load(t)
    for s in c["services"].values():  # une valeur vide n'apprend rien à l'utilisateur
        if "environment" in s:
            s["environment"] = {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in s["environment"].items() if v not in ("", None)}
    return c


def ecrire(chemin: str, texte: str) -> None:
    f = ICI / chemin
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(texte, encoding="utf-8", newline="\n")


class Clair(yaml.SafeDumper):
    """Sans renvois « &id » : chaque service se lit seul."""
    def ignore_aliases(self, data):
        return True


def dump(x: dict) -> str:
    return yaml.dump(x, Dumper=Clair, allow_unicode=True, sort_keys=False, width=1000)


def casaos() -> None:
    c = base("/DATA/AppData/$AppID", "/DATA/AppData/nexus-apps", "*.local")
    c["services"]["frontend"]["ports"] = [{"target": 8080, "published": "13400", "protocol": "tcp"}]
    c["services"]["backend"]["environment"]["TZ"] = c["services"]["docker-agent"]["environment"]["TZ"] = "$TZ"
    c["x-casaos"] = {
        "id": "io.github.paco59140.nexus-mega-store", "main": "frontend", "index": "/", "port_map": "13400", "scheme": "http", "category": "Developer",
        "architectures": ["amd64", "arm64"], "version": V, "author": AUTEUR, "developer": AUTEUR, "icon": f"{BRUT}/frontend/public/icon.svg",
        "title": {"en_US": "NEXUS MEGA STORE", "fr_FR": "NEXUS MEGA STORE"}, "tagline": {"en_US": "Docker app store", "fr_FR": "Magasin d'applications Docker"},
        "description": {"en_US": f"{EN}\n\n{SOCKET_EN}", "fr_FR": f"{FR}\n\n{SOCKET_FR}"},
        "tips": {"before_install": {"en_US": f"{SOCKET_EN}\n\n{CODE_EN}", "fr_FR": f"{SOCKET_FR}\n\n{CODE_FR}"}},
        "screenshot_link": ["screenshot-1.png", "screenshot-2.png"], "thumbnail": "thumbnail.png", "website": DEPOT, "repo": DEPOT, "support": DEPOT + "/issues"}
    ecrire("casaos/docker-compose.yml", dump(c))


def cosmos() -> None:
    """Cosmos ne connaît ni read_only ni tmpfs. Le nom du site choisi à l'installation est le seul admis en plus d'une adresse IP."""
    c = base("/RACINE/nexus-mega-store", "/RACINE/nexus-apps", "NOM-DU-SITE")
    noms = {n: s["container_name"] for n, s in c["services"].items()}  # NEXUS reconnaît ses propres conteneurs à ces noms
    out = {}
    for n, s in c["services"].items():
        for k in ("read_only", "tmpfs", "logging", "ports"):
            s.pop(k, None)
        s["labels"] = {"com.nexus.core": "true", "cosmos-force-network-secured": "false", "cosmos-auto-update": "false", "cosmos-stack": "{ServiceName}", "cosmos-stack-main": "nexus-frontend",
                       "cosmos-icon": "https://azukaar.github.io/cosmos-servapps-official/servapps/NEXUS-Mega-Store/icon.png"}
        if "environment" in s:
            s["environment"] = [f"{k}={v}" for k, v in s["environment"].items()]
        if "volumes" in s:
            s["volumes"] = [{"source": v.split(":")[0], "target": v.split(":")[1], "type": "bind", **({"read_only": True} if v.endswith(":ro") else {})} for v in s["volumes"]]
        s["networks"] = {"nexus-core-" + r: {"aliases": [n]} for r in s["networks"]}
        s["depends_on"] = {noms[d]: x for d, x in s.get("depends_on", {}).items()}
        if not s["depends_on"]:
            del s["depends_on"]
        if "stop_grace_period" in s:
            s["stop_grace_period"] = 20
        out[noms[n]] = s
    out["nexus-frontend"]["routes"] = [{"name": "{ServiceName}", "description": "NEXUS MEGA STORE", "useHost": True, "target": "http://nexus-frontend:8080", "mode": "SERVAPP", "AuthEnabled": True, "AdminOnly": True}]
    reseaux = {r["name"]: {"name": r["name"], "internal": bool(r.get("internal")), "labels": r["labels"], "ipam": {"driver": "default", "config": r["ipam"]["config"]}} for n, r in c["networks"].items()}
    texte = json.dumps({
        "cosmos-installer": {"form": [{"name": "socket", "label": SOCKET_EN, "type": "warning"}], "skip-default-network": True,
                             "post-install": [{"type": "info", "name": "code", "label": CODE_EN}],
                             "translation": {"fr": {"form.socket.label": SOCKET_FR, "post-install.code.label": CODE_FR}}},
        "minVersion": "0.20.0", "services": out, "networks": reseaux}, ensure_ascii=False, indent=2) + "\n"
    ecrire("cosmos/cosmos-compose.json", texte.replace("/RACINE", "{DefaultDataPath}").replace("NOM-DU-SITE", "{Hostnames.{ServiceName}.{ServiceName}.host}"))
    ecrire("cosmos/description.json", json.dumps({
        "name": "NEXUS MEGA STORE", "description": EN, "longDescription": f"<p>{EN}</p><p>{SOCKET_EN}</p>", "tags": ["docker", "app-store", "backup"], "repository": DEPOT,
        "image": f"{IMG}frontend:{V}", "supported_architectures": ["amd64", "arm64"],
        "translation": {"fr": {"description": FR, "longDescription": f"<p>{FR}</p><p>{SOCKET_FR}</p>"}}}, ensure_ascii=False, indent=2) + "\n")


def runtipi() -> None:
    c = base("${APP_DATA_DIR}/data", "${APP_DATA_DIR}/data/apps")
    c.pop("name")
    f = c["services"].pop("frontend")
    f.pop("ports")
    c["services"] = {"nexus-mega-store": {**f, "x-runtipi": {"is_main": True, "internal_port": 8080}}, **c["services"]}
    ecrire("runtipi/docker-compose.yml", dump(c))
    ecrire("runtipi/config.json", json.dumps({
        "$schema": "https://schemas.runtipi.io/v2/app-info.json", "id": "nexus-mega-store", "name": "NEXUS MEGA STORE", "available": True, "exposable": True, "port": 13400, "tipi_version": 2, "version": V,
        "categories": ["utilities"], "description": EN, "short_desc": "Docker app store", "author": AUTEUR, "source": DEPOT, "supported_architectures": ["amd64", "arm64"], "form_fields": []}, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    casaos()
    cosmos()
    runtipi()
