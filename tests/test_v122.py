"""V1.2.2, choix libre du dossier des données. Docker et la copie sont simulés ici."""
import json

import pytest
from conftest import SIMPLE, V
from nexus_agent import policy
from nexus_agent.config import AgentConfig

FREE = AgentConfig(token="x" * 32, apps_root="/srv/docker/nexus-mega-store/apps", bind_free=True)
KEY = "web:/data"



@pytest.fixture
def libre(make_env):
    e = make_env()
    e.engine.cfg.bind_free = True
    return e


def source(e, name="nexus-web-web"):
    return next(m["Source"] for m in e.docker.find(name)["Mounts"] if m["Destination"] == "/data")


def move(e, path, mode="copy", key=KEY):
    return e.run(e.c.post("/api/installs/web/folder", json={"key": key, "path": path, "mode": mode}))


# --- ce qui reste interdit ------------------------------------------------------
@pytest.mark.parametrize("p", ["/", "/etc", "/etc/ssh", "/root/.ssh", "/var/lib/docker", "/usr/local", "/boot/x", "/volume3", "/volume1", "/srv/docker", "/srv/docker/nexus-portail", "/srv/docker/nexus-mega-store", "/srv/docker/nexus-mega-store/apps/autre",
                               "/volume3/@docker/x", "/volume1/@home", "/home/moi/.ssh", "/volume1/#recycle", "/DATA/AppData/x", "/mnt/disque/Docker", "/volume1/lost+found", "/volume1/Projets/../../etc", "relatif", "/volume1/a\0b"])
def test_dossiers_toujours_interdits(p):
    with pytest.raises(policy.PolicyError):
        policy.share_root(FREE, p)


@pytest.mark.parametrize("p,r", [("/volume1/Projets", "/volume1/Projets"), ("/volume1/Projets/openhands", "/volume1/Projets"), ("/mnt/disque/films", "/mnt/disque"), ("/home/moi/donnees", "/home/moi"), ("/DATA/Media/x", "/DATA/Media")])
def test_choix_libre(p, r):
    assert policy.share_root(FREE, p) == r


def test_liste_imposee_ou_aucun(monkeypatch):
    monkeypatch.setenv("NEXUS_AGENT_TOKEN", "x" * 32)
    for v, free, roots in (("", True, []), ("aucun", False, []), ("/volume2/Multimedia", False, ["/volume2/Multimedia"])):
        monkeypatch.setenv("NEXUS_AGENT_BIND_ROOTS", v)
        c = AgentConfig.from_env()
        assert (c.bind_free, c.bind_roots) == (free, roots)
        if not free:
            with pytest.raises(policy.PolicyError):
                policy.share_root(c, "/volume1/Projets")


def test_dossier_de_docker_refuse(libre):
    get = libre.engine.d.get
    libre.engine.d.get = lambda p, **k: {**get(p, **k), "DockerRootDir": "/mnt/disque/moteur"} if p == "/info" else get(p, **k)
    for p in ("/mnt/disque/moteur/volumes", "/mnt/disque"):
        assert not libre.engine.folder_check(p, "web")["ok"]


# --- installation ----------------------------------------------------------------
def test_installation_dans_un_dossier_choisi(libre):
    t = libre.load("Web", SIMPLE)
    p = libre.c.post("/api/installs/plan", json={"template_id": t, "values": V, "paths": {KEY: "/volume1/Projets/web"}}).json()
    assert p["ok"] and any("modifier et effacer" in c["text"] for c in p["checks"])
    assert not libre.c.post("/api/installs/plan", json={"template_id": t, "values": V, "paths": {KEY: "/etc"}}).json()["ok"]
    libre.docker.dossier["ensure"] = {"made": ["web"], "empty": True}
    assert libre.install(t, "web", paths={KEY: "/volume1/Projets/web"})["status"] == "done"
    assert source(libre) == "/volume1/Projets/web"
    b = libre.run(libre.c.post("/api/installs/web/backup"))["result"]["backup"]
    assert libre.c.get(f"/api/backups/{b}/simulate").json()["excluded"] == []  # dossier vide au départ : données de l'application, sauvegardées


def test_dossier_deja_rempli_hors_des_sauvegardes(libre):
    libre.docker.dossier["ensure"] = {"made": [], "empty": False}
    assert libre.install(libre.load("Web", SIMPLE), "web", paths={KEY: "/volume1/Projets"})["status"] == "done"
    b = libre.run(libre.c.post("/api/installs/web/backup"))["result"]["backup"]
    assert libre.c.get(f"/api/backups/{b}/simulate").json()["excluded"] == ["/volume1/Projets"]


def test_autre_service_signale(libre):
    libre.docker.add_external("jellyfin", mounts=[{"Type": "bind", "Source": "/volume2/Multimedia", "Destination": "/m", "RW": True}])
    p = libre.c.post("/api/installs/plan", json={"template_id": libre.load("Web", SIMPLE), "values": V, "paths": {KEY: "/volume2/Multimedia"}}).json()
    assert p["ok"] and any("jellyfin" in c["text"] for c in p["checks"])


def test_roles(libre):
    libre.install(libre.load("Web", SIMPLE), "web")
    op = libre.as_role("operator")
    assert op.post("/api/folders", json={"path": ""}).status_code == 403
    for u in ("folder", "folder/check"):
        assert op.post(f"/api/installs/web/{u}", json={"key": KEY, "path": "/volume1/x"}).status_code == 403


def test_parcourir_cache_les_dossiers_proteges(libre):
    libre.docker.dossier["folders"] = {"folders": ["@docker", "docker", ".cache", "Projets", "nexus"]}
    assert libre.c.post("/api/folders", json={"path": "/volume3"}).json()["folders"] == ["/volume3/Projets", "/volume3/nexus"]
    libre.docker.dossier["folders"] = {"folders": ["etc", "volume1", "root", "tmp"]}
    assert libre.c.post("/api/folders", json={"path": ""}).json()["folders"] == ["/volume1"]
    for p in ("/etc", "/srv/docker", "/root"):
        assert libre.c.post("/api/folders", json={"path": p}).status_code == 403
    assert not [c for c in libre.docker.containers.values() if "nexus-tool" in c["Name"]]


# --- application installée ----------------------------------------------------------
def test_deplacer_puis_revenir(libre):
    e = libre
    assert e.install(e.load("Web", SIMPLE), "web")["status"] == "done"
    old = source(e)
    c = e.c.post("/api/installs/web/folder/check", json={"key": KEY, "path": "/volume1/Projets/web"}).json()
    assert c["ok"] and source(e) == old
    r = move(e, "/volume1/Projets/web/")
    assert r["status"] == "done", r["error"]
    assert source(e) == "/volume1/Projets/web" and r["result"]["kept"] == old
    modes = [x[0] for x in e.docker.dossiers]
    assert "copy" in modes and modes.index("copy") < modes.index("finish") and "undo" not in modes
    p = e.c.get("/api/installs/web").json()["plan"]
    assert p["options"]["paths"] == {KEY: "/volume1/Projets/web"} and p["options"]["saved_paths"] == [KEY]
    assert not [x for x in e.docker.calls if x[0] == "DELETE" and "volumes" in x[1]]
    e.docker.files["/volume1/Projets/web"] = b"A"
    b = e.run(e.c.post("/api/installs/web/backup"))["result"]["backup"]
    e.docker.files["/volume1/Projets/web"] = b"B"
    r = e.run(e.c.post(f"/api/backups/{b}/restore", json={"confirm": "web", "only": [KEY]}))  # le faux Docker confond deux montages de même parent
    assert r["status"] == "done", r["error"]
    assert e.docker.files["/volume1/Projets/web"] == b"A" and "aside" in [x[0] for x in e.docker.dossiers]
    r = move(e, "")
    assert r["status"] == "done", r["error"]
    assert source(e) == old and e.c.get("/api/installs/web").json()["plan"]["options"]["paths"] == {}


def test_echec_revient_a_l_ancien_dossier(libre):
    e = libre
    e.install(e.load("Web", SIMPLE), "web")
    old = source(e)
    for mode, bad in (("copy", {"error": "plus de place sur le disque"}), ("finish", {"error": "x"})):
        e.docker.dossiers.clear()
        e.docker.dossier = {mode: bad}
        r = move(e, "/volume1/Projets/web")
        assert r["status"] == "failed" and "annulé" in r["error"]
        assert source(e) == old and e.docker.find("nexus-web-web")["State"]["Running"]
        assert "undo" in [x[0] for x in e.docker.dossiers] and not e.s.db.all("SELECT * FROM pending_ops")
    assert e.c.get("/api/installs/web").json()["plan"]["options"]["paths"] == {}


def test_refus_avant_tout_arret(libre):
    e = libre
    e.install(e.load("Web", SIMPLE), "web")
    old = source(e)
    e.docker.dossier["look"] = {"exists": True, "empty": False, "entries": 3, "free": 100 << 30, "files": 1, "bytes": 1, "uid": 1000, "gid": 1000}
    e.docker.calls.clear()
    for p, mode in (("/volume1/Projets", "copy"), ("/etc", "use"), ("/srv/docker/autre", "use"), (old, "copy"), (old + "/sous", "copy"), ("/data/apps/autre/d", "use"), ("projets", "use")):
        c = e.c.post("/api/installs/web/folder/check", json={"key": KEY, "path": p, "mode": mode}).json()
        assert not c["ok"] and c["error"], p
        assert move(e, p, mode)["status"] == "failed"
    e.docker.dossier["look"] |= {"free": 10}
    e.docker.dossier["look"] |= {"exists": False, "empty": True}
    assert "place insuffisante" in e.c.post("/api/installs/web/folder/check", json={"key": KEY, "path": "/volume1/x/y"}).json()["error"]
    assert source(e) == old and e.docker.find("nexus-web-web")["State"]["Running"]
    assert not [x for x in e.docker.calls if x[1].endswith("/stop")]


def test_contenu_existant_utilise_sans_copie(libre):
    e = libre
    e.install(e.load("Web", SIMPLE), "web")
    e.docker.dossiers.clear()
    e.docker.dossier["look"] = {"exists": True, "empty": False, "entries": 3, "free": 1, "files": 1, "bytes": 1, "uid": 1000, "gid": 1000}
    r = move(e, "/volume1/Projets", "use")
    assert r["status"] == "done", r["error"]
    assert source(e) == "/volume1/Projets" and not {"copy", "prepare", "undo", "aside", "ensure"} & {x[0] for x in e.docker.dossiers}
    b = e.run(e.c.post("/api/installs/web/backup"))["result"]["backup"]
    assert e.c.get(f"/api/backups/{b}/simulate").json()["excluded"] == ["/volume1/Projets"]


def test_coupure_pendant_le_changement(libre):
    e = libre
    e.install(e.load("Web", SIMPLE), "web")
    old = source(e)
    e.s.db.run("INSERT INTO pending_ops VALUES('web','move',?,0)", (json.dumps({"source": old, "target": "/volume1/x/web", "mode": "copy", "run": True}),))
    e.agent_client.delete("/v1/containers/nexus-web-web")
    t = e.s.tasks.submit("startup", "reprise", lambda t: (e.s.backups.recover(t), e.s.dossiers.recover(t)) and None)
    assert e.wait(t)["status"] == "done"
    assert source(e) == old and e.docker.find("nexus-web-web")["State"]["Running"] and not e.s.db.all("SELECT * FROM pending_ops")
    assert "undo" in [x[0] for x in e.docker.dossiers]


def test_agent_refuse_les_dossiers_d_une_autre_application(libre):
    e = libre
    t = e.load("Web", SIMPLE)
    e.install(t, "web")
    e.install(t, "deux")
    a = e.agent_client
    autre = source(e, "nexus-deux-web")
    for act in ("look", "copy", "undo"):
        assert a.post(f"/v1/apps/web/folder/{act}", json={"source": autre, "target": "/volume1/x/y"}).status_code == 403, act
        assert a.post(f"/v1/apps/web/folder/{act}", json={"source": source(e), "target": "/etc/x"}).status_code == 403, act
    assert a.post("/v1/apps/web/folder/copy", json={"source": source(e), "target": "/volume1/x/y"}).status_code == 403  # application en marche
    for act in ("aside", "finish"):
        assert a.post(f"/v1/apps/web/folder/{act}", json={"source": "/x/y", "target": "/volume1/x/y"}).status_code == 403, act
    assert a.post("/v1/apps/web/folder/ensure", json={"target": "/srv/docker/x"}).status_code == 403


STACK2 = """
services:
  web:
    image: nginx:1.29-alpine
    volumes: ["./a:/a", "./b:/b"]
"""


def test_dossiers_imbriques_annonces_avant(libre):
    t = libre.load("Deux", STACK2)
    p = libre.c.post("/api/installs/plan", json={"template_id": t, "values": V, "paths": {"web:/a": "/volume1/x", "web:/b": "/volume1/x/b"}}).json()
    assert not p["ok"] and any("l'un dans l'autre" in c["text"] for c in p["checks"])
    assert libre.install(t, "web", paths={"web:/a": "/volume1/x"})["status"] == "done"
    libre.docker.dossier["look"] = {"exists": True, "empty": False, "entries": 3, "free": 100 << 30, "files": 1, "bytes": 1, "uid": 1000, "gid": 1000}
    q = lambda k, p, m: libre.c.post("/api/installs/web/folder/check", json={"key": k, "path": p, "mode": m}).json()  # noqa: E731
    assert "l'un dans l'autre" in q("web:/b", "/volume1/x/b", "use")["error"]
    assert q("web:/a", "/volume1/x/plus", "use")["ok"] and not q("web:/a", "/volume1/x/plus", "copy")["ok"]  # sans copie, l'ancien dossier n'est plus utilisé
