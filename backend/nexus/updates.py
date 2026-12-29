"""NEXUS UPDATE ENGINE : détection, sauvegarde, remplacement, retour arrière."""
import json
import re
import time
from urllib.parse import quote

from .agent import AgentError
from .backup import Backups
from .catalog.service import Catalog, main_service
from .db import DB
from .installer import InstallError, Installer
from .models import Manifest
from .netsafe import FetchError, UnsafeURL
from .planner import Planner
from .registry import remote_digest
from .tasks import Task

DB_IMAGE = r"postgres|mysql|mariadb|mongo|pgvector|timescale|couchdb|influxdb|clickhouse"


def changes(a: Manifest, b: Manifest) -> list[str]:
    """Différences lisibles entre deux versions d'un modèle."""
    out = []
    if a.version and b.version and a.version != b.version:
        out.append(f"Version {a.version} → {b.version}")
    new = {s.name: s for s in b.services}
    for s in a.services:
        n = new.get(s.name)
        if not n:
            continue
        for label, x, y in (("Variables", set(s.environment), set(n.environment)), ("Ports", {str(p.container) for p in s.ports}, {str(p.container) for p in n.ports}), ("Droits", {*s.cap_add, *s.devices}, {*n.cap_add, *n.devices})):
            if y - x:
                out.append(f"{s.name} : {label.lower()} ajoutés : {', '.join(sorted(y - x)[:8])}")
            if x - y:
                out.append(f"{s.name} : {label.lower()} retirés : {', '.join(sorted(x - y)[:8])}")
        if n.privileged and not s.privileged:
            out.append(f"{s.name} : la nouvelle version demande le mode privilégié")
    old_vars = {v.name for v in a.variables}
    ask = [v.label or v.name for v in b.variables if v.required and v.name not in old_vars and not v.default and v.type != "secret"]
    if ask:
        out.append("Nouveaux réglages obligatoires : " + ", ".join(ask))
    return out


# Dossiers de travail : leur perte au remplacement du conteneur est normale.
SCRATCH = re.compile(r"/(tmp|run|var/(run|tmp|log|cache)|var/lib/nginx)(/|$)")


class Updates:
    def __init__(self, db: DB, inst: Installer, planner: Planner, backups: Backups, catalog: Catalog):
        self.db, self.inst, self.planner, self.backups, self.catalog = db, inst, planner, backups, catalog

    def candidate(self, row: dict) -> tuple[Manifest, dict | None]:
        """Modèle actuel de la même source, sinon le modèle installé."""
        t = self.db.one("SELECT id,app_id,hash,source_id,state FROM templates WHERE id=?", (row["template_id"],)) if row["template_id"] else None
        if t:
            m, _ = self.catalog.template(t["id"])
            if not m.missing:
                return m, t
        return Manifest.model_validate_json(row["manifest"]), None

    def check(self, inst: str) -> dict:
        row = self.inst.row(inst)
        cur = Manifest.model_validate_json(row["manifest"])
        new, tpl = self.candidate(row)
        old_img, new_img = {s.name: s.image for s in cur.services}, {s.name: s.image for s in new.services}
        digests = json.loads(row["report"]).get("digests", {})
        images, notes = [], []
        for n, img in new_img.items():
            before = old_img.get(n)
            item = {"service": n, "from": before, "to": img, "changed": before != img, "digest_changed": False, "error": ""}
            try:
                d = remote_digest(img)
                item["digest_changed"] = before == img and bool(d and digests.get(img)) and d != digests[img]
            except (FetchError, UnsafeURL, ValueError) as e:
                item["error"] = str(e)[:200]
            images.append(item)
        for n in old_img.keys() - new_img.keys():
            notes.append(f"Le service « {n} » n'existe plus dans le nouveau modèle.")
        for n in new_img.keys() - old_img.keys():
            notes.append(f"Nouveau service « {n} ».")
        old_t = {(s.name, x.target) for s in cur.services for x in s.mounts}
        lost = old_t - {(s.name, x.target) for s in new.services for x in s.mounts}
        if lost:
            notes.append("Emplacements de données modifiés : " + ", ".join(f"{a}:{b}" for a, b in sorted(lost)))
        for s in cur.services:
            x = re.search(r"(postgres|mysql|mariadb|mongo)[^:]*:(\d+)", s.image)
            y = re.search(r"(postgres|mysql|mariadb|mongo)[^:]*:(\d+)", new_img.get(s.name, ""))
            if x and y and x[2] != y[2]:
                notes.append(f"Changement de version majeure de {x[1]} ({x[2]} → {y[2]}) : une migration manuelle des données est nécessaire.")
        data = any(x.kind != "tmpfs" for s in cur.services for x in s.mounts)
        limits = ["Le retour arrière remet la sauvegarde faite juste avant la mise à jour : ce qui sera enregistré ensuite dans la nouvelle version serait perdu."] if data else []
        if any(re.search(DB_IMAGE, i) for i in new_img.values()):
            limits.append("Cette application utilise une base de données. La nouvelle version peut en modifier la structure sans retour possible : seule la sauvegarde permet alors de revenir.")
        loose = [f"{c['service']}:{x['target']}" for c in self.inst.agent.get("/v1/containers") if c["instance"] == inst for x in c["mounts"] if x["type"] == "volume" and re.fullmatch("[0-9a-f]{64}", x["name"]) and not SCRATCH.match(x["target"])]
        if loose:
            notes.append("Dossiers créés par une ancienne version de NEXUS hors des sauvegardes, qui seraient vides après la mise à jour : " + ", ".join(sorted(loose)) + ". Copiez leur contenu avant de continuer.")
        ms = main_service(new)
        detail = {"images": images, "notes": notes, "changes": changes(cur, new), "limits": limits, "vulnerabilities": self.vulns(old_img, new_img), "blocking": bool(lost) or bool(loose) or any("migration manuelle" in n for n in notes), "version": new.version or (ms.image.rpartition(":")[2] if ms else ""), "current_version": cur.version, "template_url": new.template_url, "repository": new.repository}
        avail = any(i["changed"] or i["digest_changed"] for i in images)
        self.db.run("INSERT OR REPLACE INTO updates VALUES(?,?,?,?)", (inst, time.time(), int(avail), json.dumps(detail)))
        return {"available": avail, **detail}

    def vulns(self, old: dict, new: dict) -> list[dict]:
        """Derniers résultats connus de Trivy, avant et après. Une image jamais analysée est annoncée comme telle."""
        def last(img):
            r = self.db.one("SELECT at,result FROM scans WHERE image=?", (img,)) if img else None
            return {"at": r["at"], "counts": json.loads(r["result"])["counts"]} if r else None
        return [{"service": n, "before": last(old.get(n)), "after": last(i) if i != old.get(n) else None, "image": i} for n, i in new.items()]

    def simulate(self, inst: str) -> dict:
        """Comparaison et plan complet, sans rien modifier."""
        row, info = self.inst.row(inst), self.check(inst)
        m, _ = self.candidate(row)
        plan, _ = self.planner.build(m, self.options(row), current=row)
        return {**info, "critical": bool(row["critical"]), "plan": Planner.public(plan), "ok": plan["ok"] and not info["blocking"],
                "steps": ["Télécharger les nouvelles images", "Arrêter l'application et sauvegarder ses données", "Créer les nouveaux conteneurs à côté des anciens", "Contrôler la santé et la réponse du service", "Retirer les anciens conteneurs, ou tout remettre si un contrôle échoue"]}

    @staticmethod
    def options(row: dict) -> dict:
        o = json.loads(row["plan"])["options"]
        return {"instance": row["id"], "name": row["name"], **o, "values": json.loads(row["secrets"])}

    def rollback(self, t: Task, inst: str) -> dict:
        """Retour volontaire à la version d'avant la dernière mise à jour, avec ses données."""
        h = self.db.one("SELECT * FROM update_history WHERE install_id=? AND result='réussie' ORDER BY id DESC LIMIT 1", (inst,))
        if not h or not h["backup"] or not self.db.val("SELECT 1 FROM backups WHERE id=?", (h["backup"],)):
            raise InstallError("aucun retour possible : la sauvegarde d'avant la mise à jour n'existe plus")
        r = self.backups.restore_app(t, h["backup"])
        self.db.run("UPDATE update_history SET result='retirée' WHERE id=?", (h["id"],))
        self.db.run("INSERT INTO update_history(install_id,at,from_version,to_version,result,detail) VALUES(?,?,?,?,'retour arrière','demandé par l''utilisateur')", (inst, time.time(), h["to_version"], h["from_version"]))
        return r

    def recover(self, t: Task) -> None:
        """Mise à jour coupée par un arrêt de NEXUS : on rétablit la version et les données d'avant."""
        for r in self.db.all("SELECT id FROM installs WHERE status IN('running','stopped')"):
            names = self.inst.names(r["id"])
            if not any(n.endswith("-ancien") for n in names):
                continue
            bk = self.db.val("SELECT id FROM backups WHERE target=? AND reason='avant mise à jour' ORDER BY created DESC LIMIT 1", (r["id"],))
            if not bk:
                t.log(f"{r['id']} : mise à jour interrompue, sauvegarde introuvable ; intervention manuelle nécessaire", "error")
                continue
            t.log(f"{r['id']} : mise à jour interrompue, retour à la version précédente", "warn")
            try:
                self.backups.restore_app(t, bk, safety=False)
            except (AgentError, RuntimeError, KeyError) as e:  # les autres applications doivent être reprises quand même
                t.log(f"{r['id']} : RETOUR ARRIÈRE ÉCHOUÉ ({e}). Sauvegarde intacte : {bk}", "error")
                self.db.run("INSERT OR REPLACE INTO pending_ops VALUES(?,'restore',?,?)", (r["id"], json.dumps({"point": bk, "failed": str(e)[:500]}), time.time()))

    def update(self, t: Task, inst: str, force: bool = False) -> dict:
        row = self.inst.row(inst)
        t.step(1, 7, "Comparaison des versions")
        info = self.check(inst)
        if not info["available"]:
            return {"install": inst, "updated": False}
        if info["blocking"] and not force:
            raise InstallError("mise à jour incompatible : " + " ".join(info["notes"]))
        m, tpl = self.candidate(row)
        plan, values = self.planner.build(m, self.options(row), current=row)
        self.inst.hide(t, m, values)
        if not plan["ok"]:
            raise InstallError("mise à jour refusée : " + " ; ".join(c["text"] for c in plan["checks"] if c["level"] == "error"))
        t.step(2, 7, "Téléchargement des nouvelles images")
        self.inst.pull(t, [i["image"] for i in plan["images"]])
        self.inst.cover(t, plan)
        t.step(3, 7, "Sauvegarde préalable")
        bk = self.backups.backup_app(t, inst, "avant mise à jour", restart=False)
        agent, made, renamed = self.inst.agent, [], []
        try:
            t.step(4, 7, "Remplacement des conteneurs")
            for n in self.inst.names(inst):
                agent.call("POST", f"/v1/containers/{quote(n)}/rename", {"name": f"{n[:118]}-ancien"})
                renamed.append(n)
            vols = {v["name"] for v in agent.get("/v1/volumes")}
            for v in plan["volumes"]:
                if v not in vols:
                    agent.call("POST", "/v1/volumes", {"instance": inst, "name": v})
                    made.append(("volume", v))
            self.inst.prepare_dirs(t, plan)

            def track(kind, name, make):
                r = make()
                made.append((kind, name))
                return r
            self.inst.create_and_start(t, plan, track)
            t.step(5, 7, "Vérification de l'état de santé")
            self.inst.check_health(t, plan)
            t.step(6, 7, "Test du service")
            pr = self.inst.wait_probe(t, plan)
            if row["verified"] and not pr["ok"]:
                raise InstallError(f"l'interface ne répond plus après la mise à jour ({pr['error']})")
        except BaseException as e:
            self.inst.dump_logs(t, plan)
            t.log("Retour à la version précédente", "warn")
            hist = lambda result, why: self.db.run("INSERT INTO update_history(install_id,at,from_version,to_version,result,detail,backup) VALUES(?,?,?,?,?,?,?)", (inst, time.time(), info["current_version"], info["version"], result, t.mask(why)[:500], bk["backup"]))  # noqa: E731
            with t.shield():
                for kind, n in reversed(made):
                    try:
                        agent.call("DELETE", f"/v1/{'containers' if kind == 'container' else 'volumes'}/{quote(n)}")
                    except AgentError as x:  # la restauration retire de toute façon les conteneurs de l'application
                        t.log(f"{n} : retrait impossible pour l'instant ({x})", "warn")
                for n in renamed:
                    try:
                        agent.call("POST", f"/v1/containers/{quote(n[:118] + '-ancien')}/rename", {"name": n})
                    except AgentError as x:
                        t.log(f"{n} : ancien nom non rétabli ({x})", "warn")
            try:
                # La nouvelle version a pu migrer les données : on remet celles d'avant.
                self.backups.back(t, inst, bk["backup"], "mise à jour", e)
            except BaseException as x:
                hist("retour échoué", str(x))
                raise
            hist("annulée", str(e))
            raise InstallError(f"mise à jour annulée, version précédente rétablie : {e}") from e
        self.backups._end(inst)
        t.step(7, 7, "Nettoyage")
        for n in renamed:
            try:
                agent.call("DELETE", f"/v1/containers/{quote(n[:118] + '-ancien')}")
            except AgentError as e:
                t.log(f"Ancien conteneur conservé : {n} ({e})", "warn")
        rep = json.loads(row["report"]) | {"digests": self.inst.digests(plan), "images": [s["image"] for s in plan["services"]], "probe": pr}
        self.db.run("UPDATE installs SET manifest=?,plan=?,secrets=?,report=?,status='running',verified=?,updated=? WHERE id=?", (m.model_dump_json(), self.db.vault.seal(json.dumps(plan)), self.db.vault.seal(json.dumps(values)), json.dumps(rep), int(bool(pr["ok"])), time.time(), inst))
        self.db.run("UPDATE updates SET available=0 WHERE install_id=?", (inst,))
        self.db.run("INSERT INTO update_history(install_id,at,from_version,to_version,result,backup) VALUES(?,?,?,?,'réussie',?)", (inst, time.time(), info["current_version"], info["version"], bk["backup"]))
        if tpl:
            self.catalog.record_test(tpl["hash"], tpl["app_id"], "verified" if pr["ok"] else "tested")
        return {"install": inst, "updated": True, "backup": bk["backup"], "probe": pr}
