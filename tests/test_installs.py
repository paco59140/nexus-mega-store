"""Moteur d'installation, sauvegardes, mises à jour : vrais moteurs, Docker simulé."""
import json
import time

import nexus.updates as updates
import pytest
from conftest import SIMPLE, STACK, SourceTree, V


def snapshot(env):
    d = env.docker
    return (sorted(c["Name"] for c in d.containers.values()), sorted(d.networks), sorted(d.volumes), sorted(p.name for p in (env.fs / "data/apps").iterdir()))


def test_simple_app(env):
    r = env.install(env.load("Web Demo", SIMPLE), "web")
    assert r["status"] == "done", r["error"]
    i = env.c.get("/api/installs/web").json()
    assert i["status"] == "running" and i["url"] == "http://127.0.0.1:8080/" and i["report"]["level"] == "verified"
    c = env.docker.find("nexus-web-web")
    assert c["HostConfig"]["NetworkMode"] == "nexus-web" and not c["HostConfig"]["Privileged"]
    pw = next(e for e in c["Config"]["Env"] if e.startswith("APP_PASSWORD=")).split("=", 1)[1]
    assert len(pw) >= 16
    assert pw not in json.dumps(r) and pw not in env.c.get("/api/installs/web").text and pw not in env.c.get("/api/installs/web/compose").text
    assert env.c.get("/api/installs/web/secrets").json()[0]["value"] == pw
    assert any(a["action"] == "consultation des secrets" for a in env.c.get("/api/audit").json())
    assert env.c.get("/api/catalog/meta").json()["counts"]["tested"] == 1


def test_stack_order_and_network(env):
    r = env.install(env.load("Pile", STACK), "pile")
    assert r["status"] == "done", r["error"]
    starts = [p for m, p in env.docker.calls if m == "POST" and p.endswith("/start")]
    db = env.docker.find("nexus-pile-db")
    assert starts[0].split("/")[2] in (db["Id"], "nexus-pile-db")
    assert not db["HostConfig"]["PortBindings"]
    assert "nexus-pile-dbdata" in env.docker.volumes


def test_port_conflicts(env):
    env.docker.add_external("nextcloud", ports={8080: 80})
    env.docker.add_external("arrete", ports={8081: 80}, state="exited")
    t = env.load("Web", SIMPLE)
    p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V}).json()
    assert p["ports"][0]["host"] == 8082 and "nextcloud" in p["ports"][0]["note"]
    for port in (8080, 8081, 5678, 8000):  # Docker actif, Docker arrêté, configuration, système
        p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V, "ports": {"web/80/tcp": port}}).json()
        assert not p["ok"] and any(c["code"] == "ports" and c["level"] == "error" for c in p["checks"]), port


def test_plan_changes_nothing(env):
    t = env.load("Web", SIMPLE)
    before = snapshot(env)
    n = len([c for c in env.docker.calls if c[0] != "GET"])
    assert env.c.post("/api/installs/plan", json={"template_id": t, "values": V}).json()["ok"]
    assert snapshot(env) == before and n == len([c for c in env.docker.calls if c[0] != "GET"])


def test_subnet_avoids_existing(env):
    env.docker.networks["vieux"] = {"Id": "v" * 64, "Name": "vieux", "Labels": {}, "IPAM": {"Config": [{"Subnet": "10.213.0.0/23"}]}}
    env.install(env.load("Web", SIMPLE), "web")
    assert env.docker.networks["nexus-web"]["IPAM"]["Config"][0]["Subnet"] == "10.213.2.0/24"


@pytest.mark.parametrize("kind", ["pull", "crash", "unhealthy"])
def test_failure_rolls_back_only_new_resources(env, kind):
    env.docker.add_external("jellyfin")
    env.docker.volumes["perso"] = {"Name": "perso", "Labels": None}
    before = snapshot(env)
    t = env.load("Pile", STACK)
    {"pull": env.docker.fail_pull, "crash": env.docker.crash, "unhealthy": env.docker.unhealthy}[kind].add("demo/app:2.0" if kind != "unhealthy" else "postgres:17")
    r = env.install(t, "pile")
    assert r["status"] == "failed" and r["error"]
    assert snapshot(env) == before
    assert env.c.get("/api/installs").json() == [] and env.s.db.val("SELECT COUNT(*) FROM port_reservations") == 0
    assert env.c.get("/api/catalog/meta").json()["counts"]["tested"] == 0


def test_cancel(env):
    before = snapshot(env)
    env.docker.unhealthy.add("postgres:17")
    env.s.installer.health_timeout = 30
    t = env.load("Pile", STACK)
    p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V, "instance": "pile"}).json()
    tid = env.c.post("/api/installs", json={"template_id": t, "values": V, "instance": "pile", "fingerprint": p["fingerprint"]}).json()["task"]
    while not env.docker.find("nexus-pile-db"):
        time.sleep(0.02)
    assert env.c.post(f"/api/tasks/{tid}/cancel").status_code == 200
    assert env.wait(tid)["status"] == "cancelled" and snapshot(env) == before


def test_stale_plan_is_refused(env):
    t = env.load("Web", SIMPLE)
    p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V, "instance": "web"}).json()
    env.docker.add_external("nouveau", ports={8080: 80})
    r = env.run(env.c.post("/api/installs", json={"template_id": t, "values": V, "instance": "web", "fingerprint": p["fingerprint"]}))
    assert r["status"] == "failed" and "changé" in r["error"]


def test_crash_recovery(env):
    before = snapshot(env)
    t = env.load("Web", SIMPLE)
    m, tpl = env.s.catalog.template(t)
    plan, vals = env.s.planner.build(m, {"instance": "web", "values": V})
    env.s.db.run("INSERT INTO installs(id,name,manifest,plan,secrets,status,created,updated) VALUES('web','w',?,?,?,'installing',0,0)", (m.model_dump_json(), json.dumps(plan), json.dumps(vals)))
    env.s.agent.call("POST", "/v1/networks", {"instance": "web", **plan["network"]})
    env.s.installer._journal("web", "network", "nexus-web")
    env.s.installer.recover(lambda *a: None)
    assert snapshot(env) == before and not env.s.db.val("SELECT 1 FROM installs")


def test_existing_data_needs_consent(env):
    t = env.load("Web", SIMPLE)
    env.install(t, "web")
    pw = env.s.db.val("SELECT secrets FROM installs")
    assert env.run(env.c.request("DELETE", "/api/installs/web", json={}))["status"] == "done"
    assert "nexus-web-cache" in env.docker.volumes and (env.fs / "data/apps/web/data").exists() and not env.docker.find("nexus-web-web")
    p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V, "instance": "web"}).json()
    assert not p["ok"] and any(c["code"] == "data" for c in p["checks"])
    assert env.install(t, "web", reuse_data=True)["status"] == "done"
    assert env.s.db.val("SELECT secrets FROM installs") == pw


def test_reuse_failure_keeps_data(env):
    t = env.load("Web", SIMPLE)
    env.install(t, "web")
    env.run(env.c.request("DELETE", "/api/installs/web", json={}))
    env.docker.crash.add("demo/web:1.0")
    assert env.install(t, "web", reuse_data=True)["status"] == "failed"
    assert "nexus-web-cache" in env.docker.volumes and (env.fs / "data/apps/web/data").exists()
    assert env.s.db.val("SELECT status FROM installs") == "removed"


def test_uninstall_with_data_needs_exact_name(env):
    env.docker.volumes["perso"] = {"Name": "perso", "Labels": None}
    env.install(env.load("Web", SIMPLE), "web")
    assert env.c.request("DELETE", "/api/installs/web", json={"delete_data": True, "confirm": "oui"}).status_code == 422
    assert env.run(env.c.request("DELETE", "/api/installs/web", json={"delete_data": True, "confirm": "web"}))["status"] == "done"
    assert list(env.docker.volumes) == ["perso"] and not (env.fs / "data/apps/web").exists()


def test_stop_start_restart(env):
    env.install(env.load("Pile", STACK), "pile")
    for a, s in (("stop", "stopped"), ("start", "running"), ("restart", "running")):
        assert env.run(env.c.post(f"/api/installs/pile/{a}"))["status"] == "done"
        assert env.c.get("/api/installs").json()[0]["status"] == s


def test_grants_flow(make_env):
    env = make_env(grants={"host_network"})
    t = env.load("Hote", "services: {a: {image: 'x/a:1', network_mode: host}}")
    d = env.load("Prive", "services: {a: {image: 'x/b:1', privileged: true}}")
    p = env.c.post("/api/installs/plan", json={"template_id": t, "values": V}).json()
    assert not p["ok"] and p["checks"][-1]["level"] and any(c["code"] == "grant" for c in p["checks"])
    op = env.as_role("operator")
    assert op.post("/api/installs/plan", json={"template_id": t, "values": V, "grants": ["host_network"]}).status_code == 403
    assert env.install(t, "hote", grants=["host_network"])["status"] == "done"
    assert not env.c.post("/api/installs/plan", json={"template_id": d, "grants": ["privileged"]}).json()["ok"]


def test_custom_path(make_env):
    env = make_env(bind_roots=["/volume3/media"])
    t = env.load("Web", SIMPLE)
    for bad in ("/etc", "/volume3/media/../docker", "/volume3/mediax"):
        assert not env.c.post("/api/installs/plan", json={"template_id": t, "values": V, "paths": {"web:/data": bad}}).json()["ok"]
    env.docker.dossier["ensure"] = {"made": [], "empty": False}  # dossier personnel déjà rempli : hors des sauvegardes
    assert env.install(t, "web", paths={"web:/data": "/volume3/media/docs"})["status"] == "done"
    assert any(m["Source"] == "/volume3/media/docs" for m in env.docker.find("nexus-web-web")["Mounts"])
    b = env.run(env.c.post("/api/installs/web/backup"))["result"]["backup"]
    assert env.c.get(f"/api/backups/{b}/simulate").json()["excluded"] == ["/volume3/media/docs"]


# --- sauvegardes --------------------------------------------------------------
def test_backup_restore_roundtrip(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"version A"
    r = env.run(env.c.post("/api/installs/pile/backup"))
    assert r["status"] == "done", r["error"]
    b = r["result"]["backup"]
    assert env.docker.find("nexus-pile-db")["State"]["Running"]
    env.docker.files["nexus-pile-dbdata"] = b"version B"
    before = snapshot(env)
    assert env.c.get(f"/api/backups/{b}/simulate").json()["verified"] and snapshot(env) == before
    assert env.c.post(f"/api/backups/{b}/restore", json={"confirm": "x"}).status_code == 422
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile"}))
    assert r["status"] == "done", r["error"]
    assert env.docker.files["nexus-pile-dbdata"] == b"version A" and env.docker.find("nexus-pile-app")["State"]["Running"]
    assert any(x["reason"] == "avant restauration" for x in env.c.get("/api/backups").json()["items"])


def test_restore_after_full_uninstall(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"precieux"
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    env.run(env.c.request("DELETE", "/api/installs/pile", json={"delete_data": True, "confirm": "pile"}))
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile"}))
    assert r["status"] == "done", r["error"]
    assert env.docker.files["nexus-pile-dbdata"] == b"precieux" and env.c.get("/api/installs").json()[0]["status"] == "running"


def test_selective_restore(env):
    env.install(env.load("Web", SIMPLE), "web")
    env.docker.files["nexus-web-cache"], env.docker.files["/data/apps/web/data"] = b"c1", b"d1"
    b = env.run(env.c.post("/api/installs/web/backup"))["result"]["backup"]
    env.docker.files["nexus-web-cache"], env.docker.files["/data/apps/web/data"] = b"c2", b"d2"
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "web", "only": ["web:/data"]}))
    assert r["status"] == "done", r["error"]
    assert env.docker.files["/data/apps/web/data"] == b"d1" and env.docker.files["nexus-web-cache"] == b"c2"


def test_failed_restore_returns_to_previous_state(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.files["nexus-pile-dbdata"] = b"A"
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    env.docker.files["nexus-pile-dbdata"] = b"B"
    real, n = env.s.agent.import_, []

    def flaky(*a):
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("disque plein")
        return real(*a)
    env.s.agent.import_ = flaky
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile"}))
    assert r["status"] == "failed" and "état précédent rétabli" in r["error"]
    assert env.docker.files["nexus-pile-dbdata"] == b"B" and env.docker.find("nexus-pile-app")["State"]["Running"]


def test_failed_backup_restarts_the_app(env):
    env.install(env.load("Pile", STACK), "pile")
    env.s.agent.export = lambda *a: (_ for _ in ()).throw(RuntimeError("disque plein"))
    assert env.run(env.c.post("/api/installs/pile/backup"))["status"] == "failed"
    assert env.docker.find("nexus-pile-app")["State"]["Running"] and env.c.get("/api/backups").json()["items"] == []
    assert not list((env.cfg.data_dir / "backups").iterdir())


def test_tampered_backup_is_refused(env):
    env.install(env.load("Pile", STACK), "pile")
    b = env.run(env.c.post("/api/installs/pile/backup"))["result"]["backup"]
    f = next((env.cfg.data_dir / "backups" / b).glob("*.tar.gz"))
    f.write_bytes(f.read_bytes() + b"x")
    assert env.c.post(f"/api/backups/{b}/verify").status_code == 409
    assert env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "pile"}))["status"] == "failed"
    assert env.docker.find("nexus-pile-app")["State"]["Running"]


def test_nexus_backup_and_restore(env, tmp_path):
    from nexus.app import make_services
    b = env.run(env.c.post("/api/backups/nexus"))["result"]["backup"]
    env.as_role("viewer")
    assert len(env.c.get("/api/users").json()) == 2
    r = env.run(env.c.post(f"/api/backups/{b}/restore", json={"confirm": "nexus"}))
    assert r["result"]["restart_required"]
    env.s.db.conn.close()
    import gc
    pend = env.cfg.data_dir / "restore-pending.db"
    assert pend.exists()
    # Windows verrouille la base ouverte par les autres fils : on rejoue le démarrage sur une copie.
    import shutil
    d = tmp_path / "rejeu"
    d.mkdir()
    shutil.copy(pend, d / "restore-pending.db")
    (d / "nexus.db").write_bytes(b"ancienne")
    gc.collect()
    env.cfg.data_dir = d
    s = make_services(env.cfg, env.s.agent)
    assert s.db.val("SELECT COUNT(*) FROM users") == 1 and list(d.glob("nexus-avant-restauration-*.db"))


def test_schedule_and_retention(env):
    env.install(env.load("Pile", STACK), "pile")
    assert env.c.put("/api/schedules/pile", json={"every_hours": 24, "keep": 2}).status_code == 200
    env.run(env.c.post("/api/installs/pile/backup"))
    for k in range(3):
        env.s.db.set_setting("next_update_check", 9e12)
        env.s.monitor.on_tick(time.time() + 90000 * (k + 1))
        env.wait(env.s.db.val("SELECT id FROM tasks WHERE kind='backup' ORDER BY created DESC LIMIT 1"))
    reasons = [b["reason"] for b in env.c.get("/api/backups").json()["items"]]
    assert reasons.count("planifiée") == 2 and reasons.count("manuelle") == 1


# --- mises à jour -------------------------------------------------------------
@pytest.fixture
def upd(env, monkeypatch):
    monkeypatch.setattr(updates, "remote_digest", lambda image: "")
    env.load("Pile", STACK)
    t = env.s.db.val("SELECT id FROM templates")
    assert env.install(t, "pile")["status"] == "done"
    env.docker.files["nexus-pile-dbdata"] = b"avant"

    def bump(yaml):
        (env.cfg.data_dir / "imports/compose/pile/compose.yml").write_text(yaml)
        env.s.catalog.sync("local-compose", tree=SourceTree(env.cfg.data_dir / "imports/compose"))
    env.bump = bump
    return env


def test_update_success(upd):
    upd.bump(STACK.replace("demo/app:2.0", "demo/app:2.1"))
    assert upd.c.post("/api/installs/pile/check-update").json()["available"]
    r = upd.run(upd.c.post("/api/installs/pile/update"))
    assert r["status"] == "done", r["error"]
    assert upd.docker.find("nexus-pile-app")["Config"]["Image"] == "demo/app:2.1" and not upd.docker.find("nexus-pile-app-ancien")
    assert upd.docker.files["nexus-pile-dbdata"] == b"avant"
    assert upd.c.get("/api/updates").json()["history"][0]["result"] == "réussie"
    assert upd.c.get("/api/installs/pile").json()["url"].endswith(":9100/")


def test_update_failure_rolls_back(upd):
    upd.bump(STACK.replace("demo/app:2.0", "demo/app:2.1"))
    upd.docker.crash.add("demo/app:2.1")
    r = upd.run(upd.c.post("/api/installs/pile/update"))
    assert r["status"] == "failed" and "version précédente rétablie" in r["error"]
    c = upd.docker.find("nexus-pile-app")
    assert c["Config"]["Image"] == "demo/app:2.0" and c["State"]["Running"] and upd.docker.files["nexus-pile-dbdata"] == b"avant"
    assert len(upd.docker.containers) == 2


def test_interrupted_update_is_recovered(upd):
    class T:
        log = check = step = progress = lambda *a, **k: None
        secrets = set()
    import contextlib
    T.shield = lambda self: contextlib.nullcontext()
    upd.s.backups.backup_app(T(), "pile", "avant mise à jour", restart=False)
    for n in ("nexus-pile-db", "nexus-pile-app"):
        upd.s.agent.call("POST", f"/v1/containers/{n}/rename", {"name": n + "-ancien"})
    upd.docker.files["nexus-pile-dbdata"] = b"a moitie migre"
    upd.s.updates.recover(T())
    assert sorted(c["Name"] for c in upd.docker.containers.values()) == ["/nexus-pile-app", "/nexus-pile-db"]
    assert upd.docker.files["nexus-pile-dbdata"] == b"avant"


def test_major_database_change_is_blocked(upd):
    upd.bump(STACK.replace("postgres:17", "postgres:18"))
    d = upd.c.post("/api/installs/pile/check-update").json()
    assert d["blocking"] and "migration manuelle" in d["notes"][0]
    assert upd.run(upd.c.post("/api/installs/pile/update"))["status"] == "failed"
    assert upd.docker.find("nexus-pile-db")["Config"]["Image"] == "postgres:17"


def test_auto_update_is_off_and_never_for_critical(upd):
    i = upd.c.get("/api/installs/pile").json()
    assert not i["auto_update"]
    upd.c.patch("/api/installs/pile", json={"critical": True})
    assert upd.c.patch("/api/installs/pile", json={"auto_update": True}).status_code == 409


def test_import_routes_and_image(env):
    assert env.c.post("/api/import/image", json={"name": "Nu", "image": "nginx:1"}).status_code == 422
    r = env.c.post("/api/import/image", json={"name": "Page", "image": "demo/web:1.0", "ports": ["8088:80"]})
    assert r.status_code == 201 and env.install(r.json()["template_id"], "page")["status"] == "done"


def test_docker_unreachable_is_reported(env):
    import httpx
    env.docker.handle = lambda r: (_ for _ in ()).throw(httpx.ConnectError("mort"))
    d = env.c.get("/api/dashboard").json()
    assert d["docker"] is None and "injoignable" in d["docker_error"]
    assert env.c.get("/api/docker/containers").status_code == 503
    assert env.c.get("/api/catalog/apps").status_code == 200


def test_monitor_and_integrations(env):
    env.install(env.load("Web", SIMPLE), "web")
    env.s.monitor.sample()
    env.s.monitor.http_checks()
    m = env.c.get("/api/monitoring").json()
    assert m["containers"][0]["name"] == "nexus-web-web" and m["checks"][0]["ok"] == 1
    assert "http://127.0.0.1:8080" in env.c.get("/api/integrations/homepage").json()["content"]
    assert json.loads(env.c.get("/api/integrations/uptime-kuma").json()["content"])["monitors"]


def test_task_stream(env):
    tid = env.c.post("/api/backups/nexus").json()["task"]
    body = env.c.get(f"/api/tasks/{tid}/stream").text
    assert "event: log" in body and body.rstrip().endswith("data: {}")


def test_pare_feu_entre_conteneurs(env, monkeypatch):
    """Sur UGREEN, le pare-feu coupe le chemin du backend vers l'application : le test passe alors par l'intérieur."""
    import httpx
    from nexus.installer import Installer
    env.install(env.load("Simple", SIMPLE), "mur")
    plan = json.loads(env.s.db.val("SELECT plan FROM installs WHERE id='mur'"))
    env.docker.images["nexus-agent"] = {"Id": "sha256:agent"}
    calls = []

    def tool(image, cmd, *, network, wait, **k):
        calls.append((image, network, cmd[-1]))
        cid = env.engine.d.call("POST", "/containers/create", params={"name": "nexus-tool-x"}, json_body={"Image": "nexus-agent", "Labels": {}, "HostConfig": {}})["Id"]
        return cid, 0, "x NEXUS-PROBE 200 3.5"
    monkeypatch.setattr(env.engine, "_run_tool", tool)
    real_get = env.engine.d.get
    monkeypatch.setattr(env.engine.d, "get", lambda path, **k: {"Image": "sha256:agent"} if path == "/containers/nexus-docker-agent/json" else real_get(path, **k))

    def blocked(*a, **k):
        raise httpx.ConnectTimeout("timed out")
    monkeypatch.setattr(httpx.Client, "stream", blocked)
    r = Installer.probe(env.s.installer, plan["web"], inst="mur")
    assert r["ok"] and r["status"] == 200 and r["inside"]
    image, network, url = calls[0]
    assert image == "sha256:agent" and network.startswith("container:") and url.startswith("http://127.0.0.1:")
    assert not any(c["Name"] == "/nexus-tool-x" for c in env.docker.containers.values())
    # une application d'un autre nom, ou un port qu'elle ne publie pas, ne lance aucun outil
    assert not Installer.probe(env.s.installer, plan["web"], inst="autre")["ok"]
    assert not Installer.probe(env.s.installer, {**plan["web"], "port": 1}, inst="mur")["ok"]
    assert len(calls) == 1



def test_les_conteneurs_temporaires_ne_laissent_pas_de_volume(env):
    """Une image avec VOLUME crée un volume anonyme, même si le conteneur n'est jamais démarré."""
    env.docker.images["exemple/app:1"] = {"Id": "sha256:x", "User": "application"}
    env.engine.image_owner("exemple/app:1")
    assert [v for _, v in env.docker.removed] == ["true"]


def test_mot_de_passe_public_signale(env):
    """Un mot de passe écrit dans le modèle est connu de tous : le plan le signale tant qu'il n'est pas remplacé."""
    t = env.load("Public", "services:\n  web:\n    image: nginx:1.27\n    ports: ['8080:80']\n    environment:\n      ADMIN_PASSWORD: ${ADMIN_PASSWORD:-test123}\n      SHOW_PASSWORD_HINT: ${SHOW_PASSWORD_HINT:-false}\n")
    def warns(values):
        p = env.c.post("/api/installs/plan", json={"template_id": t, "instance": "public", "values": values}).json()
        return [c["text"] for c in p["checks"] if "connue de tous" in c["text"]]
    assert len(warns({})) == 1 and "ADMIN_PASSWORD" in warns({})[0] and "test123" not in warns({})[0]
    assert warns({"ADMIN_PASSWORD": "une-autre-valeur"}) == []


def test_dossier_persistant_oublie_par_le_modele(upd):
    """L'image déclare /config, le modèle l'ignore : NEXUS le garde, le sauvegarde et le conserve à la mise à jour."""
    for tag in ("2.0", "2.1"):
        upd.docker.images[f"demo/app:{tag}"] = {"Id": "sha256:" + tag, "User": "", "Volumes": {"/config": {}}}
    upd.docker.containers.clear()
    env, t = upd, upd.s.db.val("SELECT id FROM templates")
    assert env.install(t, "pile2")["status"] == "done"
    v = "nexus-pile2-auto-app-config"
    assert v in env.docker.volumes and v in [x["Name"] for x in env.docker.find("nexus-pile2-app")["Mounts"]]
    env.docker.files[v] = b"reglages"
    env.bump(STACK.replace("demo/app:2.0", "demo/app:2.1"))
    r = env.run(env.c.post("/api/installs/pile2/update"))
    assert r["status"] == "done", r["error"]
    assert env.docker.find("nexus-pile2-app")["Config"]["Image"] == "demo/app:2.1" and v in [x["Name"] for x in env.docker.find("nexus-pile2-app")["Mounts"]]
    env.docker.files[v] = b"abime"
    r = env.run(env.c.post(f"/api/backups/{r['result']['backup']}/restore", json={"confirm": "pile2"}))
    assert r["status"] == "done" and env.docker.files[v] == b"reglages", r["error"]


@pytest.mark.parametrize("target,blocked", [("/config", True), ("/run", False)])
def test_volume_anonyme_d_une_ancienne_version(upd, target, blocked):
    upd.docker.find("nexus-pile-app")["Mounts"].append({"Type": "volume", "Name": "a" * 64, "Source": "", "Destination": target, "RW": True})
    upd.bump(STACK.replace("demo/app:2.0", "demo/app:2.1"))
    r = upd.c.post("/api/installs/pile/check-update").json()
    assert r["blocking"] is blocked and ("hors des sauvegardes" in " ".join(r["notes"])) is blocked
