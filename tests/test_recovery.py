"""Coffre des secrets, reprise après coupure et modes de restauration (Docker simulé)."""
import json
import sqlite3

import pytest
from conftest import SIMPLE, STACK, V
from nexus.db import DB
from nexus.vault import MARK, Vault, VaultError


def raw(env, sql):
    c = sqlite3.connect(env.cfg.data_dir / "nexus.db")
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


class T:
    """Tâche minimale pour appeler le moteur directement."""
    secrets: set = set()

    def __init__(self):
        self.lines = []

    def log(self, text, level="info"):
        self.lines.append(text)

    def step(self, *a): ...
    def progress(self, *a): ...
    def check(self): ...
    def mask(self, x): return x

    def shield(self):
        from contextlib import nullcontext
        return nullcontext()


def test_secrets_chiffres_dans_la_base_et_les_sauvegardes(env):
    env.install(env.load("Simple", SIMPLE), "simple")
    assert V["APP_PASSWORD"] not in "".join(raw(env, "SELECT secrets||plan FROM installs")[0])
    for f in env.cfg.data_dir.glob("nexus.db*"):
        assert V["APP_PASSWORD"].encode() not in f.read_bytes(), f
    b = env.run(env.c.post("/api/installs/simple/backup"))["result"]["backup"]
    assert V["APP_PASSWORD"] not in (env.cfg.data_dir / "backups" / b / "install.json").read_text()
    assert env.c.get("/api/installs/simple/secrets").json()[0]["value"] == V["APP_PASSWORD"]


def test_une_base_v1_en_clair_est_chiffree(tmp_path):
    db = DB(tmp_path / "n.db")
    db.conn.execute("INSERT INTO installs(id,name,manifest,plan,secrets,status,created,updated) VALUES('a','A','{}','{\"p\":\"motdepasse-clair\"}','{\"x\":\"motdepasse-clair\"}','running',1,1)")
    db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.conn.close()
    assert b"motdepasse-clair" in (tmp_path / "n.db").read_bytes()
    db = DB(tmp_path / "n.db")
    assert db.one("SELECT secrets FROM installs")["secrets"] == '{"x":"motdepasse-clair"}'
    db.conn.close()
    assert b"motdepasse-clair" not in (tmp_path / "n.db").read_bytes()


def test_coffre(tmp_path):
    v, w = Vault(tmp_path / "a.key"), Vault(tmp_path / "b.key")
    s = v.seal("secret")
    assert s.startswith(MARK) and v.open(s) == "secret" and s != v.seal("secret") and v.open("ancien") == "ancien"
    with pytest.raises(VaultError):
        w.open(s)
    with pytest.raises(VaultError):
        v.open(s[:-6] + ("AAAAAA" if s[-6:] != "AAAAAA" else "BBBBBB")[:6])
    blob = v.wrap("une phrase bien longue")
    assert Vault.unwrap(blob, "une phrase bien longue") == v.key
    for bad in ("une autre phrase longue", ""):
        with pytest.raises(VaultError):
            Vault.unwrap(blob, bad)
    with pytest.raises(VaultError):
        v.wrap("court")


def test_restauration_de_nexus_sur_un_autre_serveur(env, tmp_path):
    phrase = "le chat dort sur le nas"
    assert env.c.put("/api/backups/recovery", json={"passphrase": "court"}).status_code == 422
    assert env.c.put("/api/backups/recovery", json={"passphrase": phrase}).status_code == 200
    b = env.run(env.c.post("/api/backups/nexus"))["result"]["backup"]
    env.s.db.vault = Vault(tmp_path / "autre.key")
    url = f"/api/backups/{b}/restore"
    assert "phrase" in env.c.post(url, json={"confirm": "nexus"}).json()["detail"]
    assert env.c.post(url, json={"confirm": "nexus", "passphrase": "mauvaise phrase"}).status_code == 409
    r = env.run(env.c.post(url, json={"confirm": "nexus", "passphrase": phrase}))
    assert r["status"] == "done" and (env.cfg.data_dir / "restore-pending.key").exists()
    assert phrase not in json.dumps(env.s.tasks.logs(r["id"]))


def test_sauvegarde_coupee_relance_l_application(env):
    env.install(env.load("Pile", STACK), "pile")
    b = env.s.backups
    (b.root / ".20260101-x.partial").mkdir()

    class Coupure(BaseException):
        pass
    env.s.agent.export = lambda *a: (_ for _ in ()).throw(Coupure())
    real, env.s.installer.start_all = env.s.installer.start_all, lambda *a: (_ for _ in ()).throw(Coupure())
    with pytest.raises(Coupure):
        b.backup_app(T(), "pile")
    env.s.installer.start_all = real
    assert not env.docker.find("nexus-pile-app")["State"]["Running"]
    type(b)(env.cfg, env.s.db, env.s.agent, env.s.installer).recover(T())
    assert env.docker.find("nexus-pile-app")["State"]["Running"] and not list(b.root.glob(".*")) and not env.s.db.all("SELECT * FROM pending_ops")


def test_restauration_coupee_revient_a_l_etat_precedent(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"A"
    bid = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    env.docker.files["nexus-pile-dbdata"] = b"B"
    b, real = env.s.backups, env.s.agent.import_

    class Coupure(BaseException):
        pass
    env.s.agent.import_ = lambda *a: (_ for _ in ()).throw(Coupure())
    with pytest.raises(Coupure):
        b.restore_app(T(), bid)
    assert env.s.db.all("SELECT * FROM pending_ops")
    env.s.agent.import_ = real
    b.recover(T())
    assert env.docker.files["nexus-pile-dbdata"] == b"B" and env.docker.find("nexus-pile-app")["State"]["Running"] and not env.s.db.all("SELECT * FROM pending_ops")


def test_restauration_a_cote_de_l_original(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"A"
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    env.docker.files["nexus-pile-dbdata"] = b"B"
    url = f"/api/backups/{b}/restore"
    assert env.c.post(url, json={"confirm": "pile", "mode": "copy", "name": "pile"}).status_code == 422
    r = env.run(env.c.post(url, json={"confirm": "pile", "mode": "copy", "name": "pile-copie"}))
    assert r["status"] == "done", r["error"]
    assert env.docker.files["nexus-pile-copie-dbdata"] == b"A" and env.docker.files["nexus-pile-dbdata"] == b"B"
    ports = {i["id"]: i["ports"][0]["host"] for i in env.c.get("/api/installs").json()["items"]} if isinstance(env.c.get("/api/installs").json(), dict) else {i["id"]: i["ports"][0]["host"] for i in env.c.get("/api/installs").json()}
    assert ports["pile"] != ports["pile-copie"]


def test_restauration_des_reglages_seuls(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"A"
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    env.docker.files["nexus-pile-dbdata"] = b"B"
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile", "mode": "config"}))
    assert r["status"] == "done" and env.docker.files["nexus-pile-dbdata"] == b"B"


def test_sauvegarde_complete_et_redecouverte(env):
    env.install(env.load("Pile", STACK), "pile")
    r = env.run(env.c.post("/api/backups/all"))
    assert r["status"] == "done" and len(r["result"]["backups"]) == 2
    env.s.db.run("DELETE FROM backups")
    assert env.s.backups.rescan() == 2 and len(env.c.get("/api/backups").json()["items"]) == 2


def test_ancienne_sauvegarde_gardee_si_la_nouvelle_est_abimee(env):
    env.install(env.load("Pile", STACK), "pile")
    ids = [env.s.backups.backup_app(T(), "pile", "planifiée")["backup"] for _ in range(3)]
    f = env.s.backups.root / ids[-1] / "install.json"
    f.write_text(f.read_text() + " ")
    with pytest.raises(RuntimeError):
        env.s.backups.prune("pile", 1)
    assert len(env.s.backups.list()) == 3


def test_disque_plein(env, monkeypatch):
    from collections import namedtuple
    env.install(env.load("Pile", STACK), "pile")
    monkeypatch.setattr("nexus.backup.shutil.disk_usage", lambda p: namedtuple("U", "total used free")(1, 1, 1 << 20))
    r = env.run(env.c.post("/api/installs/pile/backup"))
    assert "espace disque insuffisant" in r["error"] and env.docker.find("nexus-pile-app")["State"]["Running"]


def test_creation_coupee_ne_laisse_rien(env):
    """Coupure juste après la création du réseau, avant toute autre écriture."""
    tpl = env.load("Pile", STACK)
    real = env.s.agent.call

    class Coupure(BaseException):
        pass

    def cut(method, path, body=None, /, **k):
        r = real(method, path, body, **k)
        if path == "/v1/networks" and method == "POST":
            raise Coupure()
        return r
    env.s.agent.call = cut
    env.s.installer.rollback = lambda *a: (_ for _ in ()).throw(Coupure())
    t = env.s.catalog.template(tpl)
    with pytest.raises(Coupure):
        env.s.installer.install(T(), t[0], {"instance": "pile", "values": V}, template=None, fingerprint=None)
    env.s.agent.call = real
    del env.s.installer.rollback
    assert "nexus-pile" in env.docker.networks
    env.s.installer.recover(lambda *a: None)
    assert "nexus-pile" not in env.docker.networks and not env.s.db.all("SELECT id FROM installs")


def test_restauration_d_un_dossier_en_lecture_seule(env):
    """Une médiathèque montée en lecture seule est restaurée par un conteneur d'outil jamais démarré, puis retiré."""
    env.install(env.load("Musique", SIMPLE.replace('"cache:/cache"', '"cache:/music:ro"')), "musique")
    env.docker.files["nexus-musique-cache"] = b"A"
    b = env.run(env.c.post("/api/installs/musique/backup"))["result"]["backup"]
    env.docker.files["nexus-musique-cache"] = b"B"
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "musique"}))
    assert r["status"] == "done", r["error"]
    assert env.docker.files["nexus-musique-cache"] == b"A"
    assert not [c for c in env.docker.containers.values() if "nexus-tool-" in c["Name"]]
    web = next(c for c in env.docker.containers.values() if c["Name"] == "/nexus-musique-web")
    assert not next(m for m in web["Mounts"] if m["Destination"] == "/music")["RW"], "l'application garde un accès en lecture seule"
