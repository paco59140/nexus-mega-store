"""Plan réseau automatique, calculé sans Docker."""
import pytest
from conftest import STACK
from nexus import netplan


def svc(name, image="demo/x:1", env=None, **k):
    return {"instance": "app", "service": name, "name": f"nexus-app-{name}", "image": image, "network": "nexus-app", "aliases": [name], "hostname": "", "environment": env or {}, "command": None, "entrypoint": None, "mounts": [], "ports": [], **k}


def flows(services, depends=None, files=(), exposed=None):
    return {(f["source"], f["target"], f["port"]) for f in netplan.analyse(services, depends or {}, list(files), exposed)["flows"]}


@pytest.mark.parametrize("env,image,want", [
    ({"DATABASE_URL": "postgres://u:p@db/base"}, "postgres:17", 5432), ({"DATABASE_URL": "postgres://u:p@db:6000/base"}, "postgres:17", 6000), ({"DB_HOST": "db"}, "mariadb:11", 3306), ({"DB_HOST": "db", "DB_PORT": "3307"}, "mariadb:11", 3307),
    ({"REDIS_HOST": "db"}, "valkey/valkey:8", 6379), ({"API": "http://db:8080/v1"}, "demo/api:1", 8080), ({"MONGO": "mongodb://db"}, "mongo:8", 27017), ({"X_ADDR": "db:9999"}, "demo/x:1", 9999)])
def test_port_trouve_dans_le_modele(env, image, want):
    assert flows([svc("web", env=env), svc("db", image)]) == {("web", "db", want)}


def test_un_mot_isole_n_est_pas_une_adresse():
    assert flows([svc("web", env={"DB_NAME": "app", "TITLE": "the app of db", "DB_USER": "db", "POSTGRES_DB": "app", "URL": "https://db.example.org/x"}), svc("db", "demo/y:1"), svc("app", "demo/z:1")]) == set()


def test_dependance_sans_adresse_ecrite():
    assert flows([svc("web"), svc("db", "postgres:17")], {"web": {"db": "service_healthy"}}) == {("web", "db", 5432)}
    a = netplan.analyse([svc("web"), svc("x", "demo/inconnu:1")], {"web": {"x": "service_started"}}, [])
    assert not a["flows"] and "aucun port n'est connu" in a["notes"][0]
    assert flows([svc("web"), svc("x", "demo/inconnu:1")], {"web": {"x": "service_started"}}, exposed={"demo/inconnu:1": ["7000/tcp", "7001/udp"]}) == {("web", "x", 7000)}


def test_tache_ponctuelle_et_reseau_absent():
    assert flows([svc("web"), svc("init")], {"web": {"init": "service_completed_successfully"}}) == set()
    assert flows([svc("web", env={"DB_HOST": "db"}), svc("db", "postgres:17", network="")]) == set()


def test_fichier_de_configuration():
    m = [{"type": "bind", "source": "/apps/app/nginx.conf", "target": "/etc/nginx.conf"}]
    f = [{"path": "nginx.conf", "content": "proxy_pass http://api:3000;"}]
    assert flows([svc("web", mounts=m), svc("api")], files=f) == {("web", "api", 3000)}
    assert flows([svc("web"), svc("api")], files=f) == set()


def test_sortie_internet():
    s = [svc("web"), svc("db", "postgres:17"), svc("cache", "redis:8")]
    assert netplan.egress(s, "https", [], []) == [{"service": "web", "protocol": "tcp", "port": 443}]
    assert netplan.egress(s, "none", [587], [("web", 587)]) == []
    assert [e["port"] for e in netplan.egress(s, "web", [993], [("web", 587)])] == [80, 443, 993, 587]
    assert netplan.analyse([svc("web", env={"SMTP_HOST": "smtp.example.org", "SMTP_PORT": "587"})], {}, [])["mail"] == [("web", 587)]


def test_adresses_fixes():
    assert netplan.addresses("10.213.4.0/24", [svc("a"), svc("b", network=""), svc("c")]) == {"a": "10.213.4.10", "c": "10.213.4.11"}


def test_installation_avec_et_sans_gardien(env):
    import json
    import time
    t = env.load("Pile", STACK)
    env.s.db.set_setting("firewall_report", {"chain_present": True})
    p = env.c.post("/api/installs/plan", json={"template_id": t, "instance": "pile"}).json()
    assert p["net"]["flows"] == [{"source": "app", "target": "db", "protocol": "tcp", "port": 5432, "why": "variable DB_HOST", "proof": "port documenté de l'image"}]
    assert any(c["code"] == "firewall" and c["level"] == "warn" for c in p["checks"])
    from pathlib import Path
    g = Path(env.engine.cfg.guard_dir)
    g.mkdir()
    (g / "etat.json").write_text(json.dumps({"checked": time.time(), "seq": 10**6, "ok": True}))
    p = env.c.post("/api/installs/plan", json={"template_id": t, "instance": "pile", "internet": "none"}).json()
    assert p["net"]["egress"] == [] and any(c["code"] == "firewall" and c["level"] == "ok" for c in p["checks"])
    r = env.install(t, "pile")
    assert r["status"] == "done", r["error"]
    sent = json.loads(env.engine.firewall.file.read_text())["apps"][0]
    assert [(f["from_service"], f["to_service"], f["port"]) for f in sent["flows"]] == [("app", "db", 5432)]
    assert env.docker.find("nexus-pile-db")["NetworkSettings"]["Networks"]["nexus-pile"]["IPAMConfig"] == {"IPv4Address": p["services"][0]["ip"]}
    assert "règles de l'application en place" in json.dumps(env.s.tasks.logs(r["id"]), ensure_ascii=False)
    (g / "etat.json").write_text(json.dumps({"checked": time.time() - 900, "seq": 1, "ok": True}))
    assert not env.s.guard.firewall()["active"]


def test_application_de_la_v1_reprise(env):
    import json
    env.install(env.load("Pile", STACK), "pile")
    r = env.s.installer.row("pile")
    plan = json.loads(r["plan"])
    del plan["net"]
    env.s.db.run("UPDATE installs SET plan=?", (json.dumps(plan),))
    env.engine.reg.data["flows"].clear()
    env.s.installer.sync_network(lambda *a: None)
    assert env.s.guard.firewall()["apps"] == [{"instance": "pile", "flows": 1, "egress": 1}]


def test_adresse_hors_du_reseau_refusee(env):
    from nexus.agent import AgentError
    from test_agent import spec
    a = env.s.agent
    a.call("POST", "/v1/networks", {"instance": "app", "name": "nexus-app", "subnet": "10.213.1.0/24"})
    for ip in ("10.213.2.5", "192.168.1.1", "10.213.1.1", "10.213.1.255", "x"):
        with pytest.raises(AgentError) as e:
            a.call("POST", "/v1/containers", {**spec().model_dump(), "network": "nexus-app", "ip": ip})
        assert e.value.status == 403


def test_adresse_gardee_dans_le_programme():
    """Immich joint son service d'apprentissage à une adresse absente du modèle."""
    web = svc("immich", "ghcr.io/immich-app/immich-server:v3", ports=[{"container": 2283, "host": 2283, "protocol": "tcp"}])
    ml = svc("ml", "ghcr.io/immich-app/immich-machine-learning:v3")
    assert flows([web, ml]) == {("immich", "ml", 3003)}
    # Un deuxième conteneur de la même image est un travailleur : il ne reçoit pas de connexion.
    assert flows([web, svc("worker", web["image"])], exposed={web["image"]: ["2283/tcp"]}) == set()
    # Port inconnu : rien n'est ouvert, et le plan le dit.
    a = netplan.analyse([web, svc("aide", "demo/aide:1")], {}, [])
    assert not a["flows"] and any("n'est joint par aucun service" in n for n in a["notes"])
