"""Fabrique les entrées de magasin à partir de docker-compose.yml : un seul fichier fait foi.   python deployment/magasins/gen.py"""
import copy
import json
import re
from pathlib import Path
from xml.etree import ElementTree as X

import yaml

ICI = Path(__file__).resolve().parent
V, IMG, DEPOT = "1.2.0", "docker.io/pecque/nexus-mega-store-", "https://github.com/paco59140/nexus-mega-store"
FR = "Magasin d'applications Docker : catalogues publics réunis, installations guidées, sauvegardes chiffrées, mises à jour avec retour arrière."
EN = "Docker app store: public catalogues merged, guided installs, encrypted backups, updates with rollback."
ATTENTION = "L'agent de NEXUS utilise le socket Docker, ce qui équivaut à un accès administrateur du serveur."


def base(data: str, env: dict[str, str]) -> dict:
    c = yaml.safe_load((ICI.parent.parent / "docker-compose.yml").read_text(encoding="utf-8"))
    c.pop("x-common")
    for n, s in c["services"].items():
        s.pop("build", None)
        s["image"] = f"{IMG}{n}:{V}"
        s["volumes"] = [v.replace("./data", data + "/data") for v in s.get("volumes", [])]
        if not s["volumes"]:
            del s["volumes"]
    t = yaml.safe_dump(c, allow_unicode=True, sort_keys=False, width=200)

    for k, v in env.items():
        t = re.sub(r"\$\{" + k + r"(:[-?][^}]*)?\}", lambda _, v=v: v, t)
    return yaml.safe_load(re.sub(r"\$\{NEXUS_COPIES_DIR:-[^}]*\}", data + "/data/copies", t))


def ecrire(chemin: str, texte: str) -> None:
    f = ICI / chemin
    f.parent.mkdir(exist_ok=True)
    f.write_text(texte, encoding="utf-8", newline="\n")


def dump(x: dict) -> str:
    return yaml.safe_dump(x, allow_unicode=True, sort_keys=False, width=200)


def main() -> None:
    jeton = {"NEXUS_AGENT_TOKEN": "REMPLACER-PAR-64-CARACTERES-AU-HASARD"}
    casa = base("/DATA/AppData/$AppID", {**jeton, "NEXUS_BIND_IP": "0.0.0.0", "NEXUS_APPS_ROOT": "/DATA/AppData/nexus-apps", "NEXUS_UID": "1000", "NEXUS_GID": "1000", "NEXUS_HOST_IP": "ADRESSE-DU-SERVEUR"})
    casa["x-casaos"] = {"architectures": ["amd64", "arm64"], "main": "frontend", "port_map": "13400", "scheme": "http", "index": "/", "category": "Utilities", "author": "paco59140", "developer": "paco59140", "icon": f"{DEPOT}/raw/main/frontend/public/icon.svg",
                        "title": {"en_us": "NEXUS MEGA STORE"}, "tagline": {"en_us": "Docker app store", "fr_fr": "Magasin d'applications Docker"}, "description": {"en_us": EN, "fr_fr": FR}, "tips": {"before_install": {"en_us": "The agent uses the Docker socket: root-equivalent access. Replace the token and the server address first.", "fr_fr": ATTENTION + " Remplacez d'abord le jeton et l'adresse du serveur."}}}
    ecrire("casaos/docker-compose.yml", dump(casa))
    cosmos = base("/nexus-mega-store", {**jeton, "NEXUS_BIND_IP": "0.0.0.0", "NEXUS_APPS_ROOT": "/nexus-mega-store/apps", "NEXUS_UID": "1000", "NEXUS_GID": "1000", "NEXUS_HOST_IP": "ADRESSE-DU-SERVEUR"})
    ecrire("cosmos/docker-compose.yml", dump(cosmos))
    ecrire("cosmos/description.json", json.dumps({"name": "NEXUS MEGA STORE", "description": EN, "url": DEPOT, "longDescription": f"<p>{EN}</p><p>The agent uses the Docker socket, equivalent to root access.</p>", "tags": ["docker", "app-store", "backup"], "repository": DEPOT, "image": f"{IMG}frontend", "supported_architectures": ["amd64", "arm64"]}, ensure_ascii=False, indent=2) + "\n")
    tipi = base("${APP_DATA_DIR}", {"NEXUS_AGENT_TOKEN": "${NEXUS_AGENT_TOKEN}", "NEXUS_APPS_ROOT": "${APP_DATA_DIR}/data/apps", "NEXUS_UID": "1000", "NEXUS_GID": "1000", "NEXUS_HOST_IP": "${INTERNAL_IP}"})
    tipi.pop("name")
    f = tipi["services"].pop("frontend")
    f.pop("ports")
    tipi["services"] = {"nexus-mega-store": {**f, "x-runtipi": {"is_main": True, "internal_port": 8080}}, **tipi["services"]}
    ecrire("runtipi/docker-compose.yml", dump(tipi))
    ecrire("runtipi/config.json", json.dumps({"$schema": "https://schemas.runtipi.io/v2/app-info.json", "id": "nexus-mega-store", "name": "NEXUS MEGA STORE", "available": True, "exposable": True, "port": 13400, "tipi_version": 1, "version": V, "categories": ["utilities"], "description": EN, "short_desc": "Docker app store", "author": "paco59140", "source": DEPOT, "supported_architectures": ["amd64", "arm64"],
                   "form_fields": [{"type": "random", "label": "Agent token", "min": 64, "encoding": "hex", "env_variable": "NEXUS_AGENT_TOKEN"}]}, ensure_ascii=False, indent=2) + "\n")
    # Unraid décrit un conteneur par modèle ; les trois partagent deux réseaux à créer une fois.
    for n, s in copy.deepcopy(base("/mnt/user/appdata/nexus-mega-store", {**jeton, "NEXUS_BIND_IP": "0.0.0.0", "NEXUS_APPS_ROOT": "/mnt/user/appdata/nexus-apps", "NEXUS_UID": "99", "NEXUS_GID": "100", "NEXUS_HOST_IP": "ADRESSE-DU-SERVEUR"}))["services"].items():
        c = X.Element("Container", version="2")
        extra = f"--restart unless-stopped --read-only --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /tmp:size=64m,mode=1777 --label com.nexus.core=true --network-alias {n} --memory {s['mem_limit']}"
        extra += "".join(f" --cap-add {x}" for x in s.get("cap_add", [])) + (f" --user {s['user']}" if "user" in s else "")
        for k, v in {"Name": s["container_name"], "Repository": s["image"], "Registry": DEPOT, "Network": "nexus-core-" + s["networks"][0], "Privileged": "false", "Support": DEPOT + "/issues", "Project": DEPOT, "Overview": EN + " Installer d'abord nexus-docker-agent, puis nexus-backend, puis nexus-frontend. " + ATTENTION, "Category": "Tools:Utilities", "Icon": DEPOT + "/raw/main/frontend/public/icon.svg", "ExtraParams": extra, **({"WebUI": "http://[IP]:[PORT:8080]/"} if n == "frontend" else {})}.items():
            X.SubElement(c, k).text = v
        for k, v in (s.get("environment") or {}).items():
            X.SubElement(c, "Config", Name=k, Target=k, Default=str(v), Type="Variable", Display="always" if k in ("NEXUS_AGENT_TOKEN", "NEXUS_HOST_IP") else "advanced", Required="false", Mask=str(k == "NEXUS_AGENT_TOKEN").lower()).text = str(v)
        for v in s.get("volumes", []):
            a, b, *m = v.split(":")
            X.SubElement(c, "Config", Name=b, Target=b, Default=a, Mode=m[0] if m else "rw", Type="Path", Display="advanced", Required="true", Mask="false").text = a
        if n == "frontend":
            X.SubElement(c, "Config", Name="WebUI", Target="8080", Default="13400", Mode="tcp", Type="Port", Display="always", Required="true", Mask="false").text = "13400"
        X.indent(c)
        ecrire(f"unraid/{s['container_name']}.xml", '<?xml version="1.0"?>\n' + X.tostring(c, encoding="unicode") + "\n")
    ecrire("unraid/ca_profile.xml", '<?xml version="1.0"?>\n<CommunityApplications>\n  <Profile>NEXUS MEGA STORE, magasin d\'applications Docker.</Profile>\n  <WebPage>' + DEPOT + "</WebPage>\n</CommunityApplications>\n")


if __name__ == "__main__":
    main()
