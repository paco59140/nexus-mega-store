"""Corrections et fonctions de la V1.1.1 (agent réel, Docker simulé)."""
import json
import sqlite3
import time

import pytest
from conftest import SIMPLE, STACK
from nexus import app as nexus_app
from nexus import security
from nexus.backup import apply_pending_restore
from nexus.catalog import fetcher
from nexus.db import DB, MIGRATIONS
from nexus.models import Manifest, MountSpec, ServiceSpec
from nexus_agent.config import AgentConfig
from nexus_agent.models import ContainerCreate
from nexus_agent.policy import PolicyError, check_container, check_nested, check_subnet
from test_agent import ALL, CFG, bind, spec


# --- agent : refus définitifs ----------------------------------------------------
OPEN = AgentConfig(token="x" * 32, allowed_grants=ALL)


@pytest.mark.parametrize("dev", ["/dev/sda", "/dev/sda1:/dev/x", "/dev/nvme0n1", "/dev/md0", "/dev/dm-3", "/dev/mapper/vol", "/dev/disk/by-id/x", "/dev/mem", "/dev/kmsg", "/dev/loop0", "/dev/./sdb", "/dev/dri/../sdc", "/dev"])
def test_disques_et_memoire_jamais_accordes(dev):
    with pytest.raises(PolicyError):
        check_container(OPEN, spec(devices=[dev], grants=list(ALL)))


def test_peripheriques_ordinaires_toujours_possibles():
    check_container(OPEN, spec(devices=["/dev/dri:/dev/dri", "/dev/ttyUSB0", "/dev/net/tun"], grants=list(ALL)))


@pytest.mark.parametrize("cap", ["ALL", "SYS_MODULE", "cap_sys_rawio", "SYS_BOOT", "DAC_READ_SEARCH", "BPF", "MAC_ADMIN"])
def test_capacites_jamais_accordees(cap):
    with pytest.raises(PolicyError):
        check_container(OPEN, spec(cap_add=[cap], grants=list(ALL)))


@pytest.mark.parametrize("label", ["com.docker.compose.project", "traefik.enable", "com.centurylinklabs.watchtower.enable", "io.portainer.accesscontrol.public", "caddy"])
def test_etiquettes_d_autres_outils_refusees(label):
    with pytest.raises(PolicyError):
        check_container(CFG, spec(labels={label: "x"}))


# --- agent : dossiers imbriqués et liens ------------------------------------------
@pytest.mark.parametrize("mounts,others,bad", [
    ([("/a/data", True), ("/a/data/sub", True)], [], True), ([("/a/data", False), ("/a/data/sub", True)], [], False), ([("/a/data", True), ("/a/data2", True)], [], False), ([("/a/x", True), ("/a/x", True)], [], False),
    ([("/a/data/sub", False)], [("/a/data", True)], True), ([("/a/data", True)], [("/a/data/sub", False)], True)])
def test_dossiers_imbriques(mounts, others, bad):
    if bad:
        with pytest.raises(PolicyError):
            check_nested(mounts, others)
    else:
        check_nested(mounts, others)


def test_imbrication_entre_deux_conteneurs_refusee_par_l_agent(env):
    e = env.engine
    env.docker.images.setdefault("x:1", {"Id": "sha256:1", "User": ""})
    e.create_container(ContainerCreate(**{"instance": "app", "service": "a", "name": "nexus-app-a", "image": "x:1", **bind("/data/apps/app/data")}))
    with pytest.raises(PolicyError, match="imbriqués"):
        e.create_container(ContainerCreate(**{"instance": "app", "service": "b", "name": "nexus-app-b", "image": "x:1", **bind("/data/apps/app/data/sub")}))


def test_modele_imbrique_annonce_bloque():
    m = Manifest(key="x", name="x", services=[ServiceSpec(name="a", image="nginx:1", mounts=[MountSpec(kind="app", source="data", target="/d"), MountSpec(kind="app", source="data/sub", target="/s")])])
    r = security.analyse(m)
    assert "forbidden" in r["grants"] and security.state(m, r, None) == "blocked"


# --- agent : sous-réseaux ----------------------------------------------------------
@pytest.mark.parametrize("subnet,used,ok", [("10.213.5.0/24", [], True), ("10.214.0.0/24", [], False), ("192.168.1.0/24", [], False), ("10.213.5.0/24", ["10.213.4.0/22"], False), ("10.213.5.0/24", ["10.213.6.0/24", "fd00::/64"], True)])
def test_plage_de_nexus(subnet, used, ok):
    if ok:
        check_subnet(subnet, "10.213.0.0/16", used)
    else:
        with pytest.raises(PolicyError):
            check_subnet(subnet, "10.213.0.0/16", used)


def test_l_agent_refuse_un_reseau_qui_en_chevauche_un_autre(env):
    env.docker.networks["vieux"] = {"Id": "v" * 64, "Name": "vieux", "Labels": {}, "IPAM": {"Config": [{"Subnet": "10.213.8.0/22"}]}}
    with pytest.raises(Exception, match="chevauche"):
        env.s.agent.call("POST", "/v1/networks", {"instance": "app", "name": "nexus-app", "subnet": "10.213.9.0/24"})
    assert "nexus-app" not in env.docker.networks


# --- sauvegardes et retours en arrière -----------------------------------------------
def test_archive_et_manifeste_modifies_ensemble(env):
    env.install(env.load("Pile", STACK), "pile")
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    d = env.cfg.data_dir / "backups" / b
    f = next(d.glob("*.tar.gz"))
    f.write_bytes(f.read_bytes() + b"x")
    from nexus.backup import sha256
    m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    next(x for x in m["files"] if x["name"] == f.name)["sha256"] = sha256(f)
    (d / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    assert env.c.post(f"/api/backups/{b}/verify").status_code == 409


def test_restauration_et_retour_rates_ne_sont_jamais_une_reussite(env):
    env.install(env.load("Pile", STACK), "pile")
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    real = env.s.agent.import_
    env.s.agent.import_ = lambda *a: (_ for _ in ()).throw(RuntimeError("disque en panne"))
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile"}))
    assert r["status"] == "failed" and "RETOUR ARRIÈRE ÉCHOUÉ" in r["error"] and "rétabli" not in r["error"]
    x = env.c.get("/api/status").json()["broken"]
    assert [i["id"] for i in x] == ["pile"] and x[0]["backup"]
    env.s.agent.import_ = real  # la panne est réparée : la reprise au démarrage remet l'application
    from test_recovery import T
    env.s.backups.recover(T())
    assert not env.s.backups.broken() and env.docker.find("nexus-pile-app")["State"]["Running"]


def test_base_preparee_abimee_jamais_mise_en_service(tmp_path):
    (tmp_path / "nexus.db").write_bytes(b"actuelle")
    (tmp_path / "restore-pending.db").write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
    apply_pending_restore(tmp_path)
    assert (tmp_path / "nexus.db").read_bytes() == b"actuelle" and list(tmp_path.glob("restauration-refusee-*"))


def test_copie_avant_conversion_de_la_base(tmp_path):
    f = tmp_path / "nexus.db"
    c = sqlite3.connect(f, isolation_level=None)
    for m in MIGRATIONS[:4]:
        c.executescript(m)
    c.execute("PRAGMA user_version=4")
    c.execute("INSERT INTO settings VALUES('temoin','42')")
    c.close()
    db = DB(f)
    assert db.val("PRAGMA user_version") == len(MIGRATIONS) and db.setting("temoin") == 42
    db.conn.close()
    old = sqlite3.connect(tmp_path / f"nexus-avant-schema-{len(MIGRATIONS)}-depuis-4.db")
    assert old.execute("PRAGMA user_version").fetchone()[0] == 4 and old.execute("SELECT value FROM settings WHERE key='temoin'").fetchone()[0] == "42"
    old.close()


# --- catalogue -------------------------------------------------------------------------
def test_nouvelle_version_relit_les_sources(env, monkeypatch):
    env.load("Web Demo", SIMPLE)
    seen = []
    monkeypatch.setattr("nexus.api.catalog.sync_all", lambda s, t, ids: seen.append(ids) or {"ok": 1})
    assert nexus_app.unread(env.s)
    env.wait(nexus_app.catch_up(env.s))
    assert seen == [None]
    env.s.db.run("UPDATE sources SET last_sync=?", (time.time(),))
    assert nexus_app.catch_up(env.s) is None, "rien à relire : aucune lecture inutile à chaque démarrage"
    env.s.db.set_setting("catalog_version", "1.1.0")
    assert nexus_app.catch_up(env.s)


def test_git_utilise_l_adresse_verifiee(monkeypatch):
    monkeypatch.setattr(fetcher, "check_url", lambda u: (None, "exemple.org", 443, ["203.0.113.5"]))
    assert fetcher.pin("https://exemple.org/x.git") == ["-c", "http.curloptResolve=exemple.org:443:203.0.113.5"]


def test_comparateur_ne_devine_rien(env):
    env.load("Web Demo", SIMPLE)
    env.load("Pile", STACK)
    r = env.c.get("/api/catalog/compare", params={"ids": "web-demo,pile,web-demo,inconnue"}).json()
    assert [x["id"] for x in r] == ["web-demo", "pile"]
    assert r[0]["memory_measured"] is None and r[0]["lab"] is None and r[0]["containers"] == 1 and r[1]["containers"] > 1 and r[1]["dependencies"]


# --- journal, état court, conversations --------------------------------------------------
def test_un_refus_de_securite_est_journalise(env):
    env.docker.add_external("cible")
    assert env.c.post("/api/docker/containers/cible/stop").status_code == 403
    e = env.c.get("/api/security/events").json()
    assert e["refused_week"] >= 1 and any(x["target"] == "cible" or "cible" in x["target"] for x in e["refused"])


def test_activite_filtree(env):
    env.install(env.load("Web Demo", SIMPLE), "demo")
    a = env.c.get("/api/activity", params={"group": "install"}).json()
    assert a and {x["group"] for x in a} == {"install"}
    assert env.c.get("/api/activity", params={"since": time.time() + 60}).json() == [] and env.c.get("/api/activity", params={"group": "restore"}).json() == []


def test_etat_court(env):
    s = env.c.get("/api/status").json()
    assert s["docker"] is True and s["running"] == [] and s["version"] and s["broken"] == []
    d = env.c.get("/api/dashboard").json()["nexus"]
    assert d["schema"] == len(MIGRATIONS) and d["last_backup"] is None


def test_conversations_privees_et_chiffrees(env):
    env.s.ai.chat = lambda *a, **k: iter([{"type": "text", "text": "réponse-témoin"}, {"type": "done"}])
    r = env.c.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "question-témoin"}], "conversation": "new"})
    assert r.status_code == 200
    c = env.c.get("/api/ai/conversations").json()[0]
    m = env.c.get(f"/api/ai/conversations/{c['id']}").json()["messages"]
    assert [x["content"] for x in m] == ["question-témoin", "réponse-témoin"]
    raw = sqlite3.connect(env.cfg.data_dir / "nexus.db")
    assert "témoin" not in str(raw.execute("SELECT * FROM messages").fetchall() + raw.execute("SELECT title FROM conversations").fetchall())
    raw.close()
    autre = env.as_role("viewer")
    assert autre.get(f"/api/ai/conversations/{c['id']}").status_code == 404 and autre.delete(f"/api/ai/conversations/{c['id']}").status_code == 404
    assert autre.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "x"}], "conversation": c["id"]}).status_code == 404
    assert env.c.delete(f"/api/ai/conversations/{c['id']}").status_code == 200 and env.c.get("/api/ai/conversations").json() == []


def test_ports_libres(env):
    r = env.c.get("/api/docker/ports/free").json()
    assert len(r["free"]) == 12 and all(r["range"][0] <= p <= r["range"][1] for p in r["free"])
