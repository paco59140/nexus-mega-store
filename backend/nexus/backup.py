"""NEXUS BACKUP ENGINE : sauvegardes à froid, vérifiées par SHA-256."""
import gzip
import hashlib
import json
import shutil
import sqlite3
import tarfile
import time
import uuid
import zlib
from pathlib import Path
from urllib.parse import quote

from . import __version__, edition, netplan
from .agent import Agent, AgentError
from .config import Config
from .db import DB
from .installer import Installer
from .models import Manifest
from .tasks import Task


class BackupError(RuntimeError):
    pass


def sha256(p: Path) -> str:
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def readable(f: Path) -> None:
    """Relit toute l'archive, contenu et sommes de contrôle compris. Une archive illisible n'est pas une sauvegarde."""
    try:
        with gzip.open(f, "rb") as z, tarfile.open(fileobj=z, mode="r|") as t:
            for _ in t:  # en flux, passer au fichier suivant oblige à lire le précédent
                pass
            while z.read(1 << 20):  # la somme de contrôle est à la fin
                pass
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        raise BackupError(f"archive illisible : {f.name} ({type(e).__name__})") from e


def sound(db: Path) -> str:
    """« ok », ou la raison pour laquelle cette base SQLite est inutilisable."""
    try:
        c = sqlite3.connect(f"file:{quote(str(db.resolve()).replace(chr(92), '/'))}?immutable=1", uri=True)  # copie privée : aucun fichier -wal ou -shm n'est créé à côté
        try:
            return c.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        return str(e)


class Backups:
    def __init__(self, cfg: Config, db: DB, agent: Agent, inst: Installer):
        self.cfg, self.db, self.agent, self.inst = cfg, db, agent, inst
        self.root = cfg.data_dir / "backups"
        self.root.mkdir(parents=True, exist_ok=True)
        for d in self.root.glob(".*.partial"):  # sauvegarde coupée par un arrêt : jamais présentée comme valide
            shutil.rmtree(d, ignore_errors=True)
        self.rescan()

    def rescan(self) -> int:
        """Retrouve les sauvegardes présentes sur le disque mais absentes de la base (base restaurée, dossier recopié)."""
        n = 0
        for f in self.root.glob("*/manifest.json"):
            if self.db.val("SELECT 1 FROM backups WHERE id=?", (f.parent.name,)):
                continue
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
                if m["id"] == f.parent.name and m["kind"] in ("app", "nexus"):
                    self.db.run("INSERT INTO backups VALUES(?,?,?,?,?,?,?,NULL,NULL)", (m["id"], m["kind"], m["target"], m["reason"], m["created"], sum(x["size"] for x in m["files"]), json.dumps(m["files"])))
                    n += 1
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return n

    # --- opérations coupées par un arrêt ------------------------------------
    def _begin(self, inst: str, kind: str, **data) -> None:
        self.db.run("INSERT OR REPLACE INTO pending_ops VALUES(?,?,?,?)", (inst, kind, json.dumps(data), time.time()))

    def _end(self, inst: str) -> None:
        self.db.run("DELETE FROM pending_ops WHERE install_id=?", (inst,))

    def recover(self, t: Task) -> None:
        """Au démarrage : relance une application arrêtée pour une sauvegarde, ou annule une restauration inachevée."""
        for r in self.db.all("SELECT * FROM pending_ops"):
            inst, data = r["install_id"], json.loads(r["data"])
            try:
                if r["kind"] in ("move", "config"):  # repris par dossiers.py et editeur.py
                    continue
                if r["kind"] == "backup":
                    t.log(f"{inst} : sauvegarde interrompue, redémarrage de l'application", "warn")
                    self.inst.start_all(t, inst)
                elif data.get("point"):
                    t.log(f"{inst} : restauration interrompue, retour à l'état précédent", "warn")
                    self.restore_app(t, data["point"], safety=False)
                else:
                    t.log(f"{inst} : restauration interrompue. La sauvegarde {data.get('backup')} est intacte : relancez la restauration.", "error")
                self._end(inst)
            except (AgentError, RuntimeError, KeyError) as e:
                t.log(f"{inst} : reprise impossible pour l'instant ({e})", "error")

    def _room(self, need: int) -> None:
        free = shutil.disk_usage(self.root).free
        if free < need + (1 << 30):
            raise BackupError(f"espace disque insuffisant pour la sauvegarde : {free >> 20} Mio libres, {(need >> 20) + 1024} Mio nécessaires")

    def path(self, bid: str) -> Path:
        if not self.db.val("SELECT 1 FROM backups WHERE id=?", (bid,)):
            raise KeyError("sauvegarde introuvable")
        return self.root / bid

    def _new(self, target: str) -> tuple[str, Path]:
        bid = time.strftime("%Y%m%d-%H%M%S-") + target[:40] + "-" + uuid.uuid4().hex[:4]
        d = self.root / f".{bid}.partial"
        d.mkdir(mode=0o700)
        return bid, d

    def _finish(self, bid: str, tmp: Path, kind: str, target: str, reason: str, extra: dict) -> dict:
        files = [{"name": f.name, "size": f.stat().st_size, "sha256": sha256(f)} for f in sorted(tmp.iterdir())]
        man = {"format": 1, "nexus": __version__, "id": bid, "kind": kind, "target": target, "reason": reason, "created": time.time(), "files": files, "recovery": self.db.setting("recovery_key"), **extra}
        (tmp / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.rename(self.root / bid)
        size = sum(f["size"] for f in files)
        self.db.run("INSERT INTO backups VALUES(?,?,?,?,?,?,?,?,1)", (bid, kind, target, reason, man["created"], size, json.dumps(files), time.time()))
        return {"backup": bid, "size": size, "files": len(files)}

    # --- NEXUS lui-même ----------------------------------------------------
    def backup_nexus(self, t: Task, reason: str = "manuelle") -> dict:
        t.step(1, 2, "Copie cohérente de la base NEXUS")
        bid, tmp = self._new("nexus")
        try:
            dst = sqlite3.connect(tmp / "nexus.db")
            with dst:
                self.db.conn.backup(dst)
            dst.close()
            ok = sound(tmp / "nexus.db")
            if ok != "ok":
                raise BackupError(f"base copiée invalide : {ok}")
            nets = [n for n in self.agent.get("/v1/networks") if n["managed"]] if self._agent_up() else []
            (tmp / "networks.json").write_text(json.dumps(nets), encoding="utf-8")
            (tmp / "inventaire.json").write_text(json.dumps(self._inventory(), ensure_ascii=False, indent=1), encoding="utf-8")
            t.step(2, 2, "Empreintes SHA-256")
            return self._finish(bid, tmp, "nexus", "nexus", reason, {})
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def _agent_up(self) -> bool:
        try:
            self.agent.get("/v1/info")
            return True
        except AgentError:
            return False

    def _inventory(self) -> dict:
        """Configuration et métadonnées utiles à une reconstruction. Aucun secret en clair."""
        c = self.cfg
        out = {"nexus": __version__, "config": {"host_ip": c.host_ip, "apps_root": c.apps_root, "subnet_pool": c.subnet_pool, "port_range": list(c.port_range), "reserved_ports": sorted(c.reserved_ports), "ollama_url": c.ollama_url, "timezone": c.timezone},
               "installs": [{"id": r["id"], "name": r["name"], "status": r["status"], "images": [s["image"] for s in json.loads(r["plan"])["services"]], "network": json.loads(r["plan"])["network"], "volumes": json.loads(r["plan"])["volumes"]} for r in self.db.all("SELECT id,name,status,plan FROM installs")]}
        for k, p in (("volumes", "/v1/volumes"), ("firewall", "/v1/firewall")):
            try:
                v = self.agent.get(p)
                out[k] = [x for x in v if x["managed"]] if k == "volumes" else v
            except AgentError as e:
                out[k] = {"erreur": str(e)}
        return out

    def _key_for(self, bid: str, passphrase: str) -> bytes | None:
        """Clé nécessaire à la lecture de cette sauvegarde : None si la clé actuelle convient."""
        c = sqlite3.connect(self.path(bid) / "nexus.db")
        try:
            row = c.execute("SELECT value FROM settings WHERE key='vault_check'").fetchone()
        finally:
            c.close()
        if not row or self.db.vault.can_open(json.loads(row[0])):
            return None
        man = json.loads((self.path(bid) / "manifest.json").read_text(encoding="utf-8"))
        if not man.get("recovery"):
            raise BackupError("cette sauvegarde vient d'une autre installation et ne contient pas de clé de récupération : ses secrets sont illisibles")
        if not passphrase:
            raise BackupError("cette sauvegarde vient d'une autre installation : saisissez sa phrase de récupération")
        key = self.db.vault.unwrap(man["recovery"], passphrase)
        if not self.db.vault.opens(key, json.loads(row[0])):
            raise BackupError("la clé récupérée ne correspond pas à cette base")
        return key

    def restore_nexus(self, t: Task, bid: str, passphrase: str = "") -> dict:
        """La base est échangée au prochain démarrage, jamais sous une application active."""
        self.verify(bid)
        key = self._key_for(bid, passphrase)
        if key:
            self.db.vault._write(self.cfg.data_dir / "restore-pending.key", key)
        src = self.path(bid) / "nexus.db"
        tmp = self.cfg.data_dir / "restore-pending.tmp"
        shutil.copyfile(src, tmp)
        if (why := sound(tmp)) != "ok":
            tmp.unlink()
            raise BackupError(f"base sauvegardée inutilisable : {why}")
        tmp.replace(self.cfg.data_dir / "restore-pending.db")
        t.log("Restauration préparée. Redémarrez NEXUS pour l'appliquer ; la base actuelle sera conservée à côté.")
        return {"restart_required": True}

    # --- applications ------------------------------------------------------
    @staticmethod
    def mounts(plan: dict) -> list[dict]:
        """Un montage par source ; les dossiers personnels hors NEXUS ne sont pas inclus, sauf les données que NEXUS y a déplacées."""
        seen, out, moved = set(), [], set(plan["options"].get("saved_paths") or [])
        for s in plan["services"]:
            for m in s["mounts"]:
                own = m["type"] == "volume" or (m["type"] == "bind" and f"/{plan['instance']}" in m["source"] and any(x["source"] == m["source"] and x["customizable"] for x in plan["mounts"]) and f"{s['service']}:{m['target']}" not in plan["options"]["paths"]) or f"{s['service']}:{m['target']}" in moved
                if own and m["source"] not in seen:
                    seen.add(m["source"])
                    out.append({"container": s["name"], "service": s["service"], "target": m["target"], "source": m["source"], "type": m["type"]})
        return out

    def backup_app(self, t: Task, inst: str, reason: str = "manuelle", restart: bool = True) -> dict:
        r = self.inst.row(inst)
        plan = json.loads(r["plan"])
        ms = self.mounts(plan)
        states = {c["name"]: c["state"] for c in self.agent.get("/v1/containers") if c["instance"] == inst}
        if not states:
            raise BackupError("l'application n'a plus de conteneur : impossible de lire ses données")
        running = any(s == "running" for s in states.values())
        self._room(self.db.val("SELECT MAX(size) FROM backups WHERE target=?", (inst,)) or 0)
        bid, tmp = self._new(inst)
        nested = bool(self.db.val("SELECT 1 FROM pending_ops WHERE install_id=?", (inst,)))
        if running and not nested:
            self._begin(inst, "backup")
        try:
            t.log("Arrêt temporaire de l'application : les bases de données sont ainsi copiées dans un état cohérent")
            if running:
                self.inst.stop_all(inst, t.log)
            items = []
            for n, m in enumerate(ms):
                t.check()
                f = tmp / f"{n:02d}.tar.gz"
                with gzip.open(f, "wb", compresslevel=1) as z:
                    for chunk in self.agent.export(m["container"], m["target"]):
                        z.write(chunk)
                readable(f)
                items.append({"file": f.name, **{k: m[k] for k in ("service", "target", "source", "type")}})
                t.log(f"Sauvegardé : {m['service']}:{m['target']} ({f.stat().st_size >> 10} Kio)")
                t.progress((n + 1) / max(len(ms), 1))
            (tmp / "install.json").write_text(json.dumps({k: self.db.vault.seal(r[k]) if k in ("plan", "secrets") else r[k] for k in ("id", "app_id", "name", "manifest", "plan", "secrets")} | {"digests": json.loads(r["report"]).get("digests", {})}), encoding="utf-8")
            res = self._finish(bid, tmp, "app", inst, reason, {"mounts": items, "excluded": sorted(v for k, v in plan["options"]["paths"].items() if k not in (plan["options"].get("saved_paths") or []))})
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            if running:
                with t.shield():
                    self.inst.start_all(t, inst)
                    if not nested:
                        self._end(inst)
            raise
        if running and restart:
            with t.shield():
                self.inst.start_all(t, inst)
        if running and restart and not nested:
            self._end(inst)
        return res

    def backup_all(self, t: Task, reason: str = "complète") -> dict:
        """NEXUS puis chaque application, l'une après l'autre : une seule est arrêtée à la fois."""
        done, failed = [self.backup_nexus(t, reason)["backup"]], {}
        for r in self.db.all("SELECT id FROM installs WHERE status IN('running','stopped') ORDER BY id"):
            t.check()
            try:
                done.append(self.backup_app(t, r["id"], reason)["backup"])
            except (BackupError, AgentError) as e:
                failed[r["id"]] = str(e)
                t.log(f"{r['id']} : {e}", "error")
        if failed:
            raise BackupError(f"sauvegarde incomplète : {len(done)} réussie(s), échec pour {', '.join(failed)}")
        return {"backups": done}

    def verify(self, bid: str) -> dict:
        d = self.path(bid)
        try:
            man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            # Les empreintes de référence sont celles de la base : modifier l'archive et son manifeste ensemble ne trompe pas le contrôle.
            known = {f["name"]: f["sha256"] for f in json.loads(self.db.val("SELECT files FROM backups WHERE id=?", (bid,)))}
            bad = ["manifest.json"] if known != {f["name"]: f["sha256"] for f in man["files"]} else []
            bad += [f["name"] for f in man["files"] if not (d / f["name"]).is_file() or sha256(d / f["name"]) != f["sha256"]]
        except (OSError, ValueError, KeyError) as e:
            man, bad = {}, [f"manifest.json ({e})"]
        self.db.run("UPDATE backups SET verified=?,ok=? WHERE id=?", (time.time(), int(not bad), bid))
        if bad:
            raise BackupError(f"sauvegarde altérée : {', '.join(bad)}")
        return man

    def simulate(self, bid: str) -> dict:
        man = self.verify(bid)
        if man["kind"] == "nexus":
            return {"kind": "nexus", "effects": ["La base NEXUS (catalogue, comptes, paramètres) sera remplacée au prochain redémarrage.", "La base actuelle sera conservée."]}
        exists = self.inst.names(man["target"])
        eff = [f"{'Remplacer' if exists else 'Recréer'} l'application « {man['target']} »", *(["Sauvegarder d'abord son état actuel", "Arrêter puis recréer ses conteneurs"] if exists else [])]
        return {"kind": "app", "effects": eff + [f"Restaurer {m['service']}:{m['target']}" for m in man["mounts"]], "mounts": man["mounts"], "excluded": man["excluded"], "verified": True}

    def _saved(self, bid: str) -> dict:
        s = json.loads((self.path(bid) / "install.json").read_text(encoding="utf-8"))
        return {**s, **{k: self.db.vault.open(s[k]) for k in ("plan", "secrets")}}

    def restore_config(self, t: Task, bid: str) -> dict:
        """Remet les réglages sauvegardés (ports, variables, version) sans toucher aux données actuelles."""
        man = self.verify(bid)
        if man["kind"] != "app" or not self.inst.names(man["target"]):
            raise BackupError("la restauration des réglages exige une application installée")
        inst, saved = man["target"], self._saved(bid)
        point = self.backup_app(t, inst, "avant restauration", restart=False)["backup"]
        self._begin(inst, "restore", point=point, backup=bid)
        try:
            res = self._replace(t, inst, self.path(bid), saved, json.loads(saved["plan"]), [], False)
        except BaseException as e:
            self.back(t, inst, point, "restauration", e)
            raise BackupError(f"restauration annulée, état précédent rétabli : {e}") from e
        self._end(inst)
        return {**res, "config_only": True}

    def back(self, t: Task, inst: str, point: str, what: str, cause: BaseException) -> None:
        """Retour à la sauvegarde « point ». S'il échoue aussi, l'application est marquée « à réparer » : jamais de réussite annoncée."""
        t.log(f"ROLLBACK_STARTED : {what} en échec ({cause}), retour à l'état précédent", "warn")
        try:
            with t.shield():
                self.restore_app(t, point, safety=False)
                self._end(inst)
            t.log("ROLLBACK_VERIFIED : l'état précédent est rétabli et contrôlé", "warn")
        except Exception as e:
            self.db.run("INSERT OR REPLACE INTO pending_ops VALUES(?,'restore',?,?)", (inst, json.dumps({"point": point, "failed": t.mask(str(e))[:500]}), time.time()))
            t.log(f"ROLLBACK_FAILED : {e}", "error")
            t.log(f"RECOVERY_REQUIRED : « {inst} » peut être arrêtée. La sauvegarde {point} est intacte.", "error")
            raise BackupError(f"{what} en échec ({cause}) et RETOUR ARRIÈRE ÉCHOUÉ ({e}). Récupération nécessaire : la sauvegarde {point} est intacte, restaurez-la depuis la page Sauvegardes. NEXUS réessaiera à son prochain démarrage.") from e

    def broken(self) -> list[dict]:
        """Applications dont le retour arrière a échoué."""
        return [{"id": r["install_id"], "at": r["at"], "backup": d.get("point", ""), "error": d["failed"]} for r in self.db.all("SELECT * FROM pending_ops WHERE kind IN('restore','move','config')") if (d := json.loads(r["data"])).get("failed")]

    def restore_copy(self, t: Task, bid: str, name: str) -> dict:
        """Restaure à côté de l'original, sous un autre nom et d'autres ports : l'application d'origine n'est jamais arrêtée."""
        man = self.verify(bid)
        if man["kind"] != "app":
            raise BackupError("ce n'est pas une sauvegarde d'application")
        saved = self._saved(bid)
        values, old, m = json.loads(saved["secrets"]), json.loads(saved["plan"]), Manifest.model_validate_json(saved["manifest"])
        t.secrets |= {v for v in values.values() if len(v) >= 8}
        opts = {"instance": name, "name": f"{saved['name']} (copie)", "values": values, "grants": old["options"]["grants"], "memory": old["options"]["memory"], "custom": edition.for_copy(old["options"].get("custom") or {}, old["instance"], name, self.cfg.apps_root)}

        def load(plan):
            for x in man["mounts"]:
                c = f"nexus-{name}-{x['service']}"[:128]
                with gzip.open(self.path(bid) / x["file"], "rb") as z:
                    self.agent.import_(c, x["target"], iter(lambda: z.read(1 << 18), b""))
                t.log(f"Restauré dans la copie : {x['service']}:{x['target']}")
        return {**self.inst.install(t, m, opts, template=None, fingerprint=None, before_start=load), "copy_of": man["target"]}

    def restore_app(self, t: Task, bid: str, only: list[str] | None = None, safety: bool = True) -> dict:
        t.step(1, 5, "Vérification des empreintes")
        man = self.verify(bid)
        if man["kind"] != "app":
            raise BackupError("ce n'est pas une sauvegarde d'application")
        inst, d = man["target"], self.path(bid)
        saved = self._saved(bid)
        chosen = [m for m in man["mounts"] if not only or f"{m['service']}:{m['target']}" in only]
        if only and len(chosen) != len(set(only)):
            raise BackupError("élément à restaurer inconnu")
        exists = bool(self.inst.names(inst))
        cur = self.db.one("SELECT * FROM installs WHERE id=?", (inst,))
        partial = bool(only) and len(chosen) < len(man["mounts"])
        if partial and not exists:
            raise BackupError("une restauration partielle exige que l'application soit installée")
        plan = json.loads(cur["plan"] if partial else saved["plan"])
        secrets = json.loads(saved["secrets"])
        t.secrets |= {v for v in secrets.values() if len(v) >= 8}
        t.step(2, 5, "Sauvegarde de l'état actuel")
        point = ""
        if exists and safety:
            point = self.backup_app(t, inst, "avant restauration", restart=False)["backup"]
            self.verify(point)
            t.log(f"Point de retour vérifié : {point}")
        elif not exists:
            used, _ = self.inst.guard.used_ports(inst)
            busy = [p["host"] for p in plan["ports"] if p["host"] and (p["host"], p["protocol"]) in used]
            if busy:
                raise BackupError(f"ports désormais occupés : {busy}")
        if safety:
            self._begin(inst, "restore", point=point, backup=bid)
        try:
            res = self._replace(t, inst, d, saved, plan, chosen, partial)
            self._end(inst)
            return res
        except BaseException as e:
            if not point:
                raise
            self.back(t, inst, point, "restauration", e)
            raise BackupError(f"restauration annulée, état précédent rétabli : {e}") from e

    def _pin(self, t: Task, plan: dict, digests: dict) -> None:
        """Remet l'image exacte de la sauvegarde : une étiquette comme « latest » peut désigner entre-temps une autre version."""
        for img in dict.fromkeys(s["image"] for s in plan["services"]):
            want = digests.get(img)
            here = self.inst.digests({"services": [{"image": img}]}).get(img)
            if not want or "@" in img or here == want:
                if not here:
                    self.inst.pull(t, [img])
                continue
            head, sep, last = img.rpartition("/")
            ref = f"{head}{sep}{last.partition(':')[0]}@{want}"
            try:
                self.inst.pull(t, [ref])
            except AgentError as e:
                t.log(f"{img} : la version exacte de la sauvegarde n'est plus disponible ({e}) ; l'étiquette actuelle est utilisée", "warn")
                self.inst.pull(t, [img])
                continue
            t.log(f"{img} : version d'origine rétablie par son empreinte")
            for s in edition.all_specs(plan):
                if s["image"] == img:
                    s["image"] = ref
            for i in plan["images"]:
                if i["image"] == img:
                    i["image"] = ref

    def _replace(self, t: Task, inst: str, d: Path, saved: dict, plan: dict, chosen: list[dict], partial: bool) -> dict:
        t.step(3, 5, "Remplacement des données")
        for n in self.inst.names(inst):
            self.agent.call("DELETE", f"/v1/containers/{quote(n)}")
        self._pin(t, plan, {} if partial else saved.get("digests") or {})
        nets = {n["name"]: n for n in self.agent.get("/v1/networks")}
        if plan["network"] and plan["network"]["name"] not in nets:
            if not self.inst.guard.usable(plan["network"]["subnet"]):
                plan["network"]["subnet"] = self.inst.guard.free_subnet()
                for s in plan["services"]:
                    if s.get("ip"):
                        s["ip"] = netplan.addresses(plan["network"]["subnet"], plan["services"])[s["service"]]
            self.agent.call("POST", "/v1/networks", {"instance": inst, **plan["network"]})
        for n in plan.get("networks") or []:
            if n["name"] not in nets:
                if not self.inst.guard.usable(n["subnet"]):
                    n["subnet"] = self.inst.guard.free_subnet()
                    for s in plan["services"]:
                        for x in s.get("networks") or []:
                            if x["name"] == n["name"]:
                                x["ip"] = ""
                self.agent.call("POST", "/v1/networks", {"instance": inst, "name": n["name"], "subnet": n["subnet"]})
        vols = {v["name"] for v in self.agent.get("/v1/volumes")}
        for m in chosen:
            if m["type"] == "volume":
                if m["source"] in vols:
                    self.agent.call("DELETE", f"/v1/volumes/{quote(m['source'])}")
                    vols.discard(m["source"])
            elif m["source"].startswith(f"{self.cfg.apps_root}/{inst}/"):
                self.agent.call("DELETE", f"/v1/apps/{inst}/data", path=m["source"].split(f"/{inst}", 1)[1].lstrip("/"))
        for v in plan["volumes"]:
            if v not in vols:
                self.agent.call("POST", "/v1/volumes", {"instance": inst, "name": v})
        self.inst.prepare_dirs(t, plan)
        for s in plan["services"]:
            self.agent.call("POST", "/v1/containers", s)
        self.inst.open_network(t, plan)
        t.step(4, 5, "Copie des données sauvegardées")
        for m in chosen:
            if m["type"] == "bind" and not m["source"].startswith(f"{self.cfg.apps_root}/{inst}/"):
                r = self.agent.call("POST", f"/v1/apps/{inst}/folder/aside", {"source": m["source"], "target": m["source"]})
                if r["aside"]:
                    t.log(f"Contenu actuel de {m['source']} mis de côté dans {r['aside']}")
            with gzip.open(d / m["file"], "rb") as z:
                self.agent.import_(f"nexus-{inst}-{m['service']}"[:128], m["target"], iter(lambda: z.read(1 << 18), b""))
            t.log(f"Restauré : {m['service']}:{m['target']}")
        now = time.time()
        if not partial:
            self.db.run("""INSERT INTO installs(id,app_id,name,manifest,plan,secrets,status,created,updated) VALUES(?,?,?,?,?,?,'running',?,?) ON CONFLICT(id) DO UPDATE SET manifest=excluded.manifest,plan=excluded.plan,secrets=excluded.secrets,status='running',updated=excluded.updated""",
                        (inst, saved["app_id"], saved["name"], saved["manifest"], self.db.vault.seal(json.dumps(plan)), self.db.vault.seal(saved["secrets"]), now, now))
        t.step(5, 5, "Redémarrage et vérification")
        self.inst.start_all(t, inst)
        self.inst.check_health(t, plan)
        pr = self.inst.wait_probe(t, plan)
        self.db.run("UPDATE installs SET status='running',verified=? WHERE id=?", (int(bool(pr["ok"])), inst))
        return {"install": inst, "restored": [f"{m['service']}:{m['target']}" for m in chosen], "probe": pr}

    # --- gestion -----------------------------------------------------------
    def delete(self, bid: str) -> None:
        shutil.rmtree(self.path(bid), ignore_errors=True)
        self.db.run("DELETE FROM backups WHERE id=?", (bid,))

    def prune(self, target: str, keep: int) -> int:
        """Rétention : ne supprime que les sauvegardes planifiées, jamais les manuelles."""
        new = self.db.val("SELECT id FROM backups WHERE target=? AND reason='planifiée' ORDER BY created DESC LIMIT 1", (target,))
        if new:
            self.verify(new)  # aucune ancienne sauvegarde n'est retirée si la nouvelle n'est pas relisible
        old = self.db.all("SELECT id FROM backups WHERE target=? AND reason='planifiée' ORDER BY created DESC LIMIT -1 OFFSET ?", (target, max(1, keep)))
        for r in old:
            self.delete(r["id"])
        return len(old)

    def list(self) -> list[dict]:
        return [{**r, "files": len(json.loads(r["files"]))} for r in self.db.all("SELECT * FROM backups ORDER BY created DESC")]


def purge_old_databases(data_dir: Path, keep: int = 3, days: int = 7) -> int:
    """Chaque restauration garde la base précédente. Les trois plus récentes restent ; les autres partent après une semaine."""
    old = sorted(data_dir.glob("nexus-avant-restauration-*.db"), key=lambda f: f.stat().st_mtime, reverse=True)[keep:]
    n = 0
    for f in old:
        if time.time() - f.stat().st_mtime > days * 86400:
            for ext in ("", "-wal", "-shm"):
                Path(str(f) + ext).unlink(missing_ok=True)
            n += 1
    return n


def apply_pending_restore(data_dir: Path, key_file: Path | None = None) -> None:
    pend, db = data_dir / "restore-pending.db", data_dir / "nexus.db"
    if pend.exists() and (why := sound(pend)) != "ok":
        pend.replace(data_dir / f"restauration-refusee-{time.strftime('%Y%m%d-%H%M%S')}.db")
        (data_dir / "restore-pending.key").unlink(missing_ok=True)
        print(f"RESTAURATION REFUSÉE : la base préparée est abîmée ({why}). La base actuelle est conservée.", flush=True)
    if pend.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for ext in ("", "-wal", "-shm"):
            f = Path(str(db) + ext)
            if f.exists():
                f.rename(data_dir / f"nexus-avant-restauration-{stamp}.db{ext}")
        pend.replace(db)
        key = data_dir / "restore-pending.key"
        if key.exists():
            cur = key_file or data_dir / "secret.key"
            if cur.exists():
                cur.rename(cur.with_name(f"secret-avant-restauration-{stamp}.key"))
            key.replace(cur)
