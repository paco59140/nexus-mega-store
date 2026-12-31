"""Modifie la configuration d'une application installée : contrôle, aperçu, application, vérification et retour arrière.

Rien n'est effacé avant la fin : l'ancien conteneur est arrêté et mis de côté, et il revient tel quel si le nouveau échoue."""
import copy
import gzip
import hashlib
import ipaddress
import json
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import edition
from .agent import AgentError
from .compose import NON_WEB, WEB_PORTS, ComposeError
from .edition import MASK
from .installer import InstallError
from .models import Manifest
from .planner import nested
from .tasks import Task

ASIDE = "-avant"
LISTEN_LOG = re.compile(r"(?:listen|serv|start|running|bound|ready|http|port)[^\n]{0,80}?(?::|port\s+)(\d{2,5})\b", re.I)


class Draft:
    """Résultat d'un contrôle : l'ancien plan, le nouveau, et tout ce qui les sépare."""

    def __init__(self, old: dict, new: dict, ch: list[dict], problems: list[dict]):
        self.old, self.new, self.changes, self.problems = old, new, ch, problems
        self.actions = edition.actions(ch)
        self.networks: list[str] = []

    def fingerprint(self) -> str:
        m = json.dumps([self.old["services"], self.new["services"], self.new["options"].get("custom"), self.new["web"], sorted(p["code"] for p in self.problems if p["level"] == "confirm")], sort_keys=True)
        return hashlib.sha256(m.encode()).hexdigest()[:24]


def tar_sum(f: Path) -> dict[str, str]:
    """Contenu d'une archive, fichier par fichier : prouve qu'une copie est identique à l'original."""
    out = {}
    with tarfile.open(f, "r|gz") as t:
        for i in t:
            if i.isfile():
                h, src = hashlib.sha256(), t.extractfile(i)
                while src and (b := src.read(1 << 20)):
                    h.update(b)
                out[i.name.split("/", 1)[-1]] = h.hexdigest()
    return out


class Editeur:
    def __init__(self, cfg, db, agent, guard, installer, backups):
        self.cfg, self.db, self.agent, self.guard, self.inst, self.backups = cfg, db, agent, guard, installer, backups
        self.seen: dict[str, tuple[float, dict]] = {}  # derniers ports écoutés, par conteneur

    def home(self, inst: str) -> str:
        return f"{self.cfg.apps_root}/{inst}"

    def _plan(self, inst: str) -> tuple[dict, dict]:
        row = self.inst.row(inst)
        if row["status"] not in ("running", "stopped"):
            raise InstallError("l'application doit être installée")
        return row, json.loads(row["plan"])

    def _custom(self, plan: dict, custom: dict) -> dict:
        new = copy.deepcopy(plan)
        edition.overlay(new, custom, home=self.home(plan["instance"]), host_ip=self.cfg.host_ip)
        return new

    def _refs(self, plan: dict, source: str) -> list[dict]:
        """Plans où retrouver une valeur masquée. Une version rappelée garde ses propres secrets."""
        if source == "origin":
            return [self._custom(plan, {}), plan]
        if source:
            h = self.db.one("SELECT custom FROM config_history WHERE id=? AND install_id=? AND ok=1", (int(source) if source.isdigit() else 0, plan["instance"]))
            if not h:
                raise KeyError("version introuvable dans l'historique")
            return [self._custom(plan, json.loads(h["custom"] or "{}")), plan]
        return [plan]

    # --- lecture -----------------------------------------------------------
    def load(self, inst: str) -> dict:
        row, plan = self._plan(inst)
        home, m = self.home(inst), Manifest.model_validate_json(row["manifest"])
        cfg = edition.view(plan, home)
        return {"id": inst, "name": row["name"], "critical": bool(row["critical"]), "config": cfg, "original": edition.view(self._custom(plan, {}), home), "customized": bool(plan["options"].get("custom")), "compose": edition.to_compose(cfg, inst, self.cfg.apps_root),
                "home": home, "pending": self._pending(inst), "required": [v.name for v in m.variables if v.required], "history": self.history(inst), "mounts": [{k: x.get(k) for k in ("key", "customizable", "custom")} for x in plan["mounts"]], **self.around(inst)}

    def around(self, inst: str = "") -> dict:
        """Ce qui entoure l'application : réseaux, adresses et matériel réels du serveur."""
        host, info = self.agent.get("/v1/host"), self.agent.get("/v1/info")
        try:
            hw = self.agent.get("/v1/hardware")
        except AgentError as e:
            hw = {"error": str(e)}
        nets = [{**{k: n[k] for k in ("name", "subnets", "containers", "internal")}, "mine": bool(inst) and n["instance"] == inst} for n in self.agent.get("/v1/networks") if n["driver"] == "bridge" and n["name"] != "bridge" and not n["name"].startswith(("nexus-core", "nexus-diag-"))]
        return {"networks": nets, "addresses": host.get("addresses") or [], "host_ip": self.cfg.host_ip, "bind_ip": self.cfg.app_bind_ip, "hardware": hw, "grants_allowed": info["allowed_grants"], "firewall": {"active": bool((info.get("firewall") or {}).get("active")), "filtered": self.guard.filtered()}}

    def _pending(self, inst: str) -> dict | None:
        r = self.db.one("SELECT kind,data FROM pending_ops WHERE install_id=?", (inst,))
        return {"kind": r["kind"], "error": json.loads(r["data"]).get("failed", "")} if r else None

    def history(self, inst: str) -> list[dict]:
        return [{**{k: r[k] for k in ("id", "at", "user", "kind", "detail")}, "ok": bool(r["ok"]), "changes": json.loads(r["changes"])} for r in self.db.all("SELECT * FROM config_history WHERE install_id=? ORDER BY id DESC LIMIT 40", (inst,))]

    def recall(self, inst: str, source: str) -> dict:
        """Configuration d'origine ou version gardée, à prévisualiser avant de l'appliquer."""
        _, plan = self._plan(inst)
        return {"config": edition.view(self._refs(plan, source)[0], self.home(inst)), "source": source}

    def to_text(self, inst: str, config: dict, source: str = "") -> str:
        return edition.to_compose(self._shape(inst, config, source), inst, self.cfg.apps_root)

    def _shape(self, inst: str, config: dict, source: str) -> dict:
        """Formulaire complété et normalisé, toujours masqué."""
        _, plan = self._plan(inst)
        new, _ = self._new(plan, config, self._refs(plan, source), allocate=False)
        out = edition.view(new, self.home(inst))
        typed = {s["service"]: s["environment"] for s in config["services"]}
        for s in out["services"]:  # une valeur que la personne vient de saisir reste visible pour elle
            s["environment"] = {k: typed.get(s["service"], {}).get(k, v) for k, v in s["environment"].items()}
        return out

    def from_text(self, inst: str, text: str, env: dict[str, str], source: str = "") -> dict:
        _, plan = self._plan(inst)
        return edition.Reader(text, edition.view(self._refs(plan, source)[0], self.home(inst)), inst, self.cfg.apps_root, env).run()

    def reveal(self, inst: str, service: str, key: str) -> str:
        _, plan = self._plan(inst)
        return next(s for s in plan["services"] if s["service"] == service)["environment"][key]

    # --- contrôle ------------------------------------------------------------
    def _new(self, plan: dict, config: dict, refs: list[dict], allocate: bool = True) -> tuple[dict, dict]:
        inst = plan["instance"]
        want = edition.specs_from(config, plan, refs, self.cfg.apps_root)
        if allocate:
            self._allocate(inst, want)
        custom = edition.delta(plan, want)
        old = plan["options"].get("custom") or {}
        if custom and old.get("grants"):
            custom["grants"] = old["grants"]
        return self._custom(plan, custom), custom

    def _allocate(self, inst: str, want: dict) -> None:
        """Port du serveur laissé vide : NEXUS prend le premier libre."""
        todo = [p for s in want["services"] for p in s["ports"] if not p["host"]]
        if todo:
            used, _ = self.guard.used_ports(inst)
            taken = {(p["host"], p["protocol"]) for s in want["services"] for p in s["ports"] if p["host"]}
            for p in todo:
                p["host"] = self.guard.free_port(p["container"], p["protocol"], used, taken) or 0
                taken.add((p["host"], p["protocol"]))

    def prepare(self, inst: str, config: dict, source: str = "") -> Draft:
        _, plan = self._plan(inst)
        if p := self._pending(inst):
            raise InstallError("une opération inachevée doit d'abord être terminée pour cette application" + (f" : {p['error']}" if p["error"] else ""))
        new, _ = self._new(plan, config, self._refs(plan, source))
        return self._judge(plan, new)

    def _judge(self, plan: dict, new: dict, forced: set[str] = frozenset()) -> Draft:
        """Passe tous les contrôles possibles sans rien modifier."""
        inst, home = plan["instance"], self.home(plan["instance"])
        problems: list[dict] = []

        def say(level: str, code: str, text: str, service: str = "", field: str = "", **more) -> None:
            if not any(p["code"] == code and p["text"] == text for p in problems):
                problems.append({"level": level, "code": code, "text": text, "service": service, "field": field, **more})
        ch = edition.changes(plan, new, home)
        act = edition.actions(ch) | dict.fromkeys(forced, "recreate")
        before = {s["service"]: s for s in plan["services"]}
        cont = {c["name"]: c for c in self.agent.get("/v1/containers")}
        nets = {n["name"]: n for n in self.agent.get("/v1/networks")}
        vols = {v["name"] for v in self.agent.get("/v1/volumes")}
        self._judge_ports(plan, new, say, cont)
        made = [n["name"] for n in new.get("networks") or []]
        fresh: list[str] = []
        for s in new["services"]:
            n, o, live = s["service"], before[s["service"]], cont.get(s["name"])
            if live and live["instance"] != inst:
                say("error", f"foreign:{n}", f"Le conteneur {s['name']} a été recréé hors de NEXUS : reprenez-le d'abord dans « Écarts avec Docker »", n)
            self._judge_values(s, o, new, say)
            # Réseaux
            for x in s["networks"]:
                name = x["name"]
                if name == s.get("network") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name):
                    say("error", f"net:{n}:{name}", f"{n} : réseau invalide ou déjà relié : {name[:60]}", n, "networks")
                elif name not in nets and name not in made and not name.startswith(f"nexus-{inst}-"):
                    say("error", f"net:{n}:{name}", f"{n} : le réseau {name} n'existe pas. Un nouveau réseau de cette application doit s'appeler nexus-{inst}-…", n, "networks")
                elif name not in nets:
                    fresh.append(name)
                else:
                    x["foreign"] = nets[name]["instance"] != inst
                    if x["foreign"] and name not in {y["name"] for y in edition.value(o, "networks")}:
                        say("confirm", f"net:{n}:{name}", f"{n} pourra parler à tous les conteneurs du réseau {name} ({', '.join(nets[name]['containers'][:6]) or 'aucun pour le moment'}), et eux à {n}.", n, "networks")
                    if x.get("ip"):
                        self._judge_ip(x["ip"], nets[name]["subnets"], [c for c in cont.values() if c["name"] != s["name"] and c["networks"].get(name) == x["ip"]], n, say)
            mine = ((new["options"].get("custom") or {}).get("services") or {}).get(n, {}).get("fields") or {}
            if "networks" in mine:  # l'accord donné pour un réseau étranger doit survivre à une mise à jour
                mine["networks"] = copy.deepcopy(s["networks"])
            if s.get("ip") and s["ip"] != o.get("ip"):
                self._judge_ip(s["ip"], [new["network"].get("subnet")], [c for c in cont.values() if c["name"] != s["name"] and c["networks"].get(s["network"]) == s["ip"]] + [{"name": y["name"]} for y in new["services"] if y is not s and y.get("ip") == s["ip"]], n, say)
            self._judge_mounts(plan, new, s, o, live, act.get(n), say)
            if act.get(n) in ("recreate", "network"):
                self._judge_policy(new, s, nets, vols, say)
                if act[n] == "recreate" and live and live["state"] == "running" and live["instance"] == inst:
                    try:
                        lost = self.agent.get(f"/v1/containers/{quote(s['name'])}/unsaved")
                    except AgentError:
                        lost = []
                    if lost:
                        say("confirm", f"unsaved:{n}", f"{n} a écrit des fichiers hors de tout volume. Recréer le conteneur les efface : {', '.join(lost[:6])}{'…' if len(lost) > 6 else ''}", n, "mounts")
            for dep in new["depends"].get(n) or {}:
                if dep not in before:
                    say("error", f"dep:{n}:{dep}", f"{n} : dépendance inconnue : {dep}", n, "depends")
        if two := nested(new["mounts"]):
            say("error", "nested", f"Deux dossiers de l'application sont l'un dans l'autre : {two[0]} et {two[1]}. Séparez-les.", field="mounts")
        if new["web"] is None and plan["web"]:
            say("warn", "web", "L'application n'aura plus d'adresse web dans NEXUS.", field="web")
        elif new["web"] and new["web"] != plan["web"]:
            say("info", "web", f"Nouvelle adresse dans NEXUS : {new['url']}", field="web")
        d = Draft(plan, new, ch, problems)
        d.actions, d.networks = act, list(dict.fromkeys(fresh))
        return d

    @staticmethod
    def _judge_ip(ip: str, subnets: list, used: list, n: str, say) -> None:
        try:
            a = ipaddress.IPv4Address(ip)
            r = [ipaddress.ip_network(x, strict=False) for x in subnets if x and ":" not in x]
            if not any(a in x and a not in (x[0], x[1], x[-1]) for x in r):
                say("error", f"ip:{n}:{ip}", f"{n} : l'adresse {ip} n'est pas utilisable dans ce réseau ({', '.join(map(str, r)) or 'sans adresse connue'})", n, "networks")
        except ValueError:
            say("error", f"ip:{n}:{ip}", f"{n} : adresse IP invalide : {ip[:40]}", n, "networks")
        if used:
            say("error", f"ipused:{n}:{ip}", f"{n} : l'adresse {ip} est déjà prise par {used[0]['name']}", n, "networks")

    def _judge_ports(self, plan: dict, new: dict, say, cont: dict) -> None:
        old = [(s["service"], p) for s in plan["services"] for p in edition.ports_of(s)]
        mine = [(s["service"], p) for s in new["services"] for p in edition.ports_of(s)]
        add = [x for x in mine if x not in old]
        if not add:
            return
        used, seen = self.guard.used_ports(plan["instance"])
        here = set(self.agent.get("/v1/host").get("addresses") or [])
        if not seen:
            say("warn", "ports", "Les ports du système ne sont pas visibles par NEXUS : seuls ceux de Docker sont vérifiés.", field="ports")
        for n, p in add:
            key, label = (p["host"], p["protocol"]), f"{p['host']}/{p['protocol']}"
            if not (1 <= p["host"] <= 65535 and 1 <= p["container"] <= 65535):
                say("error", f"port:{label}", f"{n} : port hors limites ou aucun port libre ({label})", n, "ports")
                continue
            if new_net := next(s for s in new["services"] if s["service"] == n).get("network_mode"):
                say("error", f"port:{label}", f"{n} : ce service utilise le mode réseau « {new_net} », un port ne peut pas être publié", n, "ports")
            who = [w for w in used.get(key, []) if edition.same_ip(w["ip"], p["host_ip"])]
            if who:
                free = self.guard.free_port(p["host"], p["protocol"], used, {(x["host"], x["protocol"]) for _, x in mine})
                say("error", f"port:{label}", f"Le port {label} est déjà utilisé par {who[0]['who']}. Port libre proposé : {free}", n, "ports", fix={"service": n, "port": p, "host": free})
            if sum((x["host"], x["protocol"]) == key and edition.same_ip(x["host_ip"], p["host_ip"]) for _, x in mine) > 1:
                say("error", f"twice:{label}", f"Le port {label} est demandé deux fois.", n, "ports")
            ip = p["host_ip"]
            if ip:
                try:
                    a = ipaddress.ip_address(ip)
                except ValueError:
                    say("error", f"addr:{ip}", f"Adresse d'écoute invalide : {ip[:40]}", n, "ports")
                    continue
                if here and a.version == 4 and not a.is_unspecified and not a.is_loopback and ip not in here:
                    say("error", f"addr:{ip}", f"L'adresse {ip} n'appartient pas à ce serveur. Adresses possibles : {', '.join(sorted(here)[:8])}", n, "ports")
                if a.is_global:
                    say("confirm", f"public:{ip}", f"{ip} est une adresse publique : l'application serait visible depuis Internet.", n, "ports")
            if ip in ("127.0.0.1", "::1"):
                say("info", f"only:{label}", f"Le port {label} ne sera joignable que depuis le serveur lui-même, pas depuis vos autres appareils.", n, "ports")
            wide = ip in ("", "0.0.0.0", "::")
            if wide and any(ipaddress.ip_address(x).is_global for x in here):
                say("confirm", f"wide:{label}", f"Ce serveur a une adresse publique : le port {label}, ouvert sur toutes les adresses, serait visible depuis Internet.", n, "ports")
            if p["protocol"] == "tcp" and ip not in ("127.0.0.1", "::1"):
                x = next((y for y in self._listen(next(s["name"] for s in new["services"] if s["service"] == n), cont)["ports"] if y["port"] == p["container"] and y["protocol"] == "tcp"), None)
                if x and x["local"]:
                    say("warn", f"local:{n}:{p['container']}", f"{n} n'écoute le port {p['container']} que pour lui-même (127.0.0.1) : publier ce port ne suffira pas. Réglez l'application pour qu'elle écoute sur 0.0.0.0.", n, "ports")
                if x and x["http"] and x["http"]["auth"] == "unknown":
                    lock = [k for k, v in next(y for y in new["services"] if y["service"] == n)["environment"].items() if v and re.search(r"pass|auth|token|secret", k, re.I) and edition.sensitive(k, v)]
                    say("confirm", f"auth:{n}:{p['container']}", f"La page d'accueil du port {p['container']} de {n} s'ouvre sans mot de passe. " + (f"Un mot de passe est réglé ({', '.join(lock[:3])}), mais NEXUS n'a pas pu vérifier qu'il protège l'application : contrôlez-le à la première ouverture." if lock else "Toute personne de votre réseau pourra l'ouvrir."), n, "ports")
                elif x and x["http"]:
                    say("ok", f"auth:{n}:{p['container']}", f"Le port {p['container']} de {n} demande une connexion ({'HTTP ' + str(x['http']['status']) if x['http']['auth'] == 'required' else 'page de connexion'}).", n, "ports")
                elif not x and p["container"] not in NON_WEB:
                    say("info", f"quiet:{n}:{p['container']}", f"Aucun service n'a été vu sur le port {p['container']} de {n} pour le moment : l'authentification n'a pas pu être vérifiée.", n, "ports")
                if p["container"] in NON_WEB:
                    say("confirm", f"db:{n}:{p['container']}", f"Le port {p['container']} de {n} est celui d'une base de données ou d'un service d'administration. Les applications du même réseau n'ont pas besoin qu'il soit publié.", n, "ports")
        gone = {p["host"]: next((q["host"] for m, q in add if m == n and q["container"] == p["container"] and q["protocol"] == p["protocol"]), None) for n, p in old if (n, p) not in mine}
        for s in new["services"]:
            for k, v in s["environment"].items():
                for a, b in gone.items():
                    if b and self.cfg.host_ip and f"{self.cfg.host_ip}:{a}" in v and not edition.sensitive(k, v):
                        say("warn", f"url:{s['service']}:{k}", f"{s['service']} : {k} contient encore l'ancienne adresse, avec le port {a}.", s["service"], "environment", fix={"service": s["service"], "key": k, "value": v.replace(f"{self.cfg.host_ip}:{a}", f"{self.cfg.host_ip}:{b}")})

    def _judge_values(self, s: dict, o: dict, new: dict, say) -> None:
        n = s["service"]
        for k in o["environment"]:
            a, b = o["environment"][k], s["environment"].get(k)
            if a == b or len(a) < 6 or not edition.sensitive(k, a):
                continue
            also = sorted({y["service"] for y in new["services"] for v in [*y["environment"].values(), *(y["command"] or [])] if a in v} - {n} | ({n} if any(a in v for v in s["environment"].values()) else set()))
            if also:
                say("confirm", f"shared:{n}:{k}", f"{n} : l'ancienne valeur de {k} est encore utilisée par {', '.join(also)}. Changez-la partout, sinon ces services ne se reconnaîtront plus.", n, "environment")
            if re.search(r"postgres|mysql|mariadb|mongo", s["image"]):
                say("warn", f"dbpass:{n}:{k}", f"{n} : une base de données garde le mot de passe de sa création. Changer {k} ne le change pas dans les données existantes.", n, "environment")
        host = self.agent.get("/v1/host")["resources"] if any(edition.value(s, k) != edition.value(o, k) for k in ("cpus", "memory", "cpuset")) else {}
        if s["memory"] and s["memory"] < 6 << 20:
            say("error", f"mem:{n}", f"{n} : Docker exige au moins 6 Mio de mémoire", n, "memory")
        if s["memory"] and host.get("memory_total") and s["memory"] > host["memory_total"]:
            say("error", f"mem:{n}", f"{n} : la limite de mémoire dépasse la mémoire du serveur ({host['memory_total'] >> 20} Mio)", n, "memory")
        if s.get("memory_reservation") and s["memory"] and s["memory_reservation"] > s["memory"]:
            say("error", f"memr:{n}", f"{n} : la mémoire réservée dépasse la limite", n, "memory_reservation")
        if (s.get("memory_swap") or 0) > 0 and s["memory_swap"] < s["memory"] or s.get("memory_swap") and not s["memory"]:
            say("error", f"swap:{n}", f"{n} : la limite « mémoire et échange » exige une limite de mémoire, et doit être au moins égale à elle", n, "memory_swap")
        if host:
            cpus = (self.agent.get("/v1/info").get("cpus")) or 0
            top = max([int(x) for x in re.findall(r"\d+", s.get("cpuset") or "")], default=0)
            if cpus and ((s.get("cpus") or 0) > cpus or top >= cpus):
                say("error", f"cpu:{n}", f"{n} : ce serveur a {cpus} processeurs, numérotés de 0 à {cpus - 1}", n, "cpus")
        for k, why in (("privileged", "le mode privilégié donne presque tous les droits sur le serveur"),):
            if s.get(k) and not o.get(k):
                say("confirm", f"{k}:{n}", f"{n} : {why}.", n, k)

    def _judge_mounts(self, plan: dict, new: dict, s: dict, o: dict, live: dict | None, act: str | None, say) -> None:
        n, inst = s["service"], plan["instance"]
        a, b = ({m["target"]: m for m in map(edition.mount, x["mounts"])} for x in (o, s))
        if len(b) != len(s["mounts"]):
            say("error", f"dup:{n}", f"{n} : deux stockages visent le même dossier du conteneur", n, "mounts")
        for t, m in b.items():
            if a.get(t) == m:
                continue
            if ".." in t.split("/") or t == "/" or not re.fullmatch(r"/[^\0\r\n]{1,900}", t):
                say("error", f"target:{n}:{t}", f"{n} : dossier du conteneur invalide : {t[:80]}", n, "mounts")
                continue
            src = m["source"]
            if m["type"] != "tmpfs" and (not src or ".." in src.split("/") or not re.fullmatch(r"[^\0\r\n]{1,900}", src)):
                say("error", f"source:{n}:{t}", f"{n} : choisissez l'emplacement de {t}", n, "mounts")
                continue
            old = a.get(t)
            if m["type"] == "bind" and not edition.inside(src, self.home(inst)) and not src.endswith("docker.sock") and not (old and old["source"] == src):
                r = self.agent.call("POST", "/v1/folders/check", {"path": src, "instance": inst})
                if not r["ok"]:
                    say("error", f"folder:{src}", f"{r['error'][:1].upper()}{r['error'][1:]}.", n, "mounts")
                else:
                    if not m["read_only"]:
                        say("confirm", f"folder:{src}", f"{n} pourra lire, modifier et effacer tout ce que contient {src}. S'il n'existe pas, NEXUS le créera.", n, "mounts")
                    if r["used_by"]:
                        say("warn", f"usedby:{src}", f"{src} est aussi utilisé par : {', '.join(r['used_by'])}.", n, "mounts")
            if old and old["source"] != src:
                say("confirm", f"moved:{n}:{t}", f"{n} : {t} changera d'emplacement. Les données actuelles restent dans {old['source'] or 'la mémoire'}, jamais effacées ; cochez « Copier les données » pour les reprendre.", n, "mounts")
            if not old and live and live["state"] == "running" and live["instance"] == inst and not any(t.startswith(x + "/") for x in a):
                try:
                    st = self.agent.call("POST", f"/v1/containers/{quote(s['name'])}/stat", {"path": t})
                except AgentError:
                    st = {"exists": False}
                if st["exists"]:
                    say("confirm", f"mask:{n}:{t}", f"{n} : {t} existe déjà dans l'application. Le nouveau stockage cachera son contenu actuel.", n, "mounts")
        for t, m in a.items():
            if t not in b and m["type"] != "tmpfs":
                say("confirm", f"gone:{n}:{t}", f"{n} n'aura plus accès à {t}. Les données restent dans {m['source']}, jamais effacées.", n, "mounts")

    def _judge_policy(self, new: dict, s: dict, nets: dict, vols: set, say) -> None:
        """L'agent a le dernier mot : il dit ici ce qu'il refuserait, avant tout arrêt."""
        n, custom = s["service"], new["options"].get("custom")
        probe = {**s, "networks": [x for x in s["networks"] if x["name"] in nets], "mounts": [m for m in s["mounts"] if m["type"] != "volume" or m["source"] in vols]}
        had = set(s.get("grants") or [])
        for _ in range(8):
            try:
                r = self.agent.call("POST", "/v1/check/container", {"spec": {**probe, "grants": sorted(had)}, "replaces": s["name"]})
            except AgentError as e:
                if e.status == 503:
                    raise
                say("error", f"policy:{n}", f"{n} : {e}", n)
                return
            if r["ok"]:
                break
            if r["grant"] and "confirmation explicite" in r["error"] and r["grant"] not in had:
                had.add(r["grant"])
                say("confirm", f"grant:{r['grant']}", f"{n} : {r['error'].split(' : confirmation')[0]}. Cette autorisation sensible est ouverte par l'administrateur du serveur ; confirmez-la pour cette application.", n)
                continue
            say("error", f"policy:{n}", f"{n} : {r['error']}", n)
            return
        if had - set(s.get("grants") or []) and custom is not None:
            custom["grants"] = sorted({*(custom.get("grants") or []), *had})
            for x in new["services"]:
                x["grants"] = sorted({*(x.get("grants") or []), *custom["grants"]})

    def check(self, inst: str, config: dict, source: str = "") -> dict:
        d = self.prepare(inst, config, source)
        home = self.home(inst)
        va, vb = edition.view(d.old, home), edition.view(d.new, home)
        return {"ok": not any(p["level"] == "error" for p in d.problems), "changed": bool(d.changes), "fingerprint": d.fingerprint(), "changes": d.changes, "actions": d.actions, "scope": self.scope(d), "problems": d.problems, "config": vb,
                "before": edition.to_compose(va, inst, self.cfg.apps_root), "after": edition.to_compose(vb, inst, self.cfg.apps_root), "url": d.new["url"]}

    @staticmethod
    def scope(d: Draft) -> str:
        a = set(d.actions.values())
        n = sum(v == "recreate" for v in d.actions.values())
        return ("full" if n == len(d.new["services"]) and n > 1 else "partial" if n and len(d.new["services"]) > 1 else "recreate" if n else "network" if "network" in a else "live" if "live" in a else "paper" if d.changes else "none")

    # --- application -----------------------------------------------------------
    def apply(self, t: Task, inst: str, config: dict, *, fingerprint: str, accept: list[str], source: str = "", backup: bool = False, copy_data: list[str] = (), user: str | None = None) -> dict:
        t.step(1, 7, "Contrôle de la configuration")
        d = self.prepare(inst, config, source)
        t.secrets |= edition.secrets_of([*d.old["services"], *d.new["services"]])
        if bad := [p["text"] for p in d.problems if p["level"] == "error"]:
            raise InstallError("rien n'a été modifié : " + " ; ".join(bad))
        if fingerprint != d.fingerprint():
            raise InstallError("rien n'a été modifié : la situation a changé depuis l'aperçu que vous avez validé. Relancez l'aperçu")
        if left := [p["text"] for p in d.problems if p["level"] == "confirm" and p["code"] not in accept]:
            raise InstallError("rien n'a été modifié, il manque votre accord : " + " ; ".join(left))
        if not d.changes:
            return {"install": inst, "changed": False}
        kind = "origine" if source == "origin" else "retour" if source else "modification"
        return self._run(t, inst, d, backup=backup, copy_data=list(copy_data), user=user, kind=kind)

    def _history(self, inst: str, user, kind: str, ok: bool, ch: list, custom: dict, detail: str = "") -> None:
        self.db.run("INSERT INTO config_history(install_id,at,user,kind,ok,changes,custom,detail) VALUES(?,?,?,?,?,?,?,?)", (inst, time.time(), user, kind, int(ok), json.dumps(ch, ensure_ascii=False), self.db.vault.seal(json.dumps(custom)) if ok else "", detail[:1000]))
        self.db.run("DELETE FROM config_history WHERE install_id=? AND id NOT IN (SELECT id FROM config_history WHERE install_id=? ORDER BY id DESC LIMIT 60)", (inst, inst))

    def _call(self, name: str, what: str, body: dict) -> dict:
        return self.agent.call("POST", f"/v1/containers/{quote(name)}/{what}", body)

    def _live(self, t: Task, s: dict) -> None:
        r = self._call(s["name"], "update", {k: edition.value(s, k) for k in edition.LIVE})
        for w in r["warnings"]:
            t.log(f"Docker : {w}", "warn")

    def _wire(self, t: Task, s: dict) -> None:
        """Relie et détache pour arriver exactement aux réseaux voulus. Aucun autre conteneur n'est touché."""
        if not s.get("network"):
            return
        have = {x["name"]: x for x in self.agent.get(f"/v1/containers/{quote(s['name'])}/spec")["networks"]}
        want = {x["name"]: x for x in edition.value(s, "networks")}
        for n, x in have.items():
            y = want.get(n)
            if not y or (y.get("ip") and y["ip"] != x["ip"]) or (not y.get("ip") and x["ip"]) or not set(y.get("aliases") or []) <= set(x["aliases"]):
                self._call(s["name"], "disconnect", {"name": n})
                t.log(f"{s['service']} détaché du réseau {n}")
                x["off"] = True
        for n, y in want.items():
            if n not in have or have[n].get("off"):
                self._call(s["name"], "connect", y)
                t.log(f"{s['service']} relié au réseau {n}")

    def _export(self, name: str, target: str, f: Path) -> None:
        with gzip.open(f, "wb", compresslevel=1) as z:
            for chunk in self.agent.export(name, target):
                z.write(chunk)

    def _run(self, t: Task, inst: str, d: Draft, *, backup: bool, copy_data: list[str], user, kind: str) -> dict:
        row = self.inst.row(inst)
        old, new, ch, act = d.old, d.new, d.changes, d.actions
        specs = {s["service"]: s for s in new["services"]}
        states = {c["name"]: c["state"] for c in self.agent.get("/v1/containers") if c["instance"] == inst}
        for n in [x for x in states if x.endswith(ASIDE)]:  # reste d'une modification réussie dont le nettoyage avait échoué
            if states[n] != "running":
                self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
        run = "running" in states.values()
        redo = [s["service"] for s in new["services"] if act.get(s["service"]) == "recreate"]
        fresh = [n for n in redo if specs[n]["name"] not in states]
        live = [n for n in specs if n not in redo and any(c["service"] == n and c["action"] == "live" for c in ch)]
        wired = [n for n in specs if n not in redo and any(c["service"] == n and c["action"] == "network" for c in ch)]
        custom = new["options"].get("custom") or {}
        if not redo and not live and not wired:
            t.step(7, 7, "Enregistrement")
            self._save(inst, row, new, None)
            self._history(inst, user, kind, True, ch, custom)
            return {"install": inst, "changed": True, "url": new["url"]}
        bk = ""
        if backup:
            t.step(2, 7, "Sauvegarde des données")
            bk = self.backups.backup_app(t, inst, "avant modification")["backup"]
        op = {"redo": redo, "fresh": fresh, "live": live, "wired": wired, "run": run, "nets": [], "vols": [], "backup": bk, "user": user, "done": False}
        self.backups._begin(inst, "config", **op)
        tmp = None
        try:
            t.step(3, 7, "Réseaux et stockage")
            for n in d.networks:
                net = {"name": n, "subnet": self.guard.free_subnet()}
                op["nets"].append(n)
                self.backups._begin(inst, "config", **op)
                self.agent.call("POST", "/v1/networks", {"instance": inst, **net})
                new["networks"] = [*(new.get("networks") or []), net]
                t.log(f"Réseau créé : {n} ({net['subnet']})")
            vols = {v["name"] for v in self.agent.get("/v1/volumes")}
            for v in new["volumes"]:
                if v not in vols:
                    op["vols"].append(v)
                    self.backups._begin(inst, "config", **op)
                    self.agent.call("POST", "/v1/volumes", {"instance": inst, "name": v})
                    t.log(f"Volume créé : {v}")
            if any(c["field"] == "mounts" for c in ch) or fresh:
                self.inst.prepare_dirs(t, new)
            t.step(4, 7, "Remplacement des conteneurs concernés" if redo else "Réglage sans arrêt")
            for n in reversed(redo):
                if n not in fresh:
                    self._call(specs[n]["name"], "stop", None)
                    t.log(f"Arrêté : {specs[n]['name']}")
            for n in redo:
                if n not in fresh:
                    self._call(specs[n]["name"], "rename", {"name": specs[n]["name"][:120] + ASIDE})
                for w in self.agent.call("POST", "/v1/containers", specs[n])["warnings"]:
                    t.log(f"Docker : {w}", "warn")
                t.log(f"Conteneur créé : {specs[n]['name']}")
            if copy_data:
                tmp = Path(tempfile.mkdtemp(prefix="config-", dir=self.cfg.data_dir))
                self._migrate(t, inst, specs, redo, fresh, copy_data, op["vols"], tmp)
            for n in live:
                self._live(t, specs[n])
                t.log(f"{n} : limites changées sans arrêt")
            for n in wired:
                self._wire(t, specs[n])
            t.step(5, 7, "Démarrage")
            self.inst.open_network(t, new)
            self._start(t, new, redo if run else [s["service"] for s in new["services"]])
            t.step(6, 7, "Vérification du fonctionnement")
            self.inst.check_health(t, new, self.inst.sick)
            pr = self.inst.wait_probe(t, new)
            if new["web"] and not pr["ok"] and (row["verified"] or new["web"] != old["web"]) and not (pr["ok"] is None and new["web"] != old["web"]):
                raise InstallError(f"l'interface ne répond pas avec cette configuration ({pr['error']})")
            if new["web"]:
                t.log(f"Interface : HTTP {pr['status']} sur {new['url']}" if pr["ok"] else f"Interface non vérifiée : {pr['error']}", "info" if pr["ok"] else "warn")
            self._agree(t, new, ch)
            t.check()
        except BaseException as e:
            self.inst.dump_logs(t, new)
            self._back(t, inst, old, op, e, ch, kind)
            raise InstallError(f"modification annulée, la configuration précédente est de nouveau en place et contrôlée : {e}") from e
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        t.step(7, 7, "Enregistrement")
        with self.db.tx():
            self._save(inst, row, new, pr)
            self._history(inst, user, kind, True, ch, custom)
            self.backups._begin(inst, "config", **{**op, "done": True})
        self._clean(t, inst)
        if not run:
            with t.shield():
                self.inst.stop_all(inst, t.log)
                self.db.run("UPDATE installs SET status='stopped' WHERE id=?", (inst,))
        return {"install": inst, "changed": True, "url": new["url"], "probe": pr, "backup": bk, "recreated": redo, "live": live, "networks": wired}

    def _save(self, inst: str, row: dict, plan: dict, pr: dict | None) -> None:
        rep = json.loads(row["report"]) | {"url": plan["url"]} | ({"probe": pr} if pr else {})
        ok = bool(row["verified"]) if pr is None else bool(pr["ok"])
        self.db.run("UPDATE installs SET plan=?,report=?,verified=?,status=?,updated=? WHERE id=?", (self.db.vault.seal(json.dumps(plan)), json.dumps(rep), int(ok and bool(plan["web"])), row["status"] if pr is None else "running", time.time(), inst))

    def _start(self, t: Task, plan: dict, which: list[str]) -> None:
        name = {s["service"]: s["name"] for s in plan["services"]}
        for s in plan["services"]:
            if s["service"] not in which:
                continue
            for dep, cond in (plan["depends"].get(s["service"]) or {}).items():
                if dep in name and cond != "service_started":
                    self.inst._wait(t, name[dep], cond, self.inst.health_timeout)
            t.check()
            self._call(s["name"], "start", None)
            t.log(f"Démarré : {s['name']}")

    def _migrate(self, t: Task, inst: str, specs: dict, redo: list, fresh: list, keys: list[str], made: list[str], tmp: Path) -> None:
        """Copie les données vers leur nouvel emplacement, puis relit la copie fichier par fichier."""
        for i, key in enumerate(keys):
            n, _, target = key.partition(":")
            m = next((m for m in map(edition.mount, specs.get(n, {"mounts": []})["mounts"]) if m["target"] == target), None)
            if not m or n not in redo or n in fresh or m["type"] == "tmpfs":
                raise InstallError(f"aucune donnée à copier pour {key}")
            if shutil.disk_usage(tmp).free < 2 << 30:
                raise InstallError("moins de 2 Gio libres pour la copie des données")
            a, b = tmp / f"{i}.gz", tmp / f"{i}b.gz"
            self._export(specs[n]["name"], target, b)
            if m["source"] not in made and tar_sum(b):
                raise InstallError(f"{m['source']} contient déjà des fichiers : rien n'y est écrit. Choisissez un emplacement vide")
            self._export(specs[n]["name"][:120] + ASIDE, target, a)
            with gzip.open(a, "rb") as z:
                self.agent.import_(specs[n]["name"], target, iter(lambda z=z: z.read(1 << 18), b""))
            self._export(specs[n]["name"], target, b)
            want = tar_sum(a)
            if tar_sum(b) != want:
                raise InstallError(f"la copie de {target} n'est pas identique à l'original")
            t.log(f"{len(want)} fichier(s) copiés vers {m['source']} et relus, identiques à l'original")

    def _agree(self, t: Task, plan: dict, ch: list[dict]) -> None:
        """Docker a-t-il vraiment appliqué ce qui a été demandé ?"""
        asked = {(c["service"], c["field"]) for c in ch}
        for x in self.gaps(plan):
            for c in x["changes"]:
                if (c["service"], c["field"]) in asked:
                    raise InstallError(f"Docker n'a pas appliqué la configuration demandée pour {c['service']} ({c['field']} {c['label']})")
                t.log(f"{c['service']} : écart avec Docker sur {c['field']} {c['label']}", "warn")

    def _clean(self, t: Task, inst: str) -> None:
        with t.shield():
            for n in self.inst.names(inst):
                if n.endswith(ASIDE):
                    try:
                        self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
                    except AgentError as e:
                        t.log(f"Ancien conteneur arrêté, retiré plus tard : {n} ({e})", "warn")
            self.backups._end(inst)

    # --- retour arrière -----------------------------------------------------------
    def _back(self, t: Task, inst: str, old: dict, op: dict, cause: BaseException, ch: list = (), kind: str = "modification") -> None:
        t.log(f"ROLLBACK_STARTED : {cause}. Retour à la configuration précédente", "warn")
        try:
            with t.shield():
                have = set(self.inst.names(inst))
                for s in old["services"]:
                    n, aside = s["name"], s["name"][:120] + ASIDE
                    if aside in have:
                        if n in have:
                            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
                        self._call(aside, "rename", {"name": n})
                        t.log(f"Ancien conteneur remis en place : {n}")
                    elif s["service"] in op["fresh"]:
                        if n in have:
                            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
                    elif n not in have:
                        self.agent.call("POST", "/v1/containers", s)
                        t.log(f"Conteneur recréé avec l'ancienne configuration : {n}")
                    elif s["service"] in op["live"] or s["service"] in op["wired"]:
                        r = edition.real_spec(s, self.agent.get(f"/v1/containers/{quote(n)}/spec"))
                        if any(edition.value(r, k) != edition.value(s, k) and not edition.value(s, k) for k in edition.LIMITS):
                            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")  # Docker ne sait pas retirer une limite à chaud
                            self.agent.call("POST", "/v1/containers", s)
                            t.log(f"Conteneur recréé sans la nouvelle limite : {n}")
                        else:
                            self._live(t, s)
                            self._wire(t, s)
                self.inst.open_network(t, old)
                if len(op["fresh"]) < len(old["services"]):
                    todo = {**old, "services": [s for s in old["services"] if s["service"] not in op["fresh"]]}
                    if op["run"]:
                        self._start(t, todo, [s["service"] for s in todo["services"]])
                        self.inst.check_health(t, todo)
                        if self.inst.row(inst)["verified"]:
                            pr = self.inst.wait_probe(t, old)
                            if not pr["ok"]:
                                raise InstallError(f"l'interface ne répond plus ({pr['error']})")
                    else:
                        self.inst.stop_all(inst, t.log)
                    if gap := [c for x in self.gaps(todo) for c in x["changes"]]:
                        t.log("Écart restant après le retour : " + ", ".join(f"{c['service']} {c['field']} {c['label']}" for c in gap), "warn")
                for kind_, names in (("networks", op["nets"]), ("volumes", op["vols"])):
                    for n in names:
                        try:
                            self.agent.call("DELETE", f"/v1/{kind_}/{quote(n)}")
                        except AgentError as e:
                            if e.status != 404:
                                t.log(f"{n} : créé pour cette opération et non retiré ({e})", "warn")
                self.backups._end(inst)
            t.log("ROLLBACK_VERIFIED : l'ancienne configuration est rétablie et contrôlée", "warn")
            self._history(inst, op.get("user"), kind, False, list(ch), {}, t.mask(f"annulée : {cause}"))
        except Exception as e:
            self.backups._begin(inst, "config", **{**op, "failed": t.mask(str(e))[:500]})
            self._history(inst, op.get("user"), kind, False, list(ch), {}, t.mask(f"RETOUR ARRIÈRE ÉCHOUÉ : {e}"))
            t.log(f"ROLLBACK_FAILED : {e}", "error")
            raise InstallError(f"modification en échec ({cause}) et RETOUR ARRIÈRE ÉCHOUÉ ({e}). L'application peut être arrêtée. Vos données et l'ancien conteneur (« {ASIDE} ») n'ont pas été effacés. NEXUS réessaiera à son prochain démarrage.") from e

    def recover(self, t: Task) -> None:
        """Modification coupée par un arrêt : terminée si elle était enregistrée, annulée sinon."""
        for r in self.db.all("SELECT * FROM pending_ops WHERE kind='config'"):
            inst, op = r["install_id"], json.loads(r["data"])
            try:
                if op["done"]:
                    self._clean(t, inst)
                    continue
                op.pop("failed", None)
                self._back(t, inst, json.loads(self.inst.row(inst)["plan"]), op, InstallError("NEXUS s'est arrêté pendant la modification"))
            except (AgentError, RuntimeError, KeyError) as e:
                t.log(f"{inst} : {e}", "error")

    # --- écarts avec Docker ---------------------------------------------------------
    def gaps(self, plan: dict) -> list[dict]:
        out, home = [], self.home(plan["instance"])
        cont = {c["name"]: c for c in self.agent.get("/v1/containers")}
        for s in plan["services"]:
            c = cont.get(s["name"])
            if not c:
                out.append({"service": s["service"], "state": "missing", "changes": []})
            elif c["instance"] != plan["instance"]:
                out.append({"service": s["service"], "state": "foreign", "name": s["name"], "changes": []})
            else:
                real = {**plan, "services": [edition.real_spec(s, self.agent.get(f"/v1/containers/{quote(s['name'])}/spec"))]}
                l = [x for x in edition.changes({**plan, "services": [s]}, real, home) if x["action"] != "none"]
                if l:
                    out.append({"service": s["service"], "state": "changed", "changes": l})
        return out

    def drift(self, inst: str) -> dict:
        _, plan = self._plan(inst)
        return {"services": self.gaps(plan)}

    def claim(self, inst: str, service: str, confirm: str) -> dict:
        self._plan(inst)
        return self.agent.call("POST", f"/v1/apps/{quote(inst)}/claim", {"service": service, "confirm": confirm})

    def adopt(self, inst: str, user) -> dict:
        """Prend la configuration réelle de Docker comme nouvelle référence. Aucun conteneur n'est touché."""
        row, plan = self._plan(inst)
        gaps = self.gaps(plan)
        if any(g["state"] != "changed" for g in gaps):
            raise InstallError("un conteneur manque ou a été recréé hors de NEXUS : reprenez-le ou remettez la configuration de NEXUS")
        if not gaps:
            return {"changed": False}
        real = {**plan, "services": [edition.real_spec(s, self.agent.get(f"/v1/containers/{quote(s['name'])}/spec")) for s in plan["services"]]}
        new, custom = self._new(plan, edition.view(real, self.home(inst)), [real], allocate=False)
        d = self._judge(plan, new)
        if bad := [p["text"] for p in d.problems if p["level"] == "error" and p["code"].split(":")[0] in ("policy", "folder", "nested", "target", "source")]:
            raise InstallError("cette configuration ne peut pas être reprise, NEXUS ne pourrait pas la recréer : " + " ; ".join(bad))
        self._save(inst, row, new, None)
        self._history(inst, user, "adoption", True, d.changes, new["options"].get("custom") or custom)
        return {"changed": True}

    def realign(self, t: Task, inst: str, user) -> dict:
        """Recrée dans Docker la configuration connue de NEXUS, pour les seuls services qui s'en écartent."""
        _, plan = self._plan(inst)
        gaps = self.gaps(plan)
        if any(g["state"] == "foreign" for g in gaps):
            raise InstallError("un conteneur a été recréé hors de NEXUS : reprenez-le d'abord")
        if not gaps:
            return {"install": inst, "changed": False}
        t.secrets |= edition.secrets_of(plan["services"])
        d = self._judge(plan, copy.deepcopy(plan), {g["service"] for g in gaps})
        if bad := [p["text"] for p in d.problems if p["level"] == "error"]:
            raise InstallError("rien n'a été modifié : " + " ; ".join(bad))
        d.changes = [{**c, "before": c["after"], "after": c["before"]} for g in gaps for c in g["changes"]]
        return self._run(t, inst, d, backup=False, copy_data=[], user=user, kind="realignement")

    # --- interfaces web ---------------------------------------------------------------
    def _listen(self, name: str, cont: dict, fresh: bool = False) -> dict:
        c = cont.get(name)
        if not c or c["state"] != "running":
            return {"ports": [], "why": "arrêté"}
        at, r = self.seen.get(c["id"], (0, {}))
        if fresh or time.time() - at > 120:
            try:
                r = self.agent.call("GET", f"/v1/containers/{quote(name)}/scan", timeout=130)
            except AgentError as e:
                return {"ports": [], "why": str(e)}
            self.seen = {k: v for k, v in self.seen.items() if time.time() - v[0] < 600} | {c["id"]: (time.time(), r)}
        return r

    def web(self, inst: str) -> dict:
        """Interfaces web réellement servies, publiées ou non. Aucune liste d'applications : seulement ce que chaque conteneur montre."""
        _, plan = self._plan(inst)
        cont, used = {c["name"]: c for c in self.agent.get("/v1/containers")}, None
        main, out, why = edition.web_of(plan), [], {}
        for s in plan["services"]:
            n, r = s["service"], self._listen(s["name"], cont, True)
            if r["why"]:
                why[n] = r["why"]
            try:
                real = self.agent.get(f"/v1/containers/{quote(s['name'])}/spec")
                logs = self.agent.get(f"/v1/containers/{quote(s['name'])}/logs", tail=200)["logs"]
            except AgentError:
                real, logs = {"defaults": {"ports": [], "healthcheck": None}}, ""
            hints: dict[int, set[str]] = {}

            def hint(p, w, hints=hints):
                if 1 <= int(p) <= 65535:
                    hints.setdefault(int(p), set()).add(w)
            for p in real["defaults"]["ports"]:
                if p.endswith("/tcp"):
                    hint(p.split("/")[0], "image")
            for p in LISTEN_LOG.findall(logs):
                hint(p, "logs")
            for p in re.findall(r"--(?:port|listen|bind|addr\w*)[= ]\S*?(\d{2,5})\b", " ".join(real.get("command") or [])):
                hint(p, "command")
            hc = s.get("healthcheck") or real["defaults"]["healthcheck"]
            for p in re.findall(r"(?:localhost|127\.0\.0\.1|\[::1\]):(\d{2,5})", " ".join((hc or {}).get("test") or [])):
                hint(p, "healthcheck")
            if main and main["service"] == n:
                hint(main["port"], "catalog")
            seen = {x["port"]: x for x in r["ports"] if x["protocol"] == "tcp"}
            for port in sorted({*seen, *(hints if not r["ports"] else ())}):
                x = seen.get(port) or {"local": False, "http": None}
                pubs = [p for p in edition.ports_of(s) if p["container"] == port and p["protocol"] == "tcp"]
                if not x["http"] and not pubs and port in NON_WEB:
                    continue
                item = {"service": n, "port": port, "listening": port in seen, "local": x["local"], "http": x["http"], "published": pubs, "sources": sorted({*hints.get(port, ()), *(["listening"] if port in seen else [])}), "main": bool(main and main["service"] == n and main["port"] == port), "states": [], "reach": None}
                st = item["states"]
                if x["http"]:
                    st.append("detected")
                if port in seen:
                    st.append("port")
                if not pubs:
                    st.append("unpublished")
                    if used is None:
                        used, _ = self.guard.used_ports()
                    item["suggest"] = self.guard.free_port(port, "tcp", used, set())
                elif x["http"]:
                    item["reach"] = self.inst.probe({"scheme": x["http"]["scheme"], "port": pubs[0]["host"], "path": "/", "host_ip": pubs[0]["host_ip"] if pubs[0]["host_ip"] not in ("0.0.0.0", "::") else ""}, inst=inst)
                    if not item["reach"]["ok"]:
                        st.append("unreachable")
                    if item["reach"].get("inside") or (not item["reach"]["ok"] and self.guard.filtered()):
                        st.append("blocked")
                if x["local"]:
                    st.append("local")
                if x["http"] and x["http"]["auth"] == "unknown":
                    st.append("noauth")
                out.append(item)
        # Pages avant interfaces de programmation, puis ports web habituels.
        out.sort(key=lambda i: (not i["main"], not i["http"], "html" not in str((i["http"] or {}).get("type")), WEB_PORTS.index(i["port"]) if i["port"] in WEB_PORTS else 50, i["port"]))
        return {"items": out, "why": why, "web": main, "url": plan["url"], "at": time.time(), "conflicts": [c for c in self._conflicts(plan)]}

    def _conflicts(self, plan: dict) -> list[str]:
        used, _ = self.guard.used_ports(plan["instance"])
        return [f"{p['host']}/{p['protocol']} : {w['who']}" for s in plan["services"] for p in edition.ports_of(s) for w in used.get((p["host"], p["protocol"]), []) if edition.same_ip(w["ip"], p["host_ip"])]

    def test_link(self, inst: str, service: str, host: str, port: int) -> dict:
        self._plan(inst)
        return self.agent.call("POST", f"/v1/apps/{quote(inst)}/links", {"links": [{"source": service, "host": host, "port": port}]}, timeout=120)[0]

    def devices(self, inst: str) -> list[dict]:
        """Le périphérique demandé est-il visible dans le conteneur ? Cela ne prouve pas que l'application s'en sert."""
        _, plan = self._plan(inst)
        out = []
        for s in plan["services"]:
            for d in s.get("devices") or []:
                p = d.split(":")
                path = p[1] if len(p) > 1 and p[1].startswith("/") else p[0]
                try:
                    ok = self._call(s["name"], "stat", {"path": path})["exists"]
                except AgentError:
                    ok = False
                out.append({"service": s["service"], "device": path, "visible": ok})
        return out

    # --- conteneur externe adopté --------------------------------------------------------
    EXTERNAL = ("environment", "command", "entrypoint", "ports", "mounts", "networks", "dns", "dns_search", "extra_hosts", "user", "working_dir", "stop_timeout", *sorted(edition.LIVE))

    def _ext(self, name: str) -> tuple[dict, dict]:
        r = self.agent.get(f"/v1/containers/{quote(name)}/spec")
        s = {**r, "service": name, "grants": []}
        web = None
        return r, {"instance": "", "services": [s], "depends": {}, "ports": [], "mounts": [], "dirs": [], "shared": [], "volumes": [], "network": {"name": r["network"]} if r["network"] else {}, "options": {"paths": {}, "saved_paths": []}, "web": web, "url": ""}

    def ext_load(self, name: str) -> dict:
        _, plan = self._ext(name)
        cfg = edition.view(plan, "")
        return {"id": name, "name": name, "external": True, "config": cfg, "original": cfg, "compose": edition.to_compose(cfg, "", self.cfg.apps_root), "customized": False, "critical": False, "pending": None, "required": [], "home": "", "mounts": [],
                "history": self.history(f"externe:{name}"), **self.around()}

    def ext_text(self, name: str, config: dict) -> str:
        _, plan = self._ext(name)
        want = edition.specs_from(config, plan, [plan], self.cfg.apps_root)
        out, typed = edition.view({**plan, "services": want["services"]}, ""), config["services"][0]["environment"]
        out["services"][0]["environment"] = {k: typed.get(k, v) for k, v in out["services"][0]["environment"].items()}
        return edition.to_compose(out, "", self.cfg.apps_root)

    def ext_parse(self, name: str, text: str, env: dict[str, str]) -> dict:
        _, plan = self._ext(name)
        return edition.Reader(text, edition.view(plan, ""), "", self.cfg.apps_root, env).run()

    def ext_check(self, name: str, config: dict) -> dict:
        r, plan = self._ext(name)
        want = edition.specs_from(config, plan, [plan], self.cfg.apps_root)
        s = want["services"][0]
        for p in s["ports"]:
            if not p["host"]:
                self._allocate("", want)
        new = {**plan, "services": [s]}
        ch, problems = [c for c in edition.changes(plan, new, "") if c["field"] != "saved"], []

        def say(level, code, text, service="", field="", **more):
            problems.append({"level": level, "code": code, "text": text, "service": service, "field": field, **more})
        for c in ch:
            if c["field"] not in self.EXTERNAL:
                say("error", f"field:{c['field']}", "Ce réglage ne se change pas sur un conteneur qui n'a pas été installé par NEXUS.", name, c["field"])
        nets = {n["name"]: n for n in self.agent.get("/v1/networks")}
        have = {x["name"] for x in r["networks"]} | {r["network"]}
        for x in s["networks"]:
            if x["name"] not in nets:
                say("error", f"net:{x['name']}", f"Le réseau {x['name']} n'existe pas.", name, "networks")
            elif x["name"] not in have:
                say("confirm", f"net:{x['name']}", f"{name} pourra parler à tous les conteneurs du réseau {x['name']}, et eux à {name}.", name, "networks")
        used, _ = self.guard.used_ports()
        old = edition.ports_of(plan["services"][0])
        for p in edition.ports_of(s):
            who = [w for w in used.get((p["host"], p["protocol"]), []) if edition.same_ip(w["ip"], p["host_ip"]) and name not in w["who"].split()]
            if p not in old and who and not any(q["host"] == p["host"] and q["protocol"] == p["protocol"] for q in old):
                say("error", f"port:{p['host']}", f"Le port {p['host']}/{p['protocol']} est déjà utilisé par {who[0]['who']}.", name, "ports")
        if r["name"] and any(c["action"] != "none" for c in ch):
            c = next((k for k in self.agent.get("/v1/containers") if k["name"] == name), {})
            if c.get("manager"):
                say("confirm", "manager", f"Ce conteneur est géré par {c['manager']}. Cet outil peut annuler votre changement, ou ne plus reconnaître le conteneur.", name)
            if c.get("stack"):
                say("confirm", "stack", f"Il fait partie de la stack « {c['stack']} ». Son fichier Compose d'origine ne sera pas modifié : relancer la stack remettrait l'ancienne configuration.", name)
            say("confirm", "recreate", "Le conteneur sera recréé. L'ancien est gardé, arrêté, sous un autre nom : NEXUS ne l'efface jamais.", name)
            try:
                if lost := self.agent.get(f"/v1/containers/{quote(name)}/unsaved"):
                    say("confirm", "unsaved", f"Des fichiers écrits hors de tout volume ne suivront pas : {', '.join(lost[:6])}", name, "mounts")
                self.agent.call("POST", f"/v1/containers/{quote(name)}/edit", self._ext_body(name, s, True))
            except AgentError as e:
                say("error", "policy", str(e), name)
        d = Draft(plan, new, ch, problems)
        vb = edition.view(new, "")
        return {"ok": not any(p["level"] == "error" for p in problems), "changed": bool(ch), "fingerprint": d.fingerprint(), "changes": ch, "actions": {name: "recreate"} if ch else {}, "scope": "recreate" if ch else "none", "problems": problems, "config": vb,
                "before": edition.to_compose(edition.view(plan, ""), "", self.cfg.apps_root), "after": edition.to_compose(vb, "", self.cfg.apps_root), "url": "", "spec": s}

    def _ext_body(self, name: str, s: dict, dry: bool) -> dict:
        return {"confirm": name, "dry": dry, "grants": [], **{k: s.get(k) if k in ("environment", "command", "entrypoint", "ports", "mounts") else edition.value(s, k) for k in self.EXTERNAL}, "networks": [{**x, "foreign": True} for x in s["networks"]]}

    def ext_apply(self, t: Task, name: str, config: dict, *, fingerprint: str, accept: list[str], user) -> dict:
        c = self.ext_check(name, config)
        if bad := [p["text"] for p in c["problems"] if p["level"] == "error"]:
            raise InstallError("rien n'a été modifié : " + " ; ".join(bad))
        if fingerprint != c["fingerprint"]:
            raise InstallError("rien n'a été modifié : la situation a changé depuis l'aperçu que vous avez validé. Relancez l'aperçu")
        if left := [p["text"] for p in c["problems"] if p["level"] == "confirm" and p["code"] not in accept]:
            raise InstallError("rien n'a été modifié, il manque votre accord : " + " ; ".join(left))
        if not c["changed"]:
            return {"changed": False}
        t.secrets |= edition.secrets_of([c["spec"]])
        try:
            r = self.agent.call("POST", f"/v1/containers/{quote(name)}/edit", self._ext_body(name, c["spec"], False), timeout=300)
        except AgentError as e:
            self._history(f"externe:{name}", user, "modification", False, c["changes"], {}, t.mask(str(e)))
            raise
        self._history(f"externe:{name}", user, "modification", True, c["changes"], {}, f"ancien conteneur gardé : {r['backup']}")
        t.log(f"{name} recréé. L'ancien conteneur est gardé, arrêté : {r['backup']}")
        return {"changed": True, "kept": r["backup"]}


__all__ = ["MASK", "ComposeError", "Editeur"]
