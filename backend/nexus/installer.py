"""NEXUS INSTALL ENGINE : transactions Docker avec journal et retour arrière."""
import json
import re
import time
from urllib.parse import quote

import httpx

from . import edition
from .agent import Agent, AgentError
from .catalog.service import Catalog
from .config import Config
from .db import DB
from .guard import Guard
from .models import Manifest
from .netsafe import FetchError, UnsafeURL
from .planner import Planner
from .registry import NotFound, remote_digest
from .tasks import Cancelled, Task

STEPS = 12


class InstallError(RuntimeError):
    pass


class Installer:
    def __init__(self, cfg: Config, db: DB, agent: Agent, guard: Guard, planner: Planner, catalog: Catalog):
        self.cfg, self.db, self.agent, self.guard, self.planner, self.catalog = cfg, db, agent, guard, planner, catalog
        self.lookup = remote_digest
        self.health_timeout, self.probe_timeout, self.settle, self.guard_timeout, self.sick = 240.0, 90.0, 6.0, 25.0, 30.0

    # --- journal -----------------------------------------------------------
    def _journal(self, inst: str, kind: str, name: str) -> None:
        with self.db.tx():
            r = json.loads(self.db.val("SELECT report FROM installs WHERE id=?", (inst,)) or "{}")
            r.setdefault("journal", []).append([kind, name])
            self.db.run("UPDATE installs SET report=? WHERE id=?", (json.dumps(r), inst))

    def _create(self, inst: str, kind: str, name: str, make):
        """L'intention est notée avant l'appel : une coupure entre les deux ne laisse aucune ressource oubliée."""
        self._journal(inst, kind, name)
        try:
            return make()
        except AgentError as e:
            if e.status == 409:  # existait déjà : ce n'est pas à cette opération de le retirer
                with self.db.tx():
                    r = json.loads(self.db.val("SELECT report FROM installs WHERE id=?", (inst,)))
                    r["journal"].remove([kind, name])
                    self.db.run("UPDATE installs SET report=? WHERE id=?", (json.dumps(r), inst))
            raise

    def _status(self, inst: str, status: str) -> None:
        self.db.run("UPDATE installs SET status=?,updated=? WHERE id=?", (status, time.time(), inst))

    def rollback(self, inst: str, log) -> list[str]:
        """Retire uniquement ce que la transaction a créé, dans l'ordre inverse."""
        row = self.db.one("SELECT report FROM installs WHERE id=?", (inst,))
        journal = json.loads(row["report"]).get("journal", []) if row else []
        left = []
        for kind, name in reversed(journal):
            try:
                if kind == "container":
                    self.agent.call("DELETE", f"/v1/containers/{quote(name)}")
                elif kind == "network":
                    self.agent.call("DELETE", f"/v1/networks/{quote(name)}")
                elif kind == "volume":
                    self.agent.call("DELETE", f"/v1/volumes/{quote(name)}")
                elif kind == "data":
                    self.agent.call("DELETE", f"/v1/apps/{inst}/data")
                log(f"Retiré : {kind} {name}")
            except AgentError as e:
                if e.status != 404:
                    left.append(f"{kind} {name}")
                    log(f"Non retiré : {kind} {name} ({e})", "warn")
        return left

    # --- briques communes --------------------------------------------------
    def pull(self, t: Task, images: list[str]) -> None:
        for n, image in enumerate(images):
            t.log(f"Téléchargement de {image}")
            layers: dict[str, tuple[int, int]] = {}
            for ev in self.agent.pull(image):
                t.check()
                d = ev.get("progressDetail") or {}
                if d.get("total") and ev.get("id"):
                    layers[ev["id"]] = (d.get("current", 0), d["total"])
                    cur, tot = sum(a for a, _ in layers.values()), sum(b for _, b in layers.values())
                    t.progress((n + cur / tot * 0.95) / len(images), f"Téléchargement de {image} : {cur >> 20} / {tot >> 20} Mio")
                elif str(ev.get("status", "")).startswith(("Status:", "Digest:")):
                    t.log(ev["status"])

    def prepare_dirs(self, t: Task, plan: dict, new: bool = False) -> None:
        inst, by_owner = plan["instance"], {}
        spec = {s["service"]: s for s in plan["services"]}

        def owner(s: dict) -> tuple[int, int]:
            u, _, g = s["user"].partition(":")
            if u.isdigit():
                return int(u), int(g) if g.isdigit() else int(u)
            if s["environment"].get("PUID", "").isdigit():
                return int(s["environment"]["PUID"]), int(s["environment"].get("PGID") or 0) if str(s["environment"].get("PGID") or 0).isdigit() else 0
            o = self.agent.call("POST", "/v1/images/owner", {"image": s["image"]})
            if o["uid"] is None:
                t.log(f"Utilisateur de l'image {s['image']} indéterminé : dossiers créés pour l'utilisateur 0", "warn")
            return o["uid"] or 0, o["gid"] or 0
        for d in plan["dirs"]:
            by_owner.setdefault(owner(spec[d["service"]]), []).append(d["path"])
        for d in plan.get("shared") or []:
            uid, gid = owner(spec[d["service"]])
            r = self.agent.call("POST", f"/v1/apps/{inst}/folder/ensure", {"target": d["path"], "uid": uid, "gid": gid, "write": not d["read_only"]}, timeout=330)
            t.log(f"Dossier choisi {'créé' if r['created'] else 'trouvé'} : {d['path']}")
            if new and r["empty"] and not d["personal"]:  # vide au départ : ce sont les données de l'application, donc sauvegardées
                plan["options"]["saved_paths"] = sorted({*plan["options"]["saved_paths"], d["key"]})
        for (uid, gid), dirs in by_owner.items():
            self.agent.call("POST", f"/v1/apps/{inst}/prepare", {"directories": sorted(set(dirs)), "files": [], "uid": uid, "gid": gid})
            t.log(f"{len(set(dirs))} dossier(s) prêt(s), propriétaire {uid}:{gid}")
        if plan["files"]:
            first = next(iter(by_owner), (0, 0))
            self.agent.call("POST", f"/v1/apps/{inst}/prepare", {"directories": [], "files": plan["files"], "uid": first[0], "gid": first[1]})
            t.log(f"{len(plan['files'])} fichier(s) de configuration écrit(s)")

    def _wait(self, t: Task, name: str, want: str, timeout: float, sick: float | None = None) -> None:
        """« sick » : durée acceptée en mauvaise santé, une fois les essais de Docker épuisés."""
        end, ill = time.monotonic() + timeout, 0.0
        while True:
            t.check()
            i = self.agent.get(f"/v1/containers/{quote(name)}")
            if want == "service_completed_successfully":
                if i["state"] == "exited":
                    if i["exit_code"] == 0:
                        return
                    raise InstallError(f"{name} s'est arrêté avec le code {i['exit_code']}")
            elif i["state"] in ("exited", "dead"):
                raise InstallError(f"{name} s'est arrêté avec le code {i['exit_code']}" + (" (mémoire insuffisante)" if i["oom_killed"] else ""))
            elif i["restart_count"] >= 3 and i["state"] in ("restarting", "running"):
                raise InstallError(f"{name} redémarre en boucle ({i['restart_count']} redémarrages, dernier code {i['exit_code']})" + (" : mémoire insuffisante" if i["oom_killed"] else ""))
            elif i["health"] in ("healthy", None) and i["state"] == "running":
                return
            ill = (ill or time.monotonic()) if i["health"] == "unhealthy" else 0.0
            if sick is not None and ill and time.monotonic() - ill >= sick:
                raise InstallError(f"le test de santé de {name} échoue" + (f" : {i['health_log'][-1][:300]}" if i["health_log"] else ""))
            if time.monotonic() > end:
                raise InstallError(f"{name} n'est pas prêt après {int(timeout)} s" + (f" : {i['health_log'][-1][:300]}" if i["health_log"] else ""))
            time.sleep(1)

    def create_and_start(self, t: Task, plan: dict, record=None, before_start=None) -> None:
        order = plan["services"]
        for s in order:
            t.check()
            def make(s=s):
                return self.agent.call("POST", "/v1/containers", s)
            r = record("container", s["name"], make) if record else make()
            for w in r["warnings"]:
                t.log(f"Docker : {w}", "warn")
            t.log(f"Conteneur créé : {s['name']}")
        if before_start:
            before_start(plan)
        self.open_network(t, plan)
        name = {s["service"]: s["name"] for s in order}
        for s in order:
            for dep, cond in plan["depends"].get(s["service"], {}).items():
                if dep in name and cond != "service_started":
                    t.log(f"Attente de {dep} ({'terminé' if 'completed' in cond else 'en bonne santé'})")
                    self._wait(t, name[dep], cond, self.health_timeout)
            t.check()
            self.agent.call("POST", f"/v1/containers/{quote(s['name'])}/start")
            t.log(f"Démarré : {s['name']}")

    # --- réseau ------------------------------------------------------------
    def open_network(self, t: Task, plan: dict) -> None:
        """Transmet les échanges nécessaires à l'agent, puis attend que le gardien les ait ouverts, avant tout démarrage."""
        old = {(f["source"], f["target"], f["port"]) for f in (plan.get("net") or {}).get("flows", [])}
        o = plan["options"]
        files = plan["files"]
        plan["net"] = self.planner.network(plan["services"], plan["depends"], files, o.get("internet") or "https", o.get("internet_ports") or [])
        for f in plan["net"]["flows"]:
            t.log(f"Échange {'prévu' if (f['source'], f['target'], f['port']) in old else 'précisé après téléchargement'} : {f['source']} vers {f['target']}, port {f['port']}/{f['protocol']} ({f['why']} ; {f['proof']})")
        seq = self.send_flows(plan)
        if seq is None:
            return
        fw = self.guard.firewall()
        if not fw["active"]:
            if self.guard.filtered():
                t.log("Le gardien du pare-feu n'est pas actif et ce serveur filtre le trafic : les échanges peuvent être bloqués", "warn")
            return
        end = time.monotonic() + self.guard_timeout
        while fw["applied"] < seq and time.monotonic() < end:
            t.check()
            time.sleep(0.5)
            fw = self.guard.firewall()
        t.log("Pare-feu : règles de l'application en place" if fw["applied"] >= seq else "Le gardien du pare-feu n'a pas encore confirmé les règles ; il réessaiera dans la minute", "info" if fw["applied"] >= seq else "warn")

    def send_flows(self, plan: dict) -> int | None:
        net = plan["net"]
        body = {"flows": [{k: f[k] for k in ("source", "target", "protocol", "port")} for f in net["flows"]], "egress": net["egress"]}
        try:
            return self.agent.call("PUT", f"/v1/apps/{plan['instance']}/flows", body)["seq"]
        except AgentError as e:
            if e.status == 404:
                return None
            raise

    def sync_network(self, log=print) -> None:
        """Au démarrage : les applications installées par la V1.0.0 reçoivent à leur tour un plan réseau."""
        known = {a["instance"] for a in self.guard.firewall().get("apps", [])}
        have = {c["instance"] for c in self.agent.get("/v1/containers")}
        for r in self.db.all("SELECT id,plan FROM installs WHERE status IN('running','stopped')"):
            plan = json.loads(r["plan"])
            if r["id"] not in have or (plan.get("net") and r["id"] in known):
                continue
            plan["net"] = self.planner.network(plan["services"], plan["depends"], plan["files"], plan["options"].get("internet") or "https", plan["options"].get("internet_ports") or [])
            self.send_flows(plan)
            self.db.run("UPDATE installs SET plan=? WHERE id=?", (self.db.vault.seal(json.dumps(plan)), r["id"]))
            log(f"{r['id']} : {len(plan['net']['flows'])} échange(s) interne(s) déclaré(s) au gardien du pare-feu")

    def test_network(self, t: Task, plan: dict) -> list[dict]:
        """Contrôle après installation : chaque échange prévu est réellement essayé depuis le conteneur source."""
        links = [{"source": f["source"], "host": f["target"], "port": f["port"]} for f in plan["net"]["flows"] if f["protocol"] == "tcp"][:60]
        if not links:
            return []
        try:
            res = self.agent.call("POST", f"/v1/apps/{plan['instance']}/links", {"links": links}, timeout=300)
        except AgentError as e:
            t.log(f"Échanges internes non testés : {e}", "warn")
            return []
        for r in res:
            t.log(f"{r['source']} vers {r['host']}:{r['port']} : {r['result']}", "info" if r["result"] == "ok" else "warn")
        return res

    def check_health(self, t: Task, plan: dict, sick: float | None = None) -> None:
        jobs = {d for deps in plan["depends"].values() for d, c in deps.items() if c == "service_completed_successfully"}
        counts = {}
        for s in plan["services"]:
            if s["service"] in jobs:
                continue
            i = self.agent.get(f"/v1/containers/{quote(s['name'])}")
            if i["state"] == "exited" and i["exit_code"] == 0 and s["restart"] in ("no", "on-failure"):
                continue
            self._wait(t, s["name"], "service_healthy", self.health_timeout, sick)
            counts[s["name"]] = self.agent.get(f"/v1/containers/{quote(s['name'])}")["restart_count"]
        end = time.monotonic() + self.settle
        while time.monotonic() < end:
            t.check()
            time.sleep(0.5)
        for n, c in counts.items():
            i = self.agent.get(f"/v1/containers/{quote(n)}")
            if i["state"] != "running" or i["restart_count"] > c or i["health"] == "unhealthy":
                raise InstallError(f"{n} ne reste pas démarré (état {i['state']}, {i['restart_count']} redémarrage(s))")
            t.log(f"{n} : stable" + (", test de santé réussi" if i["health"] == "healthy" else ""))

    def probe(self, web: dict | None, timeout: float = 4, inst: str = "") -> dict:
        """Test HTTP réel sur le port publié, sinon depuis l'intérieur de l'application si un pare-feu coupe ce chemin."""
        if not web:
            return {"ok": None, "error": "aucune interface web"}
        err, own = "aucune adresse à tester", web.get("host_ip") or ""
        alone = own.startswith("127.") or own == "::1"  # port réservé au serveur lui-même : NEXUS ne peut le voir que de l'intérieur
        for host in () if alone else (f"[{own}]" if ":" in own else own,) if own else dict.fromkeys(h for h in (self.cfg.app_bind_ip if self.cfg.app_bind_ip not in ("", "0.0.0.0") else "", self.cfg.host_ip, "host.docker.internal") if h):
            start = time.monotonic()
            try:
                with httpx.Client(verify=False, timeout=timeout, trust_env=False) as c, c.stream("GET", f"{web['scheme']}://{host}:{web['port']}{web['path']}") as r:  # noqa: S501 - certificats auto-signés des applications locales
                    return {"ok": r.status_code < 500, "status": r.status_code, "ms": round((time.monotonic() - start) * 1000, 1), "error": "" if r.status_code < 500 else f"HTTP {r.status_code}"}
            except httpx.RemoteProtocolError:
                return {"ok": None, "error": "le port répond, mais pas en HTTP : ce service n'a pas de page web"}
            except (httpx.HTTPError, OSError, UnicodeError) as e:
                err = f"{type(e).__name__} : {e}"[:200]
        if inst and (alone or err.startswith("ConnectTimeout")):
            try:
                r = self.agent.call("POST", f"/v1/apps/{quote(inst)}/probe", {k: web[k] for k in ("scheme", "port", "path")}, timeout=40)
                if r["status"]:
                    return {"ok": r["status"] < 500, "status": r["status"], "ms": r["ms"], "error": "" if r["status"] < 500 else f"HTTP {r['status']}", ("local" if alone else "inside"): True}
            except AgentError as e:
                err += f" ; {e}"[:200]
        return {"ok": False, "status": None, "ms": None, "error": err}

    def wait_probe(self, t: Task, plan: dict) -> dict:
        if not plan["web"]:
            return self.probe(None)
        end, mute = time.monotonic() + self.probe_timeout, 0
        while True:
            t.check()
            r = self.probe(plan["web"], inst=plan["instance"])
            mute = mute + 1 if r["ok"] is None else 0
            if r["ok"] or mute > 4 or time.monotonic() > end:
                return r
            time.sleep(2)

    def dump_logs(self, t: Task, plan: dict) -> None:
        for s in plan["services"]:
            try:
                out = self.agent.get(f"/v1/containers/{quote(s['name'])}/logs", tail=25)["logs"].strip()
                if out:
                    t.log(f"Derniers journaux de {s['name']} :\n{out[-3000:]}", "warn")
            except AgentError:
                pass

    @staticmethod
    def hide(t: Task, m: Manifest, values: dict[str, str]) -> None:
        t.secrets |= {values[v.name] for v in m.variables if v.type in ("secret", "password") and values.get(v.name)}

    # --- installation ------------------------------------------------------
    def install(self, t: Task, m: Manifest, opts: dict, *, template: dict | None, fingerprint: str | None, before_start=None) -> dict:
        started = time.time()
        t.step(1, STEPS, "Vérification de la provenance et du modèle")
        t.log(f"Source : {template['source_id']} (empreinte {template['hash'][:16]})" if template else "Modèle importé par l'utilisateur")
        t.step(2, STEPS, "Analyse des conflits et des autorisations")
        plan, values = self.planner.build(m, opts)
        self.hide(t, m, values)
        for c in plan["checks"]:
            if c["level"] != "ok":
                t.log(c["text"], "error" if c["level"] == "error" else "warn" if c["level"] == "warn" else "info")
        if not plan["ok"]:
            raise InstallError("installation refusée : " + " ; ".join(c["text"] for c in plan["checks"] if c["level"] == "error"))
        if fingerprint and plan["fingerprint"] != fingerprint:
            raise InstallError("la situation du serveur a changé depuis le plan que vous avez validé ; relancez la vérification")
        for i in plan["images"]:
            if not i["present"]:
                try:
                    self.lookup(i["image"])
                except NotFound as e:
                    raise InstallError(f"{e}. Rien n'a été créé.") from e
                except (FetchError, UnsafeURL, ValueError) as e:
                    t.log(f"{i['image']} : registre non vérifié à l'avance ({e})", "warn")
        free = self.agent.get("/v1/host")["resources"].get("disk_free")
        if free is not None and free < 1 << 30 and not all(i["present"] for i in plan["images"]):
            raise InstallError(f"espace disque insuffisant : {free >> 20} Mio libres. Rien n'a été téléchargé.")
        inst = plan["instance"]
        self.guard.reserve(inst, [(p["host"], p["protocol"]) for p in plan["ports"] if p["host"]])
        self.db.run("""INSERT INTO installs(id,app_id,template_id,name,manifest,plan,secrets,status,created,updated) VALUES(?,?,?,?,?,?,?,'installing',?,?)
            ON CONFLICT(id) DO UPDATE SET app_id=excluded.app_id,template_id=excluded.template_id,name=excluded.name,manifest=excluded.manifest,plan=excluded.plan,secrets=excluded.secrets,status='installing',updated=excluded.updated,report='{}',verified=0""",
                    (inst, template and template["app_id"], template and template["id"], plan["name"], m.model_dump_json(), self.db.vault.seal(json.dumps(plan)), self.db.vault.seal(json.dumps(values)), started, started))
        was_reuse = plan["reuse_data"]

        def rec(kind, name):
            self._journal(inst, kind, name)
        try:
            t.step(3, STEPS, "Téléchargement des images")
            self.pull(t, [i["image"] for i in plan["images"]])
            self.cover(t, plan)
            t.step(4, STEPS, "Création du réseau")
            if plan["network"]:
                self._create(inst, "network", plan["network"]["name"], lambda: self.agent.call("POST", "/v1/networks", {"instance": inst, **plan["network"]}))
                t.log(f"Réseau {plan['network']['name']} ({plan['network']['subnet']})")
            t.step(5, STEPS, "Création des volumes et des dossiers")
            empty = self.agent.get(f"/v1/apps/{inst}/data")["empty"]
            for v in plan["volumes"]:
                try:
                    self._create(inst, "volume", v, lambda v=v: self.agent.call("POST", "/v1/volumes", {"instance": inst, "name": v}))
                except AgentError as e:
                    if e.status != 409 or not was_reuse:
                        raise
                    t.log(f"Volume existant réutilisé : {v}")
            if empty and (plan["dirs"] or plan["files"]):
                rec("data", inst)
            self.prepare_dirs(t, plan, True)
            t.step(6, STEPS, "Création et démarrage des conteneurs")
            self.create_and_start(t, plan, lambda kind, name, make: self._create(inst, kind, name, make), before_start)
            t.step(7, STEPS, "Vérification de l'état de santé")
            self.check_health(t, plan)
            t.step(8, STEPS, "Test du service")
            pr = self.wait_probe(t, plan)
            t.log(f"Réponse HTTP {pr['status']} en {pr['ms']} ms" + (", testée dans l'application car le pare-feu du serveur coupe le trafic entre conteneurs" if pr.get("inside") else "") if pr["ok"] else f"Test HTTP non concluant : {pr['error']}", "info" if pr["ok"] else "warn")
            links = self.test_network(t, plan)
            t.check()
        except BaseException as e:
            if not isinstance(e, Cancelled):
                self.dump_logs(t, plan)
            t.log("Retour arrière : suppression des seules ressources créées par cette opération", "warn")
            with t.shield():
                left = self.rollback(inst, t.log)
            if left:
                self.db.run("UPDATE installs SET status='installing' WHERE id=?", (inst,))  # le journal reste : nouvel essai par recover()
            elif was_reuse:
                self._status(inst, "removed")
            else:
                self.db.run("DELETE FROM installs WHERE id=?", (inst,))
            if left:
                raise InstallError(f"{e} — nettoyage inachevé, repris automatiquement : {', '.join(left)}") from e
            raise
        finally:
            self.guard.release(inst)
        t.step(9, STEPS, "Enregistrement")
        level = "verified" if pr["ok"] else "tested"
        digests = self.digests(plan)
        report = {"journal": [], "seconds": round(time.time() - started, 1), "level": level, "probe": pr, "links": links, "url": plan["url"], "digests": digests, "images": [s["image"] for s in plan["services"]], "source": template["source_id"] if template else "import"}
        self.db.run("UPDATE installs SET status='running',verified=?,report=?,plan=?,updated=? WHERE id=?", (int(bool(pr["ok"])), json.dumps(report), self.db.vault.seal(json.dumps(plan)), time.time(), inst))
        t.step(10, STEPS, "Mise à jour de l'état du catalogue")
        if template:
            self.catalog.record_test(template["hash"], template["app_id"], level, f"HTTP {pr['status']}" if pr["ok"] else "conteneurs stables", host="ugreen" if "ugreen" in str(self.agent.get("/v1/info").get("vendor", "")).lower() else "docker")
        t.step(11, STEPS, "Rapport final")
        t.log(f"« {plan['name']} » est installé en {report['seconds']} s." + (f" Adresse : {plan['url']}" if plan["url"] else ""))
        t.step(12, STEPS, "Installation terminée" if pr["ok"] or not plan["web"] else "Installée ; l'interface n'a pas répondu au test")
        return {"install": inst, **{k: report[k] for k in ("url", "level", "seconds", "probe")}}

    def cover(self, t: Task, plan: dict) -> None:
        """Dossiers que l'image déclare persistants et que le modèle oublie.

        Docker leur donnerait un volume anonyme : absent des sauvegardes et perdu à la mise à jour suivante.
        """
        for s in plan["services"]:
            for v in self.agent.call("POST", "/v1/images/info", {"image": s["image"]})["volumes"]:
                v = "/" + v.strip("/")
                if v == "/" or any(v == m["target"].rstrip("/") or v.startswith(m["target"].rstrip("/") + "/") for m in s["mounts"]):
                    continue
                name = f"nexus-{plan['instance']}-auto-{s['service']}-{re.sub(r'[^A-Za-z0-9_.-]+', '-', v.strip('/'))}"[:128]
                for x in edition.all_specs(plan):
                    if x["service"] == s["service"]:
                        x["mounts"].append({"type": "volume", "source": name, "target": v, "read_only": False})
                plan["mounts"].append({"key": f"{s['service']}:{v}", "service": s["service"], "type": "volume", "source": name, "target": v, "read_only": False, "user_path": False, "customizable": False})
                plan["volumes"].append(name)
                t.log(f"{s['service']} : {v} est déclaré persistant par l'image mais absent du modèle ; il est gardé dans un volume, donc sauvegardé")
        edition.rebase(plan)

    def digests(self, plan: dict) -> dict[str, str]:
        out = {}
        for s in plan["services"]:
            try:
                d = self.agent.call("POST", "/v1/images/info", {"image": s["image"]})["digests"]
                out[s["image"]] = d[0].split("@")[-1] if d else ""
            except AgentError:
                out[s["image"]] = ""
        return out

    # --- cycle de vie ------------------------------------------------------
    def row(self, inst: str) -> dict:
        r = self.db.one("SELECT * FROM installs WHERE id=?", (inst,))
        if not r:
            raise KeyError("installation introuvable")
        return r

    def names(self, inst: str) -> list[str]:
        return [c["name"] for c in self.agent.get("/v1/containers") if c["instance"] == inst]

    def stop_all(self, inst: str, log=lambda *a: None) -> None:
        plan = json.loads(self.row(inst)["plan"])
        have = set(self.names(inst))
        for s in reversed(plan["services"]):
            if s["name"] in have:
                self.agent.call("POST", f"/v1/containers/{quote(s['name'])}/stop")
                log(f"Arrêté : {s['name']}")

    def start_all(self, t: Task, inst: str) -> None:
        plan = json.loads(self.row(inst)["plan"])
        for s in plan["services"]:
            for dep, cond in plan["depends"].get(s["service"], {}).items():
                if cond == "service_healthy":
                    self._wait(t, f"nexus-{inst}-{dep}", cond, self.health_timeout)
            self.agent.call("POST", f"/v1/containers/{quote(s['name'])}/start")
            t.log(f"Démarré : {s['name']}")

    def control(self, t: Task, inst: str, action: str) -> dict:
        plan = json.loads(self.row(inst)["plan"])
        if action in ("stop", "restart"):
            self.stop_all(inst, t.log)
            self._status(inst, "stopped")
        if action in ("start", "restart"):
            self.start_all(t, inst)
            self.check_health(t, plan)
            self._status(inst, "running")
        return {"install": inst}

    def uninstall(self, t: Task, inst: str, delete_data: bool) -> dict:
        plan = json.loads(self.row(inst)["plan"])
        t.step(1, 3, "Suppression des conteneurs")
        for n in self.names(inst):
            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
            t.log(f"Conteneur supprimé : {n}")
        t.step(2, 3, "Suppression du réseau")
        if plan["network"]:
            try:
                self.agent.call("DELETE", f"/v1/networks/{quote(plan['network']['name'])}")
            except AgentError as e:
                if e.status != 404:
                    raise
        for n in plan.get("networks") or []:  # réseaux créés depuis l'éditeur ; un autre conteneur peut encore y être relié
            try:
                self.agent.call("DELETE", f"/v1/networks/{quote(n['name'])}")
            except AgentError as e:
                if e.status != 404:
                    t.log(f"Réseau conservé : {n['name']} ({e})", "warn")
        self.db.run("DELETE FROM pending_ops WHERE install_id=? AND kind='config'", (inst,))
        t.step(3, 3, "Suppression des données" if delete_data else "Données conservées")
        if delete_data:
            for v in self.agent.get("/v1/volumes"):
                if v["managed"] and v["instance"] == inst:
                    self.agent.call("DELETE", f"/v1/volumes/{quote(v['name'])}")
                    t.log(f"Volume supprimé : {v['name']}")
            self.agent.call("DELETE", f"/v1/apps/{inst}/data")
            for p in sorted(set(plan["options"]["paths"].values())):
                t.log(f"Dossier choisi par vous, conservé : {p}")
            self.db.run("DELETE FROM installs WHERE id=?", (inst,))
            self.db.run("DELETE FROM config_history WHERE install_id=?", (inst,))
        else:
            self._status(inst, "removed")
            t.log(f"Données conservées : {self.cfg.apps_root}/{inst} et {len(plan['volumes'])} volume(s)")
        self.db.run("DELETE FROM schedules WHERE target=?", (inst,))
        return {"install": inst, "data_kept": not delete_data}

    def recover(self, log=print) -> None:
        """Au démarrage, puis régulièrement : termine proprement les installations interrompues."""
        for r in self.db.all("SELECT id,plan FROM installs WHERE status='installing'"):
            log(f"Installation interrompue, retour arrière : {r['id']}")
            if not self.rollback(r["id"], lambda *a: log(a[0])):
                if json.loads(r["plan"])["reuse_data"]:
                    self._status(r["id"], "removed")
                else:
                    self.db.run("DELETE FROM installs WHERE id=?", (r["id"],))

    def list(self) -> list[dict]:
        cont = {}
        for c in self.agent.get("/v1/containers"):
            if c["instance"]:
                cont.setdefault(c["instance"], []).append(c)
        out = []
        for r in self.db.all("SELECT i.*,u.available,a.logo<>'' has_logo,a.category FROM installs i LEFT JOIN updates u ON u.install_id=i.id LEFT JOIN apps a ON a.id=i.app_id ORDER BY i.name"):
            plan, rep, cs = json.loads(r["plan"]), json.loads(r["report"]), cont.get(r["id"], [])
            run = sum(c["state"] == "running" for c in cs)
            status = r["status"]
            if status in ("running", "stopped"):
                status = "missing" if not cs else "running" if run == len(cs) else "stopped" if not run else "partial"
            out.append({"id": r["id"], "app_id": r["app_id"], "name": r["name"], "status": status, "created": r["created"], "updated": r["updated"], "verified": bool(r["verified"]), "critical": bool(r["critical"]), "auto_update": bool(r["auto_update"]), "url": plan["url"], "has_logo": bool(r["has_logo"]), "category": r["category"],
                        "ports": [p for p in plan["ports"] if p["host"]], "containers": [{"name": c["name"], "service": c["service"], "image": c["image"], "state": c["state"], "status": c["status"]} for c in cs], "update_available": bool(r["available"]), "risk": plan["risk"]["level"], "report": {k: v for k, v in rep.items() if k != "journal"}})
        return out


def compose_export(plan: dict) -> str:
    """Fichier Compose équivalent, secrets remplacés par des variables."""
    import yaml
    sec = re.compile(r"pass|secret|token|key|seed|salt|://[^/]*:[^/]*@", re.I)
    svcs = {}
    for s in plan["services"]:
        d = {"image": s["image"], "container_name": s["name"], "restart": s["restart"]}
        for k in ("command", "entrypoint", "user", "working_dir", "hostname", "privileged", "cap_add", "cap_drop", "devices", "security_opt", "sysctls", "extra_hosts", "init", "read_only", "tty", "stdin_open", "network_mode", "shm_size"):
            if s.get(k):
                d[k] = s[k]
        if s["environment"]:
            d["environment"] = {k: ("${" + re.sub(r"\W", "_", k) + "}" if v and (sec.search(k) or sec.search(v)) else v.replace("$", "$$")) for k, v in s["environment"].items()}
        if s["ports"]:
            d["ports"] = [f"{p['host_ip'] + ':' if p['host_ip'] else ''}{p['host']}:{p['container']}/{p['protocol']}" for p in s["ports"]]
        if s["mounts"]:
            d["volumes"] = [f"{m['source']}:{m['target']}{':ro' if m.get('read_only') else ''}" for m in s["mounts"] if m["type"] != "tmpfs"]
        if s["healthcheck"]:
            h = s["healthcheck"]
            d["healthcheck"] = {"test": [x.replace("$", "$$") for x in h["test"]], "interval": f"{h['interval']:g}s", "timeout": f"{h['timeout']:g}s", "retries": h["retries"], "start_period": f"{h['start_period']:g}s"}
        dep = plan["depends"].get(s["service"])
        if dep:
            d["depends_on"] = {k: {"condition": v} for k, v in dep.items()}
        svcs[s["service"]] = d
    out = {"name": f"nexus-{plan['instance']}", "services": svcs}
    if plan["volumes"]:
        out["volumes"] = {v: {"external": True} for v in plan["volumes"]}
    return yaml.safe_dump(out, sort_keys=False, allow_unicode=True)
