"""NEXUS AI BRAIN, partie sûre : réponses calculées à partir du catalogue et du serveur, sans modèle de langage.
L'IA, quand elle est disponible, reformule et complète ces faits ; elle ne les remplace pas. Rien ici ne modifie quoi que ce soit."""
import json
import re
import time

from .agent import AgentError
from .catalog import dedupe
from .explain import container as diagnose

OK = ["verified", "tested", "compatible", "valid"]
STATE = {"verified": "vérifiée par une installation réelle", "tested": "installation testée", "compatible": "compatible en théorie", "valid": "modèle valide, pas encore testé", "incomplete": "modèle incomplet", "metadata": "fiche seule", "incompatible": "incompatible", "deprecated": "dépréciée", "blocked": "bloquée pour raison de sécurité"}
RISK = {"low": "faible", "moderate": "modéré", "high": "élevé", "critical": "critique"}
GENERIC = {"serveur", "server", "docker", "photo", "photos", "image", "images", "cloud", "backup", "base", "code", "video", "music", "chat", "web", "app", "apps", "local", "note", "notes", "wiki", "mail", "test", "for", "the", "une", "sur", "mon", "nas", "gpu", "ram", "source", "open", "search", "news", "portal", "mode", "simple", "home", "data", "go", "pas", "plus", "explorer"}


def mio(n) -> str:
    return "non mesurée" if not n else f"{n / (1 << 30):.1f} Gio" if n >= 1 << 30 else f"{n >> 20} Mio"


class Brain:
    def __init__(self, cfg, db, catalog, agent, find):
        self.cfg, self.db, self.catalog, self.agent, self.find = cfg, db, catalog, agent, find

    # --- outils ------------------------------------------------------------
    def named(self, text: str) -> list[dict]:
        """Applications citées par leur nom, dans l'ordre de la phrase."""
        w = re.findall(r"[\w.+-]+", text.lower())
        w = [x.strip(".-") for x in w]
        out, i = [], 0
        while i < len(w):
            for n in (3, 2, 1):
                name = " ".join(w[i:i + n])
                if len(name) < 3 or (n == 1 and name in GENERIC) or i + n > len(w):
                    continue
                r = self.db.one("SELECT id,name FROM apps WHERE id=? OR sort=? ORDER BY sources DESC,length(id) LIMIT 1", (name.replace(" ", "-"), dedupe.slug(name)))
                if r:
                    out.append(r)
                    i += n - 1
                    break
            i += 1
        return list({x["id"]: x for x in out}.values())

    def facts(self, app_id: str) -> dict:
        a = self.db.one("SELECT id,name,category,state,risk,sources,services,license,min_memory,gpu,maintenance,released,documentation,website,repository,architectures,summary_fr FROM (SELECT *,substr(CASE WHEN description_fr<>'' THEN description_fr ELSE description END,1,160) summary_fr FROM apps) WHERE id=?", (app_id,))
        a["measured"] = self.db.val("SELECT MAX(memory) FROM tests WHERE app_id=?", (app_id,)) or 0
        return a

    def line(self, a: dict, why: str = "") -> str:
        f = self.facts(a["id"])
        mem = f"{mio(f['measured'])} mesurés au repos" if f["measured"] else f"{mio(f['min_memory'])} demandés par le modèle" if f["min_memory"] else "mémoire non connue"
        return f"- [{f['id']}] {f['name']} : {STATE[f['state']]}, {f['services']} conteneur(s), {mem}, risque {RISK[f['risk']]}{', ' + why if why else ''}."

    def installed(self) -> list[dict]:
        return self.db.all("SELECT i.id,i.app_id,i.name,i.status,i.updated,a.category,a.maintenance,a.released FROM installs i LEFT JOIN apps a ON a.id=i.app_id WHERE i.status<>'removed' ORDER BY i.name")

    def server(self) -> dict:
        try:
            return self.agent.get("/v1/info")
        except AgentError:
            return {}

    # --- intentions, de la plus précise à la plus générale ------------------
    def answer(self, q: str, box: str = "", logs_allowed: bool = True) -> dict | None:
        t = q.lower()
        named = self.named(q)
        rules = [
            (r"pourquoi .*(d[ée]marr|marche|fonctionne|plante|red[ée]marr|arr[êe]t)|ne (d[ée]marre|marche|fonctionne|r[ée]pond) (pas|plus)|analyse .*(erreur|journa|log)|why .*(start|work|crash)", lambda: self.why(named, box, logs_allowed)),
            (r"(pr[ée]pare|configure|installe|connecte|relie).*", lambda: self.prepare(named, t) if named and "compose" not in t else None),
            (r"compar|diff[ée]rence entre|\bvs\b|versus|plut[ôo]t que", lambda: self.compare(named) if len(named) > 1 else None),
            (r"alternative|remplacer|remplacement|[ée]quivalent|plus l[ée]g(er|ère)|lighter", lambda: self.alternatives(named, "lég" in t or "leg" in t or "light" in t) if named else None),
            (r"redondan|doublon|m[êe]me (usage|r[ôo]le)|en double", self.redundant),
            (r"abandonn|plus maintenu|non maintenu|obsol[èe]te|archiv[ée]", self.abandoned),
            (r"entretien|maintenance|que dois-je faire|[àa] faire|bilan|[ée]tat (g[ée]n[ée]ral|du serveur|de sant[ée])", self.maintenance),
            (r"pare-?feu|firewall|ug_forward|(explique|comment|pourquoi).*(r[ée]seau|network|communi)", lambda: self.network(named)),
            (r"documentation|\bdocs?\b|manuel|mode d'emploi", lambda: self.docs(named) if named else None),
            (r"\d+\s*(go|gio|gb|mo|mio|mb)\b|sans (carte |gpu|nvidia)|(gpu|nvidia|carte graphique|mat[ée]riel|ressource|m[ée]moire)|libres?\b|open.?source|gratuit", lambda: self.hardware(q, t)),
        ]
        for rx, f in rules:
            if re.search(rx, t):
                r = f()
                if r:
                    return r
        return None

    def why(self, named: list, box: str, logs_allowed: bool) -> dict:
        try:
            cs = self.agent.get("/v1/containers")
        except AgentError as e:
            return {"intent": "diagnostic", "text": f"Docker n'est pas joignable : {e}. Aucun conteneur ne peut être examiné.", "apps": []}
        ids = {i["id"] for i in self.installed() if any(n["id"] == i["app_id"] for n in named)}
        todo = [c for c in cs if c["name"] == box] or [c for c in cs if c["instance"] in ids or any(n["id"] in c["name"].lower() for n in named)]
        if not todo:
            todo = [c for c in cs if c["state"] in ("restarting", "dead") or (c["state"] == "exited" and c["kind"] == "managed")][:5]
            if not todo:
                failed = self.db.one("SELECT id,title,error FROM tasks WHERE status='failed' ORDER BY created DESC LIMIT 1")
                if failed:
                    from .explain import explain
                    x = explain(failed["error"])
                    return {"intent": "diagnostic", "text": f"Aucun conteneur n'est en panne en ce moment. La dernière opération en échec est « {failed['title']} ».\nCause probable : {x['title']}. {x['why']}\n" + "\n".join(f"- {f}" for f in x["fixes"]), "apps": [], "actions": [{"label": "Voir l'opération", "to": f"/tasks/{failed['id']}"}]}
                return {"intent": "diagnostic", "text": "Aucun conteneur n'est arrêté sur une erreur ou en redémarrage. Choisissez un conteneur sous la question pour que ses journaux soient examinés.", "apps": []}
        out = []
        for c in todo[:4]:
            d = self.agent.get(f"/v1/containers/{c['id']}")
            logs = self.agent.get(f"/v1/containers/{c['id']}/logs", tail=80)["logs"] if logs_allowed else ""
            x = diagnose(d, logs)
            if not x:
                out.append(f"{c['name']} fonctionne : état {d['state']}, {d['restart_count']} redémarrage(s), santé {d['health'] or 'sans contrôle prévu'}.")
                continue
            out.append(f"{c['name']} : {x['title']}. {x['why']}\n" + (f"Indice relevé : « {x['proof'][:200]} »\n" if logs_allowed and x["proof"] else "") + "À faire :\n" + "\n".join(f"- {f}" for f in x["fixes"]))
        return {"intent": "diagnostic", "text": "\n\n".join(out), "apps": [], "actions": [{"label": "Ouvrir la fiche", "to": f"/apps/{c['instance']}"} for c in todo[:1] if c["instance"]]}

    def prepare(self, named: list, t: str) -> dict | None:
        tool = {"ollama"} if len(named) > 1 and any(n["id"] == "ollama" for n in named) else set()
        app = next((n for n in named if n["id"] not in tool), None)
        a = app and self.catalog.app(app["id"])
        if not a or not a["templates"]:
            return None
        tp = a["templates"][0]
        text = [f"[{a['id']}] {a['name']} : {STATE[a['state']]}. Voici ce que NEXUS prépare, sans rien installer."]
        m = tp["manifest"]
        ask = [v["label"] or v["name"] for v in m["variables"] if v["required"] and v["type"] != "secret" and not v["default"]]
        text.append(f"- Conteneurs : {', '.join(s['image'] for s in m['services'])}.")
        text.append("- À remplir : " + (", ".join(ask) if ask else "rien d'obligatoire, les mots de passe sont générés") + ".")
        preset: dict = {"values": {}}
        if "ollama" in t:
            urls = self.ollama()
            keys = [v["name"] for v in m["variables"] if re.search(r"OLLAMA.*(URL|HOST|BASE)|(URL|HOST|BASE).*OLLAMA", v["name"], re.I)]
            if urls:
                text.append(f"- Ollama trouvé : {urls[0]['url']} ({urls[0]['why']}).")
                if keys:
                    preset["values"] = {k: urls[0]["url"] for k in keys}
                    text.append(f"- Réglage proposé : {', '.join(keys)} = {urls[0]['url']}.")
                else:
                    text.append(f"- Ce modèle n'a pas de réglage pour Ollama. Une fois {a['name']} ouvert, indiquez {urls[0]['url']} comme adresse de base d'Ollama.")
                port = int(urls[0]["url"].rsplit(":", 1)[1])
                preset["internet_ports"] = [port]
                text.append(f"- Pare-feu : le conteneur devra pouvoir joindre le port {port}. Le port est ajouté au plan ; sur un UGREEN, la règle n'existera que si le gardien est installé.")
            else:
                text.append("- Aucun Ollama n'a été trouvé, ni dans les paramètres ni parmi les conteneurs. Indiquez son adresse dans les Paramètres.")
        text.append("L'installation reste soumise à la vérification du plan, puis à votre confirmation.")
        return {"intent": "préparation", "text": "\n".join(text), "apps": [{"id": a["id"], "name": a["name"]}], "actions": [{"label": f"Vérifier le plan de {a['name']}", "to": f"/store/{a['id']}/install/{tp['id']}", "preset": preset}] if a["state"] in OK else []}

    def ollama(self) -> list[dict]:
        out = []
        url, host = self.db.setting("ollama_url", self.cfg.ollama_url), self.cfg.host_ip
        if url:
            out.append({"url": url if re.search(r":\d+$", url) else url + ":11434", "why": "adresse des Paramètres"})
        try:
            for c in self.agent.get("/v1/containers"):
                p = next((p["host"] for p in c["ports"] if p["container"] == 11434 and p["host"]), None)
                if "ollama" in c["image"] and p and host:
                    out.append({"url": f"http://{host}:{p}", "why": f"conteneur {c['name']}"})
        except AgentError:
            pass
        return out

    def compare(self, named: list) -> dict:
        rows = [self.facts(n["id"]) for n in named[:4]]
        text = ["Comparaison à partir des fiches du catalogue :"]
        for f in rows:
            text.append(f"\n[{f['id']}] {f['name']}\n- État : {STATE[f['state']]} ; risque {RISK[f['risk']]}\n- Conteneurs : {f['services']} ; mémoire : {mio(f['measured']) + ' mesurés' if f['measured'] else mio(f['min_memory']) + ' demandés' if f['min_memory'] else 'non connue'}\n- Licence : {f['license'] or 'non précisée'} ; proposée par {f['sources']} source(s)")
        known = [f for f in rows if f["measured"] or f["min_memory"]]
        if len(known) == len(rows):
            text.append(f"\nLa plus légère d'après ces chiffres : [{min(rows, key=lambda f: f['measured'] or f['min_memory'])['id']}].")
        else:
            text.append("\nLa mémoire n'est pas connue pour toutes : NEXUS ne désigne donc pas la plus légère.")
        return {"intent": "comparaison", "text": "\n".join(text), "apps": [{"id": f["id"], "name": f["name"]} for f in rows]}

    def alternatives(self, named: list, light: bool) -> dict:
        n = named[0]
        ref, l = self.facts(n["id"]), [self.facts(x["id"]) | {"name": x["name"]} for x in self.catalog.alternatives({"id": n["id"], "category": self.db.val("SELECT category FROM apps WHERE id=?", (n["id"],))}, 14)]
        if light:
            l = [x for x in l if x["services"] <= ref["services"]]
            l.sort(key=lambda x: (x["services"], x["measured"] or x["min_memory"] or 1 << 40))
        l = l[:6]
        if not l:
            return {"intent": "alternatives", "text": f"Aucune application installable du catalogue n'a le même usage que [{n['id']}].", "apps": []}
        head = f"Applications de même usage que [{n['id']}]" + (" et sans conteneur supplémentaire, la moins gourmande connue en premier. Quand la mémoire n'est pas connue, le classement ne tient compte que du nombre de conteneurs :" if light else " :")
        return {"intent": "alternatives", "text": head + "\n" + "\n".join(self.line(x) for x in l), "apps": [{"id": x["id"], "name": x["name"]} for x in l]}

    def redundant(self) -> dict:
        ins = [i for i in self.installed() if i["app_id"]]
        out, seen = [], set()
        for a in ins:
            alt = {x["id"] for x in self.catalog.alternatives({"id": a["app_id"], "category": a["category"]}, 40)}
            for b in ins:
                if b["id"] != a["id"] and (b["app_id"] in alt or b["app_id"] == a["app_id"]) and frozenset((a["id"], b["id"])) not in seen:
                    seen.add(frozenset((a["id"], b["id"])))
                    out.append(f"- {a['name']} et {b['name']} : {'même application installée deux fois' if a['app_id'] == b['app_id'] else 'même catégorie et étiquettes communes'}.")
        return {"intent": "redondance", "text": ("Applications qui semblent faire double emploi. C'est une indication fondée sur les étiquettes, à vous de juger :\n" + "\n".join(out)) if out else "Aucun doublon apparent parmi les applications installées par NEXUS. Les conteneurs externes ne sont pas comparés.", "apps": []}

    def abandoned(self) -> dict:
        ins = [i for i in self.installed() if i["maintenance"] == "abandoned"]
        n = self.db.val("SELECT COUNT(*) FROM apps WHERE maintenance='abandoned'")
        text = "Parmi vos applications : " + (", ".join(f"{i['name']}" for i in ins) if ins else "aucune n'est signalée comme abandonnée par ses sources") + "."
        return {"intent": "abandon", "text": text + f"\nDans le catalogue, {n} application(s) portent un signalement de ce type. L'absence de signalement ne prouve pas qu'un projet est suivi : regardez la date de dernière version dans la fiche.", "apps": [{"id": i["app_id"], "name": i["name"]} for i in ins]}

    def maintenance(self) -> dict:
        now, todo = time.time(), []
        for i in self.installed():
            b = self.db.val("SELECT MAX(created) FROM backups WHERE target=?", (i["id"],))
            if not b or now - b > 14 * 86400:
                todo.append(f"- {i['name']} : " + ("aucune sauvegarde." if not b else f"dernière sauvegarde il y a {int((now - b) / 86400)} jours."))
            if i["status"] in ("missing", "partial"):
                todo.append(f"- {i['name']} : état anormal ({i['status']}).")
        for u in self.db.all("SELECT i.name FROM updates u JOIN installs i ON i.id=u.install_id WHERE u.available=1 AND i.status<>'removed'"):
            todo.append(f"- {u['name']} : mise à jour disponible.")
        try:
            r = self.agent.get("/v1/host")["resources"]
            if r.get("disk_total") and r["disk_free"] / r["disk_total"] < 0.1:
                todo.append(f"- Disque : il ne reste que {mio(r['disk_free'])}, moins de 10 %.")
            if r.get("memory_total") and r["memory_used"] / r["memory_total"] > 0.9:
                todo.append("- Mémoire : plus de 90 % utilisés.")
        except AgentError as e:
            todo.append(f"- Docker n'est pas joignable : {e}.")
        for r in self.db.all("SELECT image,result FROM scans"):
            n = json.loads(r["result"])["counts"].get("CRITICAL", 0)
            if n:
                todo.append(f"- {r['image']} : {n} vulnérabilité(s) critique(s) connue(s).")
        s = self.db.val("SELECT COUNT(*) FROM sources WHERE enabled=1 AND status='error'")
        if s:
            todo.append(f"- Catalogue : {s} source(s) en erreur.")
        return {"intent": "entretien", "text": "À faire, d'après l'état actuel :\n" + "\n".join(todo) if todo else "Rien à signaler : sauvegardes récentes, pas de mise à jour connue en attente, ressources suffisantes.", "apps": []}

    def network(self, named: list) -> dict:
        try:
            g = self.agent.get("/v1/firewall")
        except AgentError:
            g = {}
        text = ["Chaque application installée par NEXUS a son propre réseau : elle ne voit pas les autres.", "Sur un NAS UGREEN, la chaîne UG_FORWARD coupe aussi les échanges entre les conteneurs d'une même application. Le gardien de NEXUS ouvre seulement les échanges nécessaires, un par un."]
        ins = [i for i in self.installed() if not named or any(n["id"] == i["app_id"] for n in named)][:5]
        for i in ins:
            net = json.loads(self.db.val("SELECT plan FROM installs WHERE id=?", (i["id"],))).get("net") or {}
            fl = [f"{f['source']} vers {f['target']} sur le port {f['port']} ({f['why']})" for f in net.get("flows", [])]
            out = sorted({str(e["port"]) for e in net.get("egress", [])})
            text.append(f"- {i['name']} : " + ("; ".join(fl) if fl else "aucun échange interne") + (f"; sortie Internet sur {', '.join(out)}" if out else "; aucune sortie Internet") + ".")
        if g:
            text.append("Gardien du pare-feu : " + ("actif." if g.get("active") else "absent ou inactif. Sur un UGREEN, les applications à plusieurs conteneurs ne peuvent alors pas communiquer."))
        return {"intent": "réseau", "text": "\n".join(text), "apps": [], "actions": [{"label": "Ouvrir la page Réseaux", "to": "/networks"}]}

    def docs(self, named: list) -> dict:
        out = []
        for n in named[:4]:
            f = self.facts(n["id"])
            l = [f"{k} : {f[c]}" for k, c in (("documentation", "documentation"), ("site", "website"), ("dépôt", "repository")) if f[c]]
            out.append(f"[{f['id']}] {f['name']} : " + ("; ".join(l) if l else "aucun lien fourni par les sources") + ".")
        return {"intent": "documentation", "text": "\n".join(out), "apps": [{"id": n["id"], "name": n["name"]} for n in named[:4]]}

    def hardware(self, q: str, t: str) -> dict | None:
        srv, f, crit = self.server(), {}, []
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(go|gio|gb|mo|mio|mb)\b", t)
        limit = 0
        if m:
            limit = int(float(m[1].replace(",", ".")) * (1024 if m[2][0] == "g" else 1)) << 20
            crit.append(f"mémoire de {m[0]} au plus")
        if re.search(r"sans (carte|gpu|nvidia)|without (a )?(gpu|nvidia)", t) or (srv and not srv.get("gpu") and "gpu" in t):
            crit.append("sans carte graphique NVIDIA obligatoire")
            f["no_gpu"] = True
        if re.search(r"\blibres?\b|open.?source", t):
            crit.append("licence libre déclarée")
            f["license"] = "open"
        extra = {"license": "open"} if f.get("license") else {}
        if "gratuit" in t or re.search(r"\bfree\b", t):
            crit.append("gratuites, d'après leur licence")
            extra["badges"] = ["free"]
        if not crit:
            return None
        image = bool(re.search(r"g[ée]n[ée]r\w* (?:des |d.|une? |les )?images?|images? generat|generate images?|cr[ée]er des images", t))
        cat = "ai" if re.search(r"\b(ia|ai|llm)\b", t) else ""
        pool = self.catalog.search(category=cat, states=OK, size=100, sort="popular", **extra)["items"] if cat else self.find(re.sub(r"\d+\s*(go|gio|gb|mo|mio|mb)\b", "", t), 40, **extra)
        if image:
            # La rubrique « images » est presque vide dans les sources : on ajoute les fiches qui annoncent cette fonction.
            crit.insert(0, "génération d'images annoncée dans la fiche")
            seen = {a["id"]: a for a in self.catalog.search(category="image", states=OK, size=20, **extra)["items"]}
            for w in ("stable diffusion", "comfyui", "text-to-image", "image generation", "txt2img"):
                for a in self.catalog.search(w, states=OK, size=30, **extra)["items"]:
                    if w in str(self.db.val("SELECT lower(name||' '||description) FROM apps WHERE id=?", (a["id"],))):
                        seen.setdefault(a["id"], a)
            pool = list(seen.values())
        elif limit:
            known = self.catalog.search(category=cat, states=OK, size=100, sort="popular", max_memory=limit, **extra)["items"]
            pool = known + [a for a in pool if a["id"] not in {k["id"] for k in known}]
        keep, unknown = [], 0
        for a in pool:
            x = self.facts(a["id"])
            if f.get("no_gpu") and (x["gpu"] == "required" or (not f.get("shown") and re.search(r"\bcuda\b|nvidia", a["id"]))):
                continue
            need = x["measured"] or x["min_memory"]
            if limit and need > limit:
                continue
            if limit and not need:
                unknown += 1
            keep.append((not need if limit else False, x))
        keep = [x for _, x in sorted(keep, key=lambda k: k[0])][:8]
        if not keep:
            return {"intent": "matériel", "text": f"Aucune application installable du catalogue ne répond à ces critères ({', '.join(crit)}). NEXUS n'en propose pas par défaut.", "apps": []}
        host = f"Ce serveur : {srv['arch']}, {srv['cpus']} processeurs, {mio(srv['memory'])} de mémoire, {'GPU NVIDIA présent' if srv.get('gpu') else 'pas de GPU NVIDIA utilisable'}.\n" if srv else ""
        note = "\nPour les applications dont la mémoire n'est pas connue, la limite demandée n'a pas pu être vérifiée." if unknown else ""
        gpu = "\n« Sans GPU obligatoire » signifie que le modèle n'en exige pas. La génération sur processeur peut être très lente." if f.get("no_gpu") and (image or cat) else ""
        return {"intent": "matériel", "text": f"{host}Critères retenus : {', '.join(crit)}.\n" + "\n".join(self.line(x, f"licence {x['license']}" if f.get("license") else "") for x in keep) + note + gpu, "apps": [{"id": x["id"], "name": x["name"]} for x in keep]}
