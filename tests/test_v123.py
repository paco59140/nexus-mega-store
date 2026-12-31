"""V1.2.3 : éditeur de configuration. Docker est simulé ici."""
import copy
import json
import time

import pytest
from conftest import SIMPLE, STACK, V

from nexus import edition
from nexus.edition import MASK

OPEN = """
services:
  opencode:
    image: demo/opencode:2.7
    command: [serve, --hostname, 0.0.0.0]
    environment: {OPENCODE_SERVER_PASSWORD: "${APP_PASSWORD:?requis}"}
    volumes: ["./home:/home/opencode"]
"""


def cfg(env, i):
    r = env.c.get(f"/api/installs/{i}/config")
    assert r.status_code == 200, r.text
    return r.json()


def svc_of(c, n=None):
    return next(s for s in c["services"] if n in (None, s["service"]))


def check(env, i, c, **k):
    r = env.c.post(f"/api/installs/{i}/config/check", json={"config": c, **k})
    assert r.status_code == 200, r.text
    return r.json()


def apply(env, i, c, accept=True, source="", **k):
    p = check(env, i, c, source=source)
    ok = [x["code"] for x in p["problems"] if x["level"] == "confirm"] if accept else []
    t = env.run(env.c.post(f"/api/installs/{i}/config/apply", json={"config": c, "fingerprint": p["fingerprint"], "accept": ok, "source": source, **k}))
    return p, t


def codes(p, level):
    return [x["code"] for x in p["problems"] if x["level"] == level]


@pytest.fixture
def simple(env):
    t = env.install(env.load("Demo", SIMPLE), "demo")
    assert t["status"] == "done", t["error"]
    return env


@pytest.fixture
def stack(env):
    t = env.install(env.load("Pile", STACK), "pile")
    assert t["status"] == "done", t["error"]
    return env


@pytest.fixture
def opencode(env):
    env.docker.images["demo/opencode:2.7"] = {"Id": "sha256:oc", "User": "", "Config": {"ExposedPorts": {"4096/tcp": {}}, "Env": ["PATH=/bin"]}}
    env.docker.listen["demo/opencode:2.7"] = [{"protocol": "tcp", "port": 4096, "local": False, "http": {"scheme": "http", "status": 200, "title": "OpenCode", "type": "text/html", "server": "", "location": "", "auth": "unknown"}}]
    t = env.install(env.load("OpenCode", OPEN), "opencode")
    assert t["status"] == "done", t["error"]
    return env


def test_nothing_changed_and_secrets_hidden(simple):
    d = cfg(simple, "demo")
    s = svc_of(d["config"])
    assert s["environment"]["APP_PASSWORD"] == MASK
    assert V["APP_PASSWORD"] not in json.dumps(d) and not d["customized"]
    p = check(simple, "demo", d["config"])
    assert p["ok"] and not p["changed"] and p["scope"] == "none", p["changes"]
    assert simple.c.get("/api/installs/demo/config/drift").json() == {"services": []}


def test_web_port_missing_like_opencode(opencode):
    w = opencode.c.post("/api/installs/opencode/config/web").json()
    it = w["items"][0]
    assert (it["port"], it["published"], it["states"]) == (4096, [], ["detected", "port", "unpublished", "noauth"])
    assert set(it["sources"]) >= {"image", "listening"}
    c = cfg(opencode, "opencode")["config"]
    svc_of(c)["ports"] = [{"container": 4096, "host": 8415, "protocol": "tcp", "host_ip": ""}]
    c["web"] = {"service": "opencode", "port": 4096, "path": "/", "scheme": "http"}
    p = check(opencode, "opencode", c)
    assert codes(p, "confirm") == ["auth:opencode:4096"] and p["ok"] and p["actions"] == {"opencode": "recreate"}
    # Sans accord explicite : refus, et rien n'a bougé.
    before = opencode.docker.find("nexus-opencode-opencode")["Id"]
    _, t = apply(opencode, "opencode", c, accept=False)
    assert t["status"] == "failed" and "manque votre accord" in t["error"] and opencode.docker.find("nexus-opencode-opencode")["Id"] == before
    _, t = apply(opencode, "opencode", c)
    assert t["status"] == "done", t["error"]
    x = opencode.docker.find("nexus-opencode-opencode")
    assert x["HostConfig"]["PortBindings"] == {"4096/tcp": [{"HostIp": "", "HostPort": "8415"}]} and x["Id"] != before
    assert [a["url"] for a in opencode.c.get("/api/installs").json()] == ["http://127.0.0.1:8415/"]
    assert not opencode.docker.find("nexus-opencode-opencode-avant")


def test_port_conflicts_and_bad_addresses(simple):
    simple.docker.add_external("autre", ports={8415: 80})
    c = cfg(simple, "demo")["config"]
    s = svc_of(c)
    s["ports"] = [{"container": 80, "host": 8415, "protocol": "tcp", "host_ip": ""}]
    p = check(simple, "demo", c)
    fix = next(x for x in p["problems"] if x["code"] == "port:8415/tcp")
    assert not p["ok"] and fix["fix"]["host"] != 8415 and "autre" in fix["text"]
    s["ports"] = [{"container": 80, "host": 8500, "protocol": "tcp", "host_ip": "pas-une-ip"}]
    assert "addr:pas-une-ip" in codes(check(simple, "demo", c), "error")
    s["ports"] = [{"container": 80, "host": 8500, "protocol": "tcp", "host_ip": ""}, {"container": 81, "host": 8500, "protocol": "tcp", "host_ip": "127.0.0.1"}]
    assert "twice:8500/tcp" in codes(check(simple, "demo", c), "error")
    s["ports"] = [{"container": 80, "host": 0, "protocol": "tcp", "host_ip": ""}]
    p = check(simple, "demo", c)
    assert p["ok"] and p["config"]["services"][0]["ports"][0]["host"] > 0


def test_live_limits_do_not_recreate(simple):
    c = cfg(simple, "demo")["config"]
    svc_of(c)["memory"], svc_of(c)["cpus"] = 256 << 20, 0.5
    before = simple.docker.find("nexus-demo-web")["Id"]
    p, t = apply(simple, "demo", c)
    assert p["scope"] == "live" and t["status"] == "done", t["error"]
    x = simple.docker.find("nexus-demo-web")
    assert x["Id"] == before and x["HostConfig"]["Memory"] == 256 << 20 and x["HostConfig"]["NanoCpus"] == 500_000_000
    svc_of(c)["memory"] = 0  # Docker ne sait pas retirer une limite : il faut recréer
    p, t = apply(simple, "demo", c)
    assert p["scope"] == "recreate" and t["status"] == "done", t["error"]
    assert not simple.docker.find("nexus-demo-web")["HostConfig"].get("Memory")


def test_environment_secret_kept_changed_and_revealed(simple):
    c = cfg(simple, "demo")["config"]
    e = svc_of(c)["environment"]
    e["LANGUE"] = "fr"
    _, t = apply(simple, "demo", c)
    assert t["status"] == "done", t["error"]
    env_ = simple.docker.find("nexus-demo-web")["Config"]["Env"]
    assert f"APP_PASSWORD={V['APP_PASSWORD']}" in env_ and "LANGUE=fr" in env_
    e["APP_PASSWORD"] = "nouveau-mot-de-passe-77"
    p, t = apply(simple, "demo", c)
    assert t["status"] == "done" and "nouveau-mot" not in json.dumps(p) and "nouveau-mot" not in json.dumps(cfg(simple, "demo"))
    assert "nouveau-mot" not in json.dumps(simple.s.db.all("SELECT * FROM task_logs")) + (simple.s.db.path.read_bytes().decode("latin1"))
    assert simple.c.post("/api/installs/demo/config/reveal", json={"service": "web", "key": "APP_PASSWORD"}).json()["value"] == "nouveau-mot-de-passe-77"
    assert "nouveau-mot-de-passe-77" in [x["value"] for x in simple.c.get("/api/installs/demo/secrets").json()]
    del e["LANGUE"]
    e["AUTRE_PASSWORD"] = MASK
    assert simple.c.post("/api/installs/demo/config/check", json={"config": c}).status_code == 422


def test_failure_restores_the_old_container(simple):
    c = cfg(simple, "demo")["config"]
    svc_of(c)["environment"]["X"] = "1"
    old = simple.docker.find("nexus-demo-web")["Id"]
    simple.docker.fail_start.add("nexus-demo-web")
    _, t = apply(simple, "demo", c)
    assert t["status"] == "failed" and "de nouveau en place" in t["error"]
    x = simple.docker.find("nexus-demo-web")
    assert x["Id"] == old and x["State"]["Running"] and not simple.docker.find("nexus-demo-web-avant")
    d = cfg(simple, "demo")
    assert "X" not in svc_of(d["config"])["environment"] and d["history"][0]["ok"] is False and not d["pending"]


def test_bad_health_comes_back_quickly(simple):
    """Un test de santé qui échoue pour de bon n'attend pas les quatre minutes accordées à un premier démarrage."""
    c = cfg(simple, "demo")["config"]
    simple.docker.unhealthy.add(svc_of(c)["image"])
    simple.docker.sick, simple.s.installer.health_timeout, simple.s.installer.sick = "unhealthy", 30, 0.5
    svc_of(c)["healthcheck"] = {"test": ["CMD", "false"], "interval": 1, "timeout": 1, "retries": 1, "start_period": 0}
    svc_of(c)["command"] = ["autre"]
    start = time.monotonic()
    t = apply(simple, "demo", c)[1]
    assert t["status"] == "failed" and "test de santé" in t["error"], t["error"]
    assert time.monotonic() - start < 20


def test_failed_rollback_is_said_and_retried_at_boot(simple, monkeypatch):
    c = cfg(simple, "demo")["config"]
    svc_of(c)["environment"]["X"] = "1"
    ed = simple.s.editeur
    real = ed._start
    monkeypatch.setattr(ed, "_start", lambda *a: (_ for _ in ()).throw(RuntimeError("Docker ne répond plus")))
    _, t = apply(simple, "demo", c)
    assert "RETOUR ARRIÈRE ÉCHOUÉ" in t["error"]
    assert "Docker ne répond plus" in cfg(simple, "demo")["pending"]["error"]
    assert simple.c.post("/api/installs/demo/config/check", json={"config": c}).status_code == 409
    monkeypatch.setattr(ed, "_start", real)
    simple.run(type("R", (), {"status_code": 202, "text": "", "json": lambda s: {"task": simple.s.tasks.submit("startup", "x", ed.recover)}})())
    assert not cfg(simple, "demo")["pending"] and simple.docker.find("nexus-demo-web")["State"]["Running"]


@pytest.mark.parametrize("done", [False, True])
def test_interrupted_modification(simple, done):
    """Arrêt brutal après le renommage : annulé si rien n'était enregistré, terminé sinon."""
    old = simple.docker.find("nexus-demo-web")
    old["Name"] = "/nexus-demo-web-avant"
    old["State"] = {"Status": "exited", "Running": False, "ExitCode": 0}
    spec = json.loads(simple.s.installer.row("demo")["plan"])["services"][0]
    new = simple.engine.create_container(__import__("nexus_agent.models", fromlist=["x"]).ContainerCreate(**spec))["id"]
    simple.s.backups._begin("demo", "config", redo=["web"], fresh=[], live=[], wired=[], run=True, nets=[], vols=[], done=done)
    t = simple.wait(simple.s.tasks.submit("startup", "x", simple.s.editeur.recover))
    assert t["status"] == "done", t["error"]
    x = simple.docker.find("nexus-demo-web")
    assert x["Id"] == (new if done else old["Id"]) and not simple.docker.find("nexus-demo-web-avant") and not cfg(simple, "demo")["pending"]


def test_history_recall_and_reset(simple):
    c = cfg(simple, "demo")["config"]
    svc_of(c)["environment"]["APP_PASSWORD"] = "premier-secret-1"
    apply(simple, "demo", c)
    svc_of(c)["environment"] |= {"APP_PASSWORD": "second-secret-22", "B": "2"}
    apply(simple, "demo", c)
    h = [x for x in cfg(simple, "demo")["history"] if x["ok"]]
    assert len(h) == 2
    r = simple.c.get(f"/api/installs/demo/config/version/{h[1]['id']}").json()
    assert "premier" not in json.dumps(r)
    _, t = apply(simple, "demo", r["config"], source=str(h[1]["id"]))
    assert t["status"] == "done", t["error"]
    assert "APP_PASSWORD=premier-secret-1" in simple.docker.find("nexus-demo-web")["Config"]["Env"]
    r = simple.c.get("/api/installs/demo/config/version/origin").json()
    _, t = apply(simple, "demo", r["config"], source="origin")
    assert t["status"] == "done", t["error"]
    assert f"APP_PASSWORD={V['APP_PASSWORD']}" in simple.docker.find("nexus-demo-web")["Config"]["Env"] and not cfg(simple, "demo")["customized"]


def test_volume_move_copies_and_keeps_original(simple):
    d = simple.docker
    d.files["nexus-demo-cache"] = b"mes donnees"
    c = cfg(simple, "demo")["config"]
    m = next(m for m in svc_of(c)["mounts"] if m["target"] == "/cache")
    m["source"] = "neuf"
    svc_of(c)["mounts"].append({"type": "volume", "source": "plus", "target": "/plus", "read_only": True})
    p, t = apply(simple, "demo", c, copy_data=["web:/cache"])
    assert t["status"] == "done", t["error"]
    assert "moved:web:/cache" in codes(p, "confirm")
    assert d.files["nexus-demo-neuf"] == b"mes donnees" == d.files["nexus-demo-cache"] and "nexus-demo-cache" in d.volumes and "nexus-demo-plus" in d.volumes
    # Sauvegarde et désinstallation connaissent les nouveaux volumes.
    b = simple.run(simple.c.post("/api/installs/demo/backup"))
    assert {"/cache", "/plus", "/data"} <= {f["target"] for f in json.loads((simple.s.backups.path(b["result"]["backup"]) / "manifest.json").read_text(encoding="utf-8"))["mounts"]}
    simple.run(simple.c.request("DELETE", "/api/installs/demo", json={"delete_data": True, "confirm": "demo"}))
    assert not [v for v in d.volumes if v.startswith("nexus-demo")]


def test_mask_and_unsaved_are_told(simple):
    simple.docker.present.add("/opt/app")
    simple.docker.written["demo/web:1.0"] = ["/root/notes.txt", "/tmp/x"]
    c = cfg(simple, "demo")["config"]
    svc_of(c)["mounts"].append({"type": "volume", "source": "o", "target": "/opt/app"})
    p = check(simple, "demo", c)
    assert {"mask:web:/opt/app", "unsaved:web"} <= set(codes(p, "confirm")) and "notes.txt" in json.dumps(p["problems"]) and "/tmp/x" not in json.dumps(p["problems"])


def test_personal_folder(make_env):
    env = make_env(bind_roots=["/volume1"])
    assert env.install(env.load("Demo", SIMPLE), "demo")["status"] == "done"
    c = cfg(env, "demo")["config"]
    svc_of(c)["mounts"].append({"type": "bind", "source": "/volume1/Projets/essai", "target": "/home/opencode/workspace"})
    p, t = apply(env, "demo", c)
    assert t["status"] == "done", t["error"]
    assert "folder:/volume1/Projets/essai" in codes(p, "confirm")
    assert any(m["Source"] == "/volume1/Projets/essai" for m in env.docker.find("nexus-demo-web")["Mounts"])
    for bad in ("/etc", "/", "/volume1/../etc"):
        svc_of(c)["mounts"][-1]["source"] = bad
        assert not check(env, "demo", c)["ok"], bad


def test_multi_container_only_touches_the_service(stack):
    c = cfg(stack, "pile")["config"]
    db, app = (stack.docker.find(f"nexus-pile-{x}")["Id"] for x in ("db", "app"))
    svc_of(c, "app")["networks"] = [{"name": "nexus-pile-ia", "aliases": ["pont"]}]
    p, t = apply(stack, "pile", c)
    assert p["scope"] == "network" and t["status"] == "done", t["error"]
    a = stack.docker.find("nexus-pile-app")
    assert a["Id"] == app and "nexus-pile-ia" in a["Networks"] and stack.docker.find("nexus-pile-db")["Id"] == db
    c = cfg(stack, "pile")["config"]
    svc_of(c, "app")["environment"]["Z"] = "1"
    p, t = apply(stack, "pile", c)
    assert p["scope"] == "partial" and t["status"] == "done", t["error"]
    a = stack.docker.find("nexus-pile-app")
    assert a["Id"] != app and "nexus-pile-ia" in a["Networks"] and stack.docker.find("nexus-pile-db")["Id"] == db
    stack.run(stack.c.request("DELETE", "/api/installs/pile", json={"delete_data": True, "confirm": "pile"}))
    assert not [n for n in stack.docker.networks if n.startswith("nexus-pile")]


def test_foreign_network_needs_consent(stack):
    stack.docker.networks["ollama"] = {"Id": "o" * 64, "Name": "ollama", "Driver": "bridge", "Scope": "local", "Labels": {}, "IPAM": {"Config": [{"Subnet": "172.30.0.0/24"}]}}
    c = cfg(stack, "pile")["config"]
    svc_of(c, "app")["networks"] = [{"name": "ollama"}]
    p, t = apply(stack, "pile", c)
    assert "net:app:ollama" in codes(p, "confirm") and t["status"] == "done", t["error"]
    assert "ollama" in stack.docker.find("nexus-pile-app")["Networks"]
    svc_of(c, "app")["networks"] = [{"name": "bridge"}]
    assert not check(stack, "pile", c)["ok"]


def test_customisation_survives_update_restore_and_copy(simple):
    c = cfg(simple, "demo")["config"]
    s = svc_of(c)
    s["environment"]["PERSO"] = "oui"
    s["ports"][0]["host"] = 8811
    s["memory"] = 300 << 20
    _, t = apply(simple, "demo", c)
    assert t["status"] == "done", t["error"]
    b = simple.run(simple.c.post("/api/installs/demo/backup"))["result"]["backup"]
    simple.load("Demo", SIMPLE.replace("demo/web:1.0", "demo/web:2.0"))
    tid = simple.s.db.val("SELECT max(id) FROM templates")
    row = simple.s.installer.row("demo")
    m, _ = simple.s.catalog.template(tid)
    plan, _ = simple.s.planner.build(m, simple.s.updates.options(row) if hasattr(simple.s.updates, "options") else {}, current=row)
    w = plan["services"][0]
    assert (w["image"], w["environment"]["PERSO"], w["ports"][0]["host"], w["memory"]) == ("demo/web:2.0", "oui", 8811, 300 << 20) and plan["ok"]
    assert "base" not in simple.s.planner.public(plan) and "custom" not in simple.s.planner.public(plan)["options"]
    t = simple.run(simple.c.post(f"/api/backups/{b}/restore", json={"confirm": "demo"}))
    assert t["status"] == "done", t["error"]
    assert "PERSO=oui" in simple.docker.find("nexus-demo-web")["Config"]["Env"] and check(simple, "demo", cfg(simple, "demo")["config"])["scope"] == "none"
    t = simple.run(simple.c.post(f"/api/backups/{b}/restore", json={"confirm": "demo", "mode": "copy", "name": "double"}))
    assert t["status"] == "done", t["error"]
    x = simple.docker.find("nexus-double-web")
    assert "PERSO=oui" in x["Config"]["Env"] and "8811" not in json.dumps(x["HostConfig"]["PortBindings"])


def test_external_drift_adopt_and_realign(simple):
    x = simple.docker.find("nexus-demo-web")
    x["Config"]["Env"].append("DEHORS=1")
    g = simple.c.get("/api/installs/demo/config/drift").json()["services"]
    assert [c["label"] for c in g[0]["changes"]] == ["DEHORS"]
    assert simple.c.post("/api/installs/demo/config/adopt").json()["changed"]
    assert svc_of(cfg(simple, "demo")["config"])["environment"]["DEHORS"] == "1" and simple.docker.find("nexus-demo-web")["Id"] == x["Id"]
    x["Config"]["Env"].remove("DEHORS=1")
    t = simple.run(simple.c.post("/api/installs/demo/config/realign"))
    assert t["status"] == "done", t["error"]
    assert "DEHORS=1" in simple.docker.find("nexus-demo-web")["Config"]["Env"]
    assert simple.c.get("/api/installs/demo/config/drift").json() == {"services": []}


def test_stale_preview_is_refused(simple):
    c = cfg(simple, "demo")["config"]
    p = check(simple, "demo", c)
    svc_of(c)["environment"]["X"] = "1"
    t = simple.run(simple.c.post("/api/installs/demo/config/apply", json={"config": c, "fingerprint": p["fingerprint"]}))
    assert "aperçu" in t["error"]


def test_dangerous_options_refused(simple):
    base = cfg(simple, "demo")["config"]
    for k, v in (("privileged", True), ("devices", ["/dev/mem"]), ("cap_add", ["SYS_ADMIN"]), ("security_opt", ["apparmor=unconfined"]), ("ip", "8.8.8.8")):
        c = copy.deepcopy(base)
        svc_of(c)[k] = v
        assert not check(simple, "demo", c)["ok"], k
    c = copy.deepcopy(base)
    svc_of(c)["mounts"].append({"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock"})
    assert not check(simple, "demo", c)["ok"]


def test_roles(simple):
    c = cfg(simple, "demo")["config"]
    op, vi = simple.as_role("operator"), simple.as_role("viewer")
    assert vi.get("/api/installs/demo/config").status_code == 403 and op.get("/api/installs/demo/config").status_code == 200
    for p, b in (("check", {"config": c}), ("apply", {"config": c, "fingerprint": "x"}), ("reveal", {"service": "web", "key": "APP_PASSWORD"}), ("adopt", None), ("realign", None)):
        assert op.post(f"/api/installs/demo/config/{p}", json=b).status_code == 403, p


# --- Compose -------------------------------------------------------------------------
def parse(env, i, text, **k):
    return env.c.post(f"/api/installs/{i}/config/parse", json={"text": text, "env": k}).json()


def test_compose_round_trip(stack, simple):
    for i in ("pile", "demo"):
        d = cfg(stack, i)
        r = parse(stack, i, d["compose"])
        assert r["errors"] == [] and r["notes"] == [], r
        assert r["config"] == {k: v for k, v in d["config"].items() if k != "network"} | ({"network": d["config"]["network"]} if "network" in r["config"] else {})
        assert not check(stack, i, r["config"])["changed"]
    assert V["APP_PASSWORD"] not in cfg(simple, "demo")["compose"] and "${APP_PASSWORD}" in cfg(simple, "demo")["compose"]


def test_compose_errors_have_lines_and_unknown_is_kept(simple):
    t = cfg(simple, "demo")["compose"]
    lines = t.splitlines()
    at = next(i for i, x in enumerate(lines) if x.strip().startswith("restart:"))
    r = parse(simple, "demo", "\n".join([*lines[:at], "    restrat: always", *lines[at:]]))
    assert r["errors"][0]["line"] == at + 1 and "restrat" in r["errors"][0]["text"]
    assert parse(simple, "demo", "services:\n  web: [")["errors"][0]["line"] >= 2
    r = parse(simple, "demo", "\n".join([*lines[:at], "    logging: {driver: local}", *lines[at:]]))
    assert not r["errors"] and "logging" in r["notes"][0]["text"]
    p, t2 = apply(simple, "demo", r["config"])
    assert p["scope"] == "paper" and t2["status"] == "done", t2["error"]
    assert "driver: local" in cfg(simple, "demo")["compose"]
    e = next(i for i, x in enumerate(lines) if "environment:" in x)
    y = "\n".join([*lines[:e + 1], "      URL: ${SITE}", *lines[e + 1:]])
    assert "SITE" in parse(simple, "demo", y)["errors"][0]["text"]
    assert svc_of(parse(simple, "demo", y, SITE="http://x")["config"])["environment"]["URL"] == "http://x"
    assert parse(simple, "demo", t.replace("    restart:", "    pid: host\n    restart:"))["errors"]


@pytest.mark.parametrize("v", ["a$b", "yes", "22:22", "l1\nl2", "", " x ", "#x", "${NON}", "é'\"", "1e3", "null", "0755"])
def test_compose_values_survive(simple, v):
    c = cfg(simple, "demo")["config"]
    svc_of(c)["environment"]["VAL"] = v
    svc_of(c)["command"] = ["sh", "-c", f"echo {v}"]
    t = simple.c.post("/api/installs/demo/config/compose", json={"config": c}).json()["text"]
    r = parse(simple, "demo", t)
    assert not r["errors"] and svc_of(r["config"])["environment"]["VAL"] == v and svc_of(r["config"])["command"][2] == f"echo {v}"


def test_every_field_round_trips(simple):
    c = cfg(simple, "demo")["config"]
    s = svc_of(c)
    s |= {"entrypoint": ["/e"], "working_dir": "/w", "user": "1000:1000", "hostname": "h", "restart": "on-failure", "restart_retries": 4, "stop_timeout": 30, "stop_signal": "SIGINT", "cpus": 1.5, "cpuset": "0-1", "cpu_shares": 512, "memory": 512 << 20, "memory_reservation": 100 << 20, "memory_swap": -1,
          "pids_limit": 200, "shm_size": 128 << 20, "gpus": "all", "group_add": ["44"], "dns": ["1.1.1.1"], "dns_search": ["maison"], "extra_hosts": ["nas:192.168.1.2"], "cap_drop": ["NET_RAW"], "security_opt": ["no-new-privileges:true"], "sysctls": {"net.core.somaxconn": "1024"}, "ulimits": {"nofile": [1024, 2048], "nproc": [5]},
          "read_only": True, "init": True, "tty": True, "stdin_open": True, "labels": {"a": "b$c"}, "devices": ["/dev/dri:/dev/dri"], "healthcheck": {"test": ["CMD-SHELL", "exit 0"], "interval": 1.5, "timeout": 0.5, "retries": 2, "start_period": 60}}
    s["mounts"].append({"type": "tmpfs", "source": "", "target": "/t", "read_only": False, "saved": False})
    r = parse(simple, "demo", simple.c.post("/api/installs/demo/config/compose", json={"config": c}).json()["text"])
    assert not r["errors"], r["errors"]
    got = svc_of(r["config"])
    assert {k: got[k] for k in edition.FIELDS} == {k: s[k] for k in edition.FIELDS} and got["mounts"] == s["mounts"]


# --- conteneur externe -----------------------------------------------------------------
def test_external_container(env):
    env.docker.images["ext:1"] = {"Id": "sha256:ext", "User": "", "Config": {}}
    old = env.docker.add_external("temoin", ports={9200: 80})
    assert env.c.get("/api/docker/containers/temoin/config").status_code == 403
    env.c.post("/api/docker/containers/temoin/adopt/confirm", json={"confirm": "temoin"})
    assert env.c.get("/api/docker/containers/temoin/config").status_code == 403  # adopté sans droit de modification
    env.c.request("DELETE", "/api/docker/containers/temoin/adopt")
    assert env.c.post("/api/docker/containers/temoin/adopt/confirm", json={"confirm": "temoin", "edit": True}).status_code == 200
    d = env.c.get("/api/docker/containers/temoin/config").json()
    c = d["config"]
    assert "ultra-secret" not in json.dumps(d)
    p = env.c.post("/api/docker/containers/temoin/config/check", json={"config": c}).json()
    assert not p["changed"], p["changes"]
    assert env.c.post("/api/docker/containers/temoin/config/parse", json={"text": d["compose"]}).json()["config"]["services"] == c["services"]
    c["services"][0]["environment"]["MODE"] = "essai"
    p = env.c.post("/api/docker/containers/temoin/config/check", json={"config": c}).json()
    assert p["ok"], p["problems"]
    body = {"config": c, "fingerprint": p["fingerprint"], "accept": codes(p, "confirm"), "confirm": "temoin"}
    t = env.run(env.c.post("/api/docker/containers/temoin/config/apply", json=body))
    assert t["status"] == "done", t["error"]
    x = env.docker.find("temoin")
    assert x["Id"] != old and "MODE=essai" in x["Config"]["Env"] and "DB_PASSWORD=ultra-secret-externe" in x["Config"]["Env"] and x["State"]["Running"]
    kept = env.docker.containers[old]
    assert "-avant-nexus-" in kept["Name"] and not kept["State"]["Running"]
    # Échec au démarrage : l'ancien revient seul.
    c["services"][0]["environment"]["MODE"] = "panne"
    p = env.c.post("/api/docker/containers/temoin/config/check", json={"config": c}).json()
    env.docker.fail_start.add("temoin")
    t = env.run(env.c.post("/api/docker/containers/temoin/config/apply", json={**body, "fingerprint": p["fingerprint"], "accept": codes(p, "confirm")}))
    assert t["status"] == "failed" and "de nouveau en place" in t["error"] and env.docker.find("temoin")["Id"] == x["Id"] and env.docker.find("temoin")["State"]["Running"]


# --- refus de l'agent --------------------------------------------------------------------
def test_agent_refuses_foreign_containers_and_networks(simple):
    a = simple.agent_client
    simple.docker.add_external("voisin")
    for p, b in (("update", {}), ("connect", {"name": "nexus-demo"}), ("disconnect", {"name": "bridge"}), ("stat", {"path": "/x"})):
        assert a.post(f"/v1/containers/voisin/{p}", json=b).status_code == 403, p
    for p in ("spec", "scan", "unsaved"):
        assert a.get(f"/v1/containers/voisin/{p}").status_code == 403, p
    for n in ("bridge", "host"):
        assert a.post("/v1/containers/nexus-demo-web/connect", json={"name": n, "foreign": True}).status_code in (403, 404), n
    simple.docker.networks["nexus-core"] = {"Id": "c" * 64, "Name": "nexus-core", "Driver": "bridge", "Labels": {"com.nexus.core": "true"}, "IPAM": {"Config": []}}
    assert a.post("/v1/containers/nexus-demo-web/connect", json={"name": "nexus-core", "foreign": True}).status_code == 403
    simple.docker.networks["autre"] = {"Id": "a" * 64, "Name": "autre", "Driver": "bridge", "Labels": {}, "IPAM": {"Config": []}}
    r = a.post("/v1/containers/nexus-demo-web/connect", json={"name": "autre"})
    assert r.status_code == 403 and r.json()["grant"] == "foreign_network"
    assert a.post("/v1/apps/demo/claim", json={"service": "web", "confirm": "faux"}).status_code == 403


def test_scan_reads_proc_net():
    from nexus_agent.scan import sockets
    t = "h\n 0: 0100007F:1000 00000000:0000 0A 0\n 1: 00000000:1F90 00000000:0000 0A 0\n 2: 00000000:0050 0100007F:9999 01 0\n"
    assert dict(sockets(t, False)) == {4096: True, 8080: False}
