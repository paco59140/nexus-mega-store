"""Inventaire du serveur, schéma réseau et configurations pour les outils voisins. Lecture seule : rien n'est envoyé ni modifié."""
import csv
import io
import json
import time
from html import escape

import yaml

from . import __version__
from .agent import AgentError


def build(s) -> dict:
    """s : Services. Ce qui n'est pas lisible est annoncé, jamais deviné."""
    a, missing = s.agent, []
    cs, nets, vols, imgs = a.get("/v1/containers"), a.get("/v1/networks"), a.get("/v1/volumes"), a.get("/v1/images")
    ports, visible = s.guard.used_ports()
    if not visible:
        missing.append("ports ouverts par le système : non visibles depuis NEXUS")
    try:
        fw = s.guard.firewall()
    except AgentError as e:
        fw = {}
        missing.append(f"gardien du pare-feu : {e}")
    rep = s.db.setting("firewall_report") or {}
    if not rep:
        missing.append("règles du pare-feu et services systemd : importez le résultat de scripts/ugreen-diagnostic.sh")
    elif "services" not in rep:
        missing.append("services systemd : le rapport importé est ancien, relancez scripts/ugreen-diagnostic.sh")
    apps, flows = [], []
    for r in s.db.all("SELECT id,name,status,plan FROM installs WHERE status<>'removed'"):
        p = json.loads(r["plan"])
        net = p.get("net") or {}
        names = {x["service"]: x["name"] for x in p["services"]}
        apps.append({"id": r["id"], "name": r["name"], "status": r["status"], "url": p["url"], "network": (p["network"] or {}).get("name", ""), "subnet": (p["network"] or {}).get("subnet", ""), "depends": {names[k]: [names[d] for d in v if d in names] for k, v in p["depends"].items() if k in names and v},
                     "egress": [{"container": names[e["service"]], "port": e["port"], "protocol": e["protocol"]} for e in net.get("egress", []) if e["service"] in names]})
        flows += [{"app": r["id"], "source": names[f["source"]], "target": names[f["target"]], "port": f["port"], "protocol": f["protocol"], "why": f["why"]} for f in net.get("flows", []) if f["source"] in names and f["target"] in names]
    return {"format": "nexus-inventaire-1", "at": time.time(), "nexus": __version__, "missing": missing, "applications": apps, "flows": flows,
            "containers": [{"name": c["name"], "image": c["image"], "state": c["state"], "origin": c["kind"], "stack": c["stack"], "networks": c["networks"], "ports": list(dict.fromkeys(f"{p['host']}:{p['container']}/{p['protocol']}" for p in c["ports"] if p["host"])), "volumes": [f"{m['source']}:{m['target']}" for m in c["mounts"]]} for c in cs],
            "images": [{"image": ", ".join(i["tags"]) or i["id"][:19], "size": i["size"], "used_by": i["used_by"]} for i in imgs],
            "ports": [{"port": p, "protocol": pr, "used_by": sorted({w["who"] for w in who})} for (p, pr), who in sorted(ports.items())],
            "networks": [{"name": n["name"], "driver": n["driver"], "subnets": n["subnets"], "containers": n["containers"], "managed": n["managed"]} for n in nets],
            "volumes": [{"name": v["name"], "used_by": v["used_by"], "managed": v["managed"]} for v in vols],
            "firewall": {"guard": fw, "forward_policy": rep.get("forward_policy", ""), "ug_forward": rep.get("ug_forward", []), "at": rep.get("at")},
            "systemd": {"services": rep.get("services", []), "timers": rep.get("timers", [])}}


def as_csv(inv: dict) -> str:
    """Un seul tableau : type, nom, détail, relations."""
    f = io.StringIO()
    w = csv.writer(f, delimiter=";", lineterminator="\r\n")

    def row(*v):  # une cellule qui commence par = + - @ serait exécutée par un tableur
        w.writerow(["'" + str(x) if str(x)[:1] in "=+-@\t" else x for x in v])
    row("type", "nom", "détail", "relations", "origine")
    for c in inv["containers"]:
        row("conteneur", c["name"], f"{c['image']} ({c['state']})", " | ".join([*(f"{k} {v}".strip() for k, v in c["networks"].items()), *c["ports"]]), c["origin"])
    for i in inv["images"]:
        row("image", i["image"], f"{i['size'] >> 20} Mio", ", ".join(i["used_by"]), "")
    for p in inv["ports"]:
        row("port", f"{p['port']}/{p['protocol']}", "", ", ".join(p["used_by"]), "")
    for n in inv["networks"]:
        row("réseau", n["name"], f"{n['driver']} {' '.join(n['subnets'])}", ", ".join(n["containers"]), "NEXUS" if n["managed"] else "externe")
    for v in inv["volumes"]:
        row("volume", v["name"], "", ", ".join(v["used_by"]), "NEXUS" if v["managed"] else "externe")
    for x in inv["flows"]:
        row("échange", f"{x['source']} vers {x['target']}", f"{x['port']}/{x['protocol']}", x["why"], x["app"])
    for x in inv["firewall"]["ug_forward"]:
        row("règle de pare-feu", "UG_FORWARD", x, "", "NEXUS" if "NEXUS-MEGA-STORE" in x else "externe")
    for k in ("services", "timers"):
        for x in inv["systemd"][k]:
            row("service systemd" if k == "services" else "minuterie systemd", x, "", "", "")
    return "\ufeff" + f.getvalue()


def svg(inv: dict) -> str:
    """Schéma réseau : un cadre par réseau, un bloc par conteneur, une flèche par échange autorisé."""
    W, CW, NH, PAD = 1180, 570, 46, 16
    by = {c["name"]: c for c in inv["containers"]}
    nets = [n for n in inv["networks"] if n["containers"]]
    nets.sort(key=lambda n: (not n["managed"], n["name"]))
    out, y, col, tall = [], 96, 0, 0

    def text(x, yy, v, cls="", anchor="start", limit=60):
        v = v if len(v) <= limit else v[:limit - 1] + "…"
        return f'<text x="{x}" y="{yy}" class="{cls}" text-anchor="{anchor}">{escape(v)}</text>'
    for n in nets:
        names = sorted(n["containers"])
        fl = [f for f in inv["flows"] if f["source"] in names and f["target"] in names]
        targets = [x for x in names if any(f["target"] == x for f in fl) and not any(f["source"] == x for f in fl)]
        left, right = [x for x in names if x not in targets], targets
        rows = max(len(left), len(right), 1)
        h = 58 + rows * (NH + 14) + 6
        x0 = 15 + col * (CW + 10)
        g = [f'<rect x="{x0}" y="{y}" width="{CW}" height="{h}" rx="10" class="{"net" if n["managed"] else "net ext"}"/>', text(x0 + PAD, y + 24, n["name"], "h", limit=44), text(x0 + PAD, y + 42, f"{' '.join(n['subnets']) or n['driver']} · {'NEXUS' if n['managed'] else 'externe'}", "s")]
        pos = {}
        for k, (lst, bx) in enumerate(((left, x0 + PAD), (right, x0 + CW - PAD - 220))):
            for i, name in enumerate(lst):
                by_ = y + 54 + i * (NH + 14)
                pos[name] = (bx, by_)
                c = by.get(name, {})
                g += [f'<rect x="{bx}" y="{by_}" width="220" height="{NH}" rx="7" class="{"on" if c.get("state") == "running" else "off"}"/>', text(bx + 10, by_ + 19, name, "n", limit=31), text(bx + 10, by_ + 36, " ".join([(c.get("networks") or {}).get(n["name"], ""), *[p.split("/")[0] for p in c.get("ports", [])[:2]]]).strip(), "s", limit=38)]
        for f in fl:
            (ax, ay), (bx, by_) = pos[f["source"]], pos[f["target"]]
            if ax == bx:  # même colonne : la flèche contourne les blocs
                g.append(f'<path d="M{ax + 220} {ay + 30} h16 V{by_ + 16} h-10" class="f" marker-end="url(#a)"/>' + text(ax + 242, (ay + by_) / 2 + 26, str(f["port"]), "p"))
            else:
                g.append(f'<path d="M{ax + 220} {ay + NH / 2} L{bx - 4} {by_ + NH / 2}" class="f" marker-end="url(#a)"/>' + text((ax + 220 + bx) / 2, (ay + by_) / 2 + NH / 2 - 6, str(f["port"]), "p", "middle"))
        out += g
        tall = max(tall, h)
        col += 1
        if col == 2:
            y, col, tall = y + tall + 14, 0, 0
    H = int(y + (tall if col else 0) + 30)
    day = time.strftime("%d/%m/%Y %H:%M", time.localtime(inv["at"]))
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="Schéma réseau">
<style>text{{font:13px "Segoe UI",system-ui,sans-serif;fill:#131a24}}.h{{font-weight:600;font-size:15px}}.t{{font-weight:600;font-size:22px}}.s{{font-size:12px;fill:#4c586a}}.n{{font-weight:600}}.p{{font-size:12px;fill:#12509f;font-weight:600}}.net{{fill:#fff;stroke:#1257c4}}.ext{{stroke:#9aa6b6;stroke-dasharray:5 4}}.on{{fill:#e2f4ec;stroke:#0b6b4a}}.off{{fill:#eef1f5;stroke:#9aa6b6}}.f{{fill:none;stroke:#12509f;stroke-width:1.6}}</style>
<defs><marker id="a" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 8 4 0 8z" fill="#12509f"/></marker></defs>
<rect width="{W}" height="{H}" fill="#f3f5f8"/>
{text(15, 36, "Réseaux Docker du serveur", "t")}
{text(15, 58, f"Relevé du {day}. Vert : conteneur en marche. Flèche : échange autorisé, avec son port. Cadre pointillé : réseau externe à NEXUS.", "s", limit=200)}
{text(15, 76, "Dans un bloc : adresse interne, puis ports publiés sur le serveur.", "s", limit=200)}
{"".join(out)}
</svg>'''


HTTP_OK = ["200-299", "300-399", "401"]


def integration(s, kind: str) -> dict | None:
    """Configuration à relire et à copier soi-même. Aucun secret n'y figure."""
    ins = [i for i in s.installer.list() if i["url"] and i["status"] != "removed"]
    host = s.cfg.host_ip or "ADRESSE_DU_SERVEUR"
    nexus = f"http://{host}:{s.cfg.public_port}"
    manual = "Rien n'a été envoyé à ce service. Relisez, puis copiez vous-même ce qui vous convient."
    if kind == "homepage":
        body = [{"NEXUS": [{"NEXUS MEGA STORE": {"href": nexus, "description": "Magasin d'applications"}}, *[{i["name"]: {"href": i["url"], "description": f"Installé par NEXUS ({i['id']})", "siteMonitor": i["url"]}} for i in ins]]}]
        return {"file": "services.yaml", "note": manual, "content": yaml.safe_dump(body, allow_unicode=True, sort_keys=False)}
    if kind == "uptime-kuma":
        mon = [{"type": "http", "name": i["name"], "url": i["url"], "interval": 60, "retryInterval": 60, "maxretries": 2, "accepted_statuscodes": HTTP_OK} for i in ins]
        return {"file": "uptime-kuma-nexus.json", "note": manual + " Les versions 2 d'Uptime Kuma n'ont plus d'import JSON complet : ces valeurs servent alors de modèle pour créer chaque sonde.", "content": json.dumps({"monitors": mon}, ensure_ascii=False, indent=2)}
    if kind == "beszel":
        return {"file": "beszel.txt", "note": manual, "content": "Beszel surveille les conteneurs par son propre agent : aucune configuration par application n'est nécessaire.\nConteneurs à retrouver dans Beszel :\n" + "\n".join(f"- {c['name']}" for i in s.installer.list() for c in i["containers"])}
    if kind == "portainer":
        return {"file": "portainer.txt", "note": manual, "content": "Portainer voit les conteneurs de NEXUS, mais ne doit pas les recréer : NEXUS perdrait leur suivi.\nPour les repérer, filtrez sur l'étiquette com.nexus.managed=true.\nStacks de NEXUS :\n" + "\n".join(f"- {i['id']} : {i['name']}" for i in s.installer.list()) + "\n\nPour créer une copie indépendante dans Portainer, exportez le fichier Compose depuis la fiche de l'application, puis utilisez Stacks > Add stack > Web editor."}
    if kind == "tailscale":
        lines = [f"# Accès privé depuis vos appareils Tailscale, sans ouverture sur Internet. N'utilisez pas « tailscale funnel », qui publie sur Internet.\ntailscale serve --bg --https={s.cfg.public_port} http://127.0.0.1:{s.cfg.public_port}"]
        for i in ins:
            port = i["url"].rsplit(":", 1)[-1].split("/")[0]
            if port.isdigit():
                lines.append(f"tailscale serve --bg --https={port} http://127.0.0.1:{port}   # {i['name']}")
        return {"file": "tailscale-serve.sh", "note": manual + " À lancer sur le serveur, si Tailscale y est installé et si HTTPS est activé dans votre réseau Tailscale. Tailscale n'accepte comme cible que 127.0.0.1 : les ports doivent donc être publiés sur toutes les adresses du serveur. Annulation d'une ligne : la même commande suivie de « off ».", "content": "\n".join(lines) + "\n\n# Ajoutez ensuite le nom Tailscale du serveur à NEXUS_ALLOWED_HOSTS dans le fichier .env.\n"}
    if kind == "n8n":
        nodes = [{"parameters": {"rule": {"interval": [{"field": "minutes", "minutesInterval": 15}]}}, "name": "Toutes les 15 minutes", "type": "n8n-nodes-base.scheduleTrigger", "typeVersion": 1.2, "position": [0, 0], "id": "nexus-0"}]
        link = {"Toutes les 15 minutes": {"main": [[]]}}
        for k, i in enumerate(ins):
            nm = f"Tester {i['name']} ({i['id']})"
            nodes.append({"parameters": {"url": i["url"], "options": {"timeout": 10000}}, "name": nm, "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [260, k * 160], "id": f"nexus-{k + 1}", "onError": "continueErrorOutput"})
            link["Toutes les 15 minutes"]["main"][0].append({"node": nm, "type": "main", "index": 0})
        return {"file": "n8n-nexus.json", "note": manual + " Dans n8n : Workflows > Import from file. Le flux est importé inactif ; ajoutez votre notification sur la sortie d'erreur.", "content": json.dumps({"name": "NEXUS : disponibilité des applications", "nodes": nodes, "connections": link, "active": False, "settings": {}}, ensure_ascii=False, indent=2)}
    if kind in ("ollama", "libre-webui"):
        found = s.ai.brain.ollama()
        url = found[0]["url"] if found else f"http://{host}:11434"
        origin = f"Adresse trouvée : {found[0]['why']}." if found else "Aucun Ollama trouvé : adresse à corriger."
        if kind == "ollama":
            return {"file": "ollama.txt", "note": manual, "content": f"{origin}\nAdresse à saisir dans les Paramètres de NEXUS : {url}\nOllama doit écouter sur le réseau local : OLLAMA_HOST=0.0.0.0:11434\nOllama n'a pas de mot de passe : ne publiez jamais ce port sur Internet.\nContrôle : curl {url}/api/tags\n"}
        return {"file": "libre-webui.env", "note": manual + " Le pare-feu doit laisser ce conteneur joindre le port d'Ollama.", "content": f"# {origin}\nOLLAMA_BASE_URL={url}\n"}
    return None


INTEGRATIONS = [("homepage", "Homepage"), ("uptime-kuma", "Uptime Kuma"), ("beszel", "Beszel"), ("ollama", "Ollama"), ("portainer", "Portainer"), ("tailscale", "Tailscale"), ("n8n", "n8n"), ("libre-webui", "Libre WebUI")]
