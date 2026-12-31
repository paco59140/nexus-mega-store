"""Change le dossier d'une application déjà installée, sans jamais effacer l'ancien."""
import json
import re
import time
from urllib.parse import quote

from . import edition
from .agent import AgentError
from .installer import InstallError
from .models import Manifest
from .planner import nested
from .tasks import Task


def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


class Dossiers:
    def __init__(self, cfg, db, agent, installer, backups):
        self.cfg, self.db, self.agent, self.inst, self.backups = cfg, db, agent, installer, backups

    def home(self, inst: str) -> str:
        return f"{self.cfg.apps_root}/{inst}"

    def default(self, row: dict, key: str) -> str:
        m = Manifest.model_validate_json(row["manifest"])
        return next((f"{self.home(row['id'])}/{x.source}".rstrip("/") for s in m.services for x in s.mounts if x.kind == "app" and f"{s.name}:{x.target}" == key), "")

    def retarget(self, row: dict, key: str, path: str, keep: bool) -> tuple[str, str, dict]:
        """Nouveau plan : seul l'emplacement change. Les services qui partagent ce dossier suivent ensemble."""
        plan = json.loads(row["plan"])
        m = next((x for x in plan["mounts"] if x["key"] == key), None)
        if not m or m["type"] != "bind" or not m["customizable"]:
            raise InstallError("cet emplacement ne peut pas être changé")
        old, default = m["source"], self.default(row, key)
        new = path.strip().rstrip("/") or default
        if not re.fullmatch(r"/[^\0\r\n]{1,900}", new) or {"..", ".", ""} & set(new.split("/")[1:]):
            raise InstallError("indiquez un chemin complet du serveur, par exemple /volume3/projets")
        if new == old:
            raise InstallError("l'application utilise déjà ce dossier")
        if under(new, self.cfg.apps_root) and new != default:
            raise InstallError(f"dans le dossier de NEXUS, seul l'emplacement d'origine est possible : {default}")
        if keep and (under(new, old) or under(old, new)):
            raise InstallError("le nouveau dossier et l'ancien ne peuvent pas être l'un dans l'autre")
        if any(x["type"] == "bind" and x["source"] != old and under(old, x["source"]) for x in plan["mounts"]) or any(under(f"{self.home(row['id'])}/{f['path']}", old) for f in plan["files"]):
            raise InstallError("ce dossier est lié à un autre dossier de l'application : il ne peut pas être changé seul")
        o = plan["options"]
        saved = set(o.get("saved_paths") or [])
        for x in plan["mounts"]:
            if x["type"] == "bind" and under(x["source"], old):
                x["source"] = new + x["source"][len(old):]
                o["paths"].pop(x["key"], None)
                saved.discard(x["key"])
                if new != default:
                    o["paths"][x["key"]] = x["source"]
                    if keep:
                        saved.add(x["key"])
        o["saved_paths"] = sorted(saved)
        if n := nested(plan["mounts"]):
            raise InstallError(f"deux dossiers de l'application seraient l'un dans l'autre : {n[0]} et {n[1]}")
        for s in edition.all_specs(plan):
            for x in s["mounts"]:
                if x["type"] == "bind" and under(x["source"], old):
                    x["source"] = new + x["source"][len(old):]
        moved = [x for x in plan["mounts"] if x["type"] == "bind" and x["key"] in o["paths"] and under(x["source"], new)]
        plan["shared"] = [x for x in plan.get("shared") or [] if x["key"] not in {m["key"] for m in moved} and x["key"] in o["paths"]] + [{"path": x["source"], "service": x["service"], "key": x["key"], "read_only": x["read_only"], "personal": bool(x["user_path"])} for x in moved]
        plan["dirs"] = [d for d in plan["dirs"] if not under(d["path"], old)]
        edition.rebase(plan)
        return old, new, plan

    def check(self, inst: str, key: str, path: str, mode: str) -> dict:
        """Regarde sans rien modifier."""
        row = self.inst.row(inst)
        out = {"ok": False, "mode": mode, "default": self.default(row, key), "used_by": []}
        try:
            if row["status"] not in ("running", "stopped") or not self.inst.names(inst):
                raise InstallError("l'application doit être installée et en état de marche")
            if self.db.val("SELECT 1 FROM pending_ops WHERE install_id=?", (inst,)):
                raise InstallError("une opération inachevée doit d'abord être terminée pour cette application")
            old, new, _ = self.retarget(row, key, path, mode == "copy")
            out |= {"old": old, "new": new, "back": new == out["default"]}
            a = self.agent.call("POST", "/v1/folders/check", {"path": new, "instance": inst})
            if not a["ok"]:
                raise InstallError(a["error"])
            out["used_by"] = a["used_by"]
            d = self.agent.call("POST", f"/v1/apps/{quote(inst)}/folder/look", {"source": old, "target": new}, timeout=330)
            out |= d
            if mode == "copy":
                if not d["empty"] and not out["back"]:
                    raise InstallError("ce dossier contient déjà des fichiers : ajoutez un nom de sous-dossier, ou choisissez d'utiliser son contenu")
                if d["exists"] and d["writable"] is False and not out["back"]:
                    raise InstallError("l'application n'a pas le droit d'écrire dans ce dossier : ajoutez un nom de sous-dossier, NEXUS le créera avec les bons droits")
                if d["free"] < d["bytes"] + (1 << 30):
                    raise InstallError(f"place insuffisante : {d['bytes'] >> 20} Mio à copier, {d['free'] >> 20} Mio libres, 1 Gio de marge exigé")
            else:
                if not d["exists"]:
                    raise InstallError("ce dossier n'existe pas sur le serveur")
                if d["writable"] is False:
                    raise InstallError(f"l'application (compte {d['uid']}) n'a pas le droit d'écrire dans ce dossier : ouvrez-le à ce compte dans les réglages du serveur")
            return out | {"ok": True}
        except InstallError as e:
            return out | {"error": str(e)}
        except AgentError as e:
            if e.status == 503:
                raise
            return out | {"error": str(e)}

    def _recreate(self, t: Task, inst: str, plan: dict) -> None:
        for n in self.inst.names(inst):
            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
        self.inst.create_and_start(t, plan)

    def move(self, t: Task, inst: str, key: str, path: str, mode: str) -> dict:
        row = self.inst.row(inst)
        t.step(1, 5, "Contrôle du nouveau dossier")
        c = self.check(inst, key, path, mode)
        if not c["ok"]:
            raise InstallError(f"rien n'a été modifié : {c['error']}")
        before = json.loads(row["plan"])
        old, new, plan = self.retarget(row, key, path, mode == "copy")
        digests = json.loads(row["report"]).get("digests") or {}
        for p in (before, plan):  # la version de l'application ne doit pas changer en même temps que son dossier
            self.backups._pin(t, p, digests)
        states = [x["state"] for x in self.agent.get("/v1/containers") if x["instance"] == inst]
        run = "running" in states
        body = {"source": old, "target": new}
        self.backups._begin(inst, "move", **body, mode=mode, run=run)
        try:
            t.step(2, 5, "Arrêt de l'application")
            self.inst.stop_all(inst, t.log)
            t.step(3, 5, "Copie des données" if mode == "copy" else "Dossier existant : rien à copier")
            if mode == "copy":
                for ev in self.agent.copy_folder(inst, body):
                    t.check()
                    if ev.get("ok"):
                        t.log(f"{ev['files']} fichier(s) copiés et relus, identiques à l'original ({ev['bytes'] >> 10} Kio)" + (f", {ev['skipped']} fichier(s) spécial(aux) laissé(s)" if ev["skipped"] else ""))
                    elif ev["total"]:
                        t.progress(min(ev["done"] / ev["total"], 1), f"{ev['done'] >> 20} / {ev['total'] >> 20} Mio")
            t.step(4, 5, "Redémarrage avec le nouveau dossier")
            self._recreate(t, inst, plan)
            self.inst.check_health(t, plan)
            pr = self.inst.wait_probe(t, plan)
            if row["verified"] and not pr["ok"]:
                raise InstallError(f"l'interface ne répond plus avec ce dossier ({pr['error']})")
            if mode == "copy":  # avant l'enregistrement : une marque oubliée ferait passer ces données pour une copie à retirer
                self.agent.call("POST", f"/v1/apps/{quote(inst)}/folder/finish", body, timeout=330)
            t.check()
        except BaseException as e:
            self.inst.dump_logs(t, plan)
            self.back(t, inst, before, body, mode, run, e)
            raise InstallError(f"changement annulé, l'application utilise toujours {old} : {e}") from e
        t.step(5, 5, "Enregistrement")
        self.db.run("UPDATE installs SET plan=?,status='running',verified=?,updated=? WHERE id=?", (self.db.vault.seal(json.dumps(plan)), int(bool(pr["ok"])), time.time(), inst))
        self.backups._end(inst)
        if not run:
            self.inst.stop_all(inst, t.log)
            self.db.run("UPDATE installs SET status='stopped' WHERE id=?", (inst,))
        t.log(f"L'application utilise maintenant {new}. L'ancien dossier est gardé : {old}")
        return {"install": inst, "source": new, "kept": old}

    def back(self, t: Task, inst: str, plan: dict, body: dict, mode: str, run: bool, cause: BaseException) -> None:
        t.log(f"Retour à l'ancien dossier ({cause})", "warn")
        try:
            with t.shield():
                self._recreate(t, inst, plan)
                self.inst.check_health(t, plan)
                if not run:
                    self.inst.stop_all(inst, t.log)
                if mode == "copy":
                    try:
                        self.agent.call("POST", f"/v1/apps/{quote(inst)}/folder/undo", body, timeout=330)
                    except AgentError as e:
                        t.log(f"La copie inachevée reste dans {body['target']} ({e}). L'original est intact.", "warn")
                self.backups._end(inst)
        except Exception as e:
            self.db.run("INSERT OR REPLACE INTO pending_ops VALUES(?,'move',?,?)", (inst, json.dumps({**body, "mode": mode, "run": run, "failed": t.mask(str(e))[:500]}), time.time()))
            raise InstallError(f"changement en échec ({cause}) et redémarrage impossible avec l'ancien dossier ({e}). Vos données sont intactes dans {body['source']}. NEXUS réessaiera à son prochain démarrage.") from e

    def recover(self, t: Task) -> None:
        """Changement coupé par un arrêt : l'application repart avec le dossier enregistré, l'ancien."""
        for r in self.db.all("SELECT * FROM pending_ops WHERE kind='move'"):
            d, inst = json.loads(r["data"]), r["install_id"]
            try:
                plan = json.loads(self.inst.row(inst)["plan"])
                if any(x["source"] == d["target"] for x in plan["mounts"]):  # tout était enregistré, sauf la fin
                    self.backups._end(inst)
                    continue
                self.back(t, inst, plan, {k: d[k] for k in ("source", "target")}, d["mode"], d["run"], InstallError("NEXUS s'est arrêté pendant l'opération"))
            except (AgentError, RuntimeError, KeyError) as e:
                t.log(f"{inst} : {e}", "error")
