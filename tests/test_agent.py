"""Politique du docker-agent : elle doit tenir même si le backend est compromis."""
import pytest
from nexus.agent import AgentError
from nexus_agent.config import AgentConfig
from nexus_agent.docker import demux
from nexus_agent.host import parse_sockets
from nexus_agent.models import ContainerCreate
from nexus_agent.policy import PolicyError, check_container, check_subnet, classify

CFG = AgentConfig(token="x" * 32, bind_roots=["/volume3/media"], protected_names={"homepage"})
ALL = {"host_network", "devices", "capabilities", "docker_socket", "privileged", "security_opt"}


def spec(**k):
    return ContainerCreate(**{"instance": "app", "service": "web", "name": "nexus-app-web", "image": "x:1", **k})


def bind(src, **k):
    return {"mounts": [{"type": "bind", "source": src, "target": "/x", **k}]}


DANGER = [({"privileged": True}, "privileged"), ({"network_mode": "host"}, "host_network"), ({"devices": ["/dev/dri:/dev/dri"]}, "devices"), ({"cap_add": ["SYS_ADMIN"]}, "capabilities"), ({"cap_add": ["cap_net_admin"]}, "capabilities"),
          (bind("/var/run/docker.sock"), "docker_socket"), (bind("/run/docker.sock", read_only=True), "docker_socket"), (bind("//var/run/./docker.sock"), "docker_socket"), ({"security_opt": ["seccomp=unconfined"]}, "security_opt")]


@pytest.mark.parametrize("kw,grant", DANGER)
def test_sensitive_options_need_policy_and_confirmation(kw, grant):
    with pytest.raises(PolicyError) as e:
        check_container(CFG, spec(**kw))
    assert e.value.grant == grant
    with pytest.raises(PolicyError):
        check_container(CFG, spec(**kw, grants=[grant]))  # confirmé mais fermé par l'administrateur
    opened = AgentConfig(token="x" * 32, allowed_grants={grant})
    with pytest.raises(PolicyError):
        check_container(opened, spec(**kw))  # ouvert mais non confirmé
    check_container(opened, spec(**kw, grants=[grant]))


@pytest.mark.parametrize("src", ["/", "/etc", "/etc/shadow", "/root", "/proc", "/volume3", "/volume3/mediathèque", "/volume3/media/../docker", "/data", "/data/apps", "/data/apps/autre", "/data/apps/app2", "relatif", "/var/run"])
def test_forbidden_binds_even_with_all_grants(src):
    c = AgentConfig(token="x" * 32, allowed_grants=ALL, bind_roots=["/volume3/media"])
    with pytest.raises(PolicyError):
        check_container(c, spec(**bind(src), grants=list(ALL)))


@pytest.mark.parametrize("src", ["/data/apps/app/data", "/volume3/media", "/volume3/media/films"])
def test_allowed_binds(src):
    check_container(CFG, spec(**bind(src)))


def test_other_bypasses():
    for kw in ({"name": "homepage"}, {"mounts": [{"type": "volume", "source": "nextcloud_db", "target": "/x"}]}, {"mounts": [{"type": "volume", "source": "nexus-app2-db", "target": "/x"}]}, {"sysctls": {"kernel.core_pattern": "|/x"}},
               {"devices": ["/dev/../etc/shadow"]}, {"ports": [{"container": 1, "host": 1, "host_ip": "0.0.0.0; id"}]}):
        with pytest.raises(PolicyError):
            check_container(AgentConfig(token="x" * 32, allowed_grants=ALL), spec(**kw, grants=list(ALL)) if "name" not in kw else spec(**kw))


@pytest.mark.parametrize("kw", [{"labels": {"com.nexus.core": "true"}}, {"image": "--privileged"}, {"instance": "../x"}, {"network_mode": "container:homepage"}, {"inconnu": 1}, {"environment": {"A=B": "x"}}])
def test_schema_refuses(kw):
    with pytest.raises(ValueError):
        spec(**kw)


@pytest.mark.parametrize("s", ["8.8.8.0/24", "10.0.0.0/8", "10.0.0.0/30", "fd00::/64", "x"])
def test_subnets(s):
    with pytest.raises(PolicyError):
        check_subnet(s)


@pytest.mark.parametrize("name,labels,kind", [
    ("homepage", {}, "protected"), ("nexus-backend", {"com.nexus.core": "true", "com.nexus.managed": "true"}, "protected"), ("ugos-sync", {}, "system"), ("portainer", {}, "system"), ("homedock-ui", {}, "system"),
    ("jellyfin", {"com.docker.compose.project": "media"}, "stack"), ("vieux", {}, "unidentified"), ("nexus-a-b", {"com.nexus.managed": "true"}, "managed"), ("nexus-faux", {}, "unidentified"), ("nexus-faux", {"com.nexus.managed": "true"}, "unidentified")])
def test_classification(name, labels, kind):
    c = classify(CFG, name, labels, True, kind == "managed")
    assert c["kind"] == kind and c["can_remove"] == (kind == "managed")
    if kind in ("protected", "system"):
        assert not c["can_control"] and not c["can_adopt"]


def test_agent_requires_token(env):
    from starlette.testclient import TestClient
    c = TestClient(env.agent_client.app)
    for r in env.agent_client.app.routes:
        for m in getattr(r, "methods", None) or []:
            code = c.request(m, r.path.format(cid="a", action="start", name="a", instance="a")).status_code
            assert code == (200 if r.path == "/healthz" else 401), (m, r.path, code)


def test_external_container_is_read_only(env):
    env.docker.add_external("jellyfin", labels={"com.docker.compose.project": "media"})
    a = env.s.agent
    for m, p in [("POST", "start"), ("POST", "stop"), ("POST", "restart"), ("DELETE", "")]:
        with pytest.raises(AgentError) as e:
            a.call(m, f"/v1/containers/jellyfin/{p}".rstrip("/"))
        assert e.value.status == 403
    with pytest.raises(AgentError):
        a.call("POST", "/v1/containers/jellyfin/rename", {"name": "nexus-vol"})
    assert not [c for c in env.docker.calls if c[0] in ("POST", "DELETE") and "jellyfin" in c[1]]


def test_external_secrets_are_masked(env):
    env.docker.add_external("bd")
    d = env.c.get("/api/docker/containers/bd").json()
    assert {e["name"]: e["value"] for e in d["environment"]} == {"DB_PASSWORD": "••••••", "MODE": "prod"}
    assert "ultra-secret" not in env.c.get("/api/docker/containers/bd/logs").text


def test_adoption_is_explicit_and_limited(env):
    env.docker.add_external("jellyfin", labels={"com.docker.compose.project": "media"})
    env.docker.add_external("portainer")
    p = env.c.get("/api/docker/containers/jellyfin/adoption").json()
    assert p["allowed"] and p["warnings"]
    assert env.c.post("/api/docker/containers/jellyfin/adopt/confirm", json={"confirm": "oui"}).status_code == 403
    assert env.c.post("/api/docker/containers/jellyfin/adopt/confirm", json={"confirm": "jellyfin"}).status_code == 200
    assert env.c.post("/api/docker/containers/jellyfin/stop").status_code == 200
    with pytest.raises(AgentError):
        env.s.agent.call("DELETE", "/v1/containers/jellyfin")
    assert env.c.post("/api/docker/containers/portainer/adopt/confirm", json={"confirm": "portainer"}).status_code == 403
    env.c.delete("/api/docker/containers/jellyfin/adopt")
    assert env.c.post("/api/docker/containers/jellyfin/start").status_code == 403


def test_external_resources_cannot_be_removed(env):
    env.docker.volumes["nextcloud_data"] = {"Name": "nextcloud_data", "Labels": None}
    a = env.s.agent
    for m, p in [("DELETE", "/v1/volumes/nextcloud_data"), ("DELETE", "/v1/networks/bridge")]:
        with pytest.raises(AgentError) as e:
            a.call(m, p)
        assert e.value.status == 403
    assert "nextcloud_data" in env.docker.volumes


def test_files_stay_inside_the_app(env):
    a = env.s.agent
    for body in ({"directories": ["/etc/x"]}, {"directories": ["/data/apps/autre/x"]}, {"files": [{"path": "../autre/x", "content": ""}]}, {"files": [{"path": "a/../../autre", "content": ""}]}):
        with pytest.raises(AgentError):
            a.call("POST", "/v1/apps/app/prepare", body)
    a.call("POST", "/v1/apps/app/prepare", {"files": [{"path": "c/x.conf", "content": "1"}]})
    a.call("POST", "/v1/apps/app/prepare", {"files": [{"path": "c/x.conf", "content": "2"}]})
    assert (env.fs / "data/apps/app/c/x.conf").read_text() == "1"
    with pytest.raises(AgentError):
        a.call("DELETE", "/v1/apps/app/data", path="../autre")


def test_symlink_is_refused(env):
    root = env.fs / "data/apps/app"
    root.mkdir()
    try:
        (root / "lien").symlink_to(env.fs, target_is_directory=True)
    except OSError:
        pytest.skip("Windows sans droit de créer des liens symboliques ; exécuté sous Linux")
    with pytest.raises(AgentError):
        env.s.agent.call("POST", "/v1/apps/app/prepare", {"directories": ["/data/apps/app/lien/x"]})


def test_parsers():
    t = "h\n 0: 0100007F:1F90 00000000:0000 0A x\n 1: 00000000:0016 00000000:0000 01 x\n"
    assert parse_sockets(t, "tcp") == [{"protocol": "tcp", "ip": "127.0.0.1", "port": 8080}]
    assert parse_sockets("h\n 0: 00000000000000000000000001000000:0035 0:0 07 x\n", "udp")[0]["ip"] == "::1"
    assert demux(b"\x01\0\0\0\0\0\0\x02ok\x02\0\0\0\0\0\0\x01!") == "ok!" and demux(b"tty brut") == "tty brut"


def test_config_refuses_weak_token(monkeypatch):
    monkeypatch.setenv("NEXUS_AGENT_TOKEN", "court")
    with pytest.raises(SystemExit):
        AgentConfig.from_env()
    monkeypatch.setenv("NEXUS_AGENT_TOKEN", "x" * 32)
    monkeypatch.setenv("NEXUS_AGENT_ALLOW", "tout")
    with pytest.raises(SystemExit):
        AgentConfig.from_env()


def test_dossiers_avec_droits_explicites(env, monkeypatch):
    """Sur UGOS, un dossier hérite d'une ACL qui exclut les utilisateurs internes des conteneurs, sauf après un chmod explicite."""
    import os
    seen, real = {}, os.chmod
    monkeypatch.setattr(os, "chmod", lambda p, m, **k: (seen.__setitem__(str(p).replace("\\", "/"), m), real(p, m, **k))[1])
    env.s.agent.call("POST", "/v1/apps/droits/prepare", {"directories": ["/data/apps/droits/a/b"], "uid": 0, "gid": 0})
    for d in ("droits", "droits/a", "droits/a/b"):
        assert [m for p, m in seen.items() if p.endswith("/data/apps/" + d)] == [0o755]


@pytest.mark.parametrize("code,text,status", [(28, "plus de place", 507), (13, "accès refusé", 500), (1, "refusée par le système", 500), (30, "lecture seule", 500)])
def test_disk_errors_are_explained(env, monkeypatch, code, text, status):
    from starlette.testclient import TestClient
    a = env.agent_client.app

    def boom():
        raise OSError(code, "x", "/volume3/apps")
    a.add_api_route("/boom", boom)
    r = TestClient(a).get("/boom")
    assert r.status_code == status and text in r.json()["detail"] and "/volume3/apps" in r.json()["detail"]


def test_scanner_uses_the_network_allowed_by_the_firewall(env):
    e = env.engine
    assert e._outside() == "bridge"
    env.docker.networks["nexus-core-edge"] = {"Id": "e" * 64, "Name": "nexus-core-edge", "Driver": "bridge", "Scope": "local", "Labels": {}}
    assert e._outside() == "bridge", "un réseau du même nom sans l'étiquette de NEXUS n'est pas utilisé"
    env.docker.networks["nexus-core-edge"]["Labels"] = {"com.nexus.core": "true"}
    assert e._outside() == "nexus-core-edge"
