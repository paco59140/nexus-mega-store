"""V1.2.0. Docker est simulé ici : ces tests ne prouvent pas le fonctionnement réel."""
import asyncio
import threading
import time

import httpx
import pytest
from conftest import SIMPLE, Env
from nexus import __version__
from nexus.backup import BackupError, purge_old_databases
from nexus.catalog import trust
from nexus.coffre import S3, Folder, Sftp
from nexus.vault import VaultError

PHRASE = "phrase pour les copies 2026"
A = {"sources": 1, "maintenance": "unknown", "released": "", "services": 0, "risk": "low", "state": "metadata", "license": "", "repository": "", "website": "", "documentation": ""}


class T:
    """Tâche minimale."""

    def __init__(self):
        self.secrets, self.logs = set(), []

    def log(self, x, level="info"):
        self.logs.append(x)

    def step(self, *a):
        pass

    progress = check = lambda self, *a: None


# --- indice de confiance -------------------------------------------------------
def test_inconnu_jamais_favorable():
    vide = trust.score(A)
    assert vide["score"] <= 10 and vide["coverage"] < 50 and vide["level"] == "insufficient"
    bon = {**A, "sources": 6, "maintenance": "active", "released": "2026-12-01", "services": 1, "state": "valid", "license": "MIT", "repository": "x", "website": "y"}
    full = trust.score(bon, 6)
    assert full["score"] == 100 == full["coverage"] and sum(d["points"] for d in full["details"]) == 100
    for k, v in {"license": "", "released": "", "repository": ""}.items():
        assert trust.score({**bon, k: v, **({"maintenance": "unknown"} if k == "released" else {})}, 6)["score"] < 100


def test_plafonds():
    bon = {**A, "sources": 6, "maintenance": "active", "released": "2026-12-01", "services": 1, "state": "valid", "license": "MIT", "repository": "x", "website": "y"}
    assert trust.score({**bon, "risk": "critical"}, 6)["score"] == 30
    r = trust.score({**bon, "maintenance": "abandoned"}, 6)
    assert r["score"] <= 45 and "abandonné" in (r["cap"] or "projet abandonné")
    assert trust.score({**bon, "state": "blocked"}, 6)["score"] == 15


def test_indice_dans_le_catalogue(env):
    env.load("web", SIMPLE)
    a = env.c.get("/api/catalog/apps?sort=trust").json()["items"][0]
    d = env.c.get(f"/api/catalog/apps/{a['id']}").json()["trust"]
    assert a["trust"] == d["score"] and a["coverage"] == d["coverage"] and "garantie" in d["note"]
    assert not env.c.get("/api/catalog/apps?trust_min=99").json()["total"]


# --- lecture incrémentale ------------------------------------------------------
def test_source_inchangee_non_telechargee(env, monkeypatch):
    from nexus.catalog import service
    from nexus.catalog.adapters import SourceTree
    db, n = env.s.db, []
    db.run("DELETE FROM sources")
    db.run("INSERT INTO sources(id,name,format,url) VALUES('s','S','compose','https://exemple.org/s')")
    rev = {"v": "r1"}
    monkeypatch.setattr(service, "download", lambda src, cache: (n.append(1), (SourceTree(files={"a/compose.yml": "services: {a: {image: 'x/a:1'}}"}), rev["v"]))[1])
    monkeypatch.setattr(service, "probe", lambda src: rev["v"])
    c = env.s.catalog
    assert c.sync_many(["s"])["unchanged"] == [] and len(n) == 1
    assert c.sync_many(["s"])["unchanged"] == ["s"] and len(n) == 1
    c.sync_many(["s"], True)
    assert len(n) == 2
    rev["v"] = "r2"
    c.sync_many(["s"])
    assert len(n) == 3
    db.run("UPDATE sources SET read_by='1.1.1'")  # nouvelle version de NEXUS : tout est relu
    c.sync_many(["s"])
    assert len(n) == 4 and db.val("SELECT read_by FROM sources") == __version__


# --- coffre --------------------------------------------------------------------
@pytest.fixture
def saved(env):
    assert env.install(env.load("web", SIMPLE), "web")["status"] == "done"
    env.s.coffre.copies = env.cfg.data_dir.parent / "copies"
    env.s.coffre.copies.mkdir()
    env.bid = env.run(env.c.post("/api/installs/web/backup"))["result"]["backup"]
    return env


def test_export_portable(saved, tmp_path):
    e = saved
    assert e.c.post(f"/api/backups/{e.bid}/export", json={"passphrase": "court"}).status_code == 422
    r = e.run(e.c.post(f"/api/backups/{e.bid}/export", json={"passphrase": PHRASE}))
    raw = e.c.get(r["result"]["download"]).content
    assert raw[:10] == b"NEXUSBAK1\n" and b"mot-de-passe-app" not in raw and e.s.db.vault.key not in raw
    assert e.as_role("operator").get(r["result"]["download"]).status_code == 403
    assert e.c.get("/api/exports/..%2Fnexus.db").status_code == 404
    f = tmp_path / "x.nexus"
    f.write_bytes(raw)
    co = e.s.coffre
    assert co.check(f, PHRASE)["target"] == "web"
    with pytest.raises(VaultError):
        co.check(f, "une autre phrase 123")
    with pytest.raises(BackupError, match="phrase"):
        co.check(f)
    for bad in (raw[:-1], raw[:-40], raw + b"x", raw[:len(raw) // 2] + bytes([raw[len(raw) // 2] ^ 1]) + raw[len(raw) // 2 + 1:], raw.replace(b'"app"', b'"apq"', 1)):
        f.write_bytes(bad)
        with pytest.raises((BackupError, VaultError)):
            co.check(f, PHRASE)


def test_import_sur_un_autre_nexus(saved, tmp_path):
    f = tmp_path / "x.nexus"
    saved.s.coffre.pack(saved.bid, f, PHRASE)
    with pytest.raises(BackupError, match="déjà"):
        saved.s.coffre.unpack(f, PHRASE)
    (tmp_path / "b").mkdir()
    b = Env(tmp_path / "b").setup()
    r = b.s.coffre.unpack(f, PHRASE)
    assert r["target"] == "web" and b.s.backups.verify(saved.bid)
    assert "mot-de-passe-app-123" in b.s.backups._saved(saved.bid)["secrets"]
    assert "mot-de-passe-app-123" not in (b.s.backups.path(saved.bid) / "install.json").read_text()


def test_copie_dossier_et_retention(saved):
    e = saved
    d = e.c.post("/api/destinations", json={"kind": "folder", "name": "Autre disque", "config": {"path": "nexus"}, "keep": 1}).json()["id"]
    t = e.c.post(f"/api/destinations/{d}/test").json()
    assert t["ok"] and "même disque" in t["warning"]
    r = e.run(e.c.post(f"/api/backups/{e.bid}/copy/{d}"))
    assert r["status"] == "failed" and "phrase de récupération" in r["error"]
    e.c.put("/api/backups/recovery", json={"passphrase": PHRASE})
    assert e.run(e.c.post(f"/api/backups/{e.bid}/copy/{d}"))["status"] == "done"
    # Une autre application dont le nom finit pareil n'est pas concernée par la rétention de « web ».
    other = e.s.coffre.copies / "nexus/20260101-000000-mon-web-abcd.nexus"
    other.write_bytes(b"x")
    e.s.db.run("INSERT INTO copies VALUES('o',?,?,1,'',1,1)", (d, other.name))
    two = e.run(e.c.post("/api/installs/web/backup"))["result"]["backup"]
    assert e.run(e.c.post(f"/api/backups/{two}/copy/{d}"))["result"]["pruned"] == 1
    assert other.exists() and e.c.get(f"/api/destinations/{d}/files").json() == sorted([f"{two}.nexus", other.name], reverse=True)
    e.c.delete(f"/api/backups/{two}")
    assert e.run(e.c.post(f"/api/destinations/{d}/fetch", json={"name": f"{two}.nexus"}))["status"] == "done"
    assert e.c.post(f"/api/backups/{two}/verify").json()["ok"]
    assert e.run(e.c.post(f"/api/destinations/{d}/fetch", json={"name": "../nexus.db"}))["status"] == "failed"


def test_copie_abimee_jamais_annoncee(saved, monkeypatch):
    e = saved
    e.c.put("/api/backups/recovery", json={"passphrase": PHRASE})
    d = e.s.coffre.save("folder", "D", {}, {}, 5)
    monkeypatch.setattr(Folder, "get", lambda self, name, dest: dest.write_bytes(b"autre"))
    r = e.run(e.c.post(f"/api/backups/{e.bid}/copy/{d}"))
    assert r["status"] == "failed" and "non confirmée" in r["error"]
    assert e.s.db.one("SELECT verified FROM copies")["verified"] is None and e.c.get("/api/destinations").json()["items"][0]["copies"] == 0


def test_sauvegarde_planifiee_copiee_et_echec_signale(saved):
    e = saved
    e.c.put("/api/backups/recovery", json={"passphrase": PHRASE})
    e.s.coffre.save("folder", "D", {}, {}, 5)
    e.s.db.run("INSERT INTO schedules VALUES('web',24,3,0)")
    e.s.monitor.on_tick(time.time())
    t = e.wait(e.s.db.val("SELECT id FROM tasks WHERE title LIKE 'Sauvegarde planifiée%' ORDER BY created DESC LIMIT 1"))
    assert t["status"] == "done" and t["result"]["copies"] == ["D"]
    e.s.coffre.copies = e.cfg.data_dir / "absent"
    with pytest.raises(BackupError, match="locale .* est valide, mais"):
        e.s.coffre.after(T(), e.bid)


def test_dossier_hors_de_l_emplacement(saved):
    for p in ("../x", "a/../../b", ".cache", "a/.."):
        with pytest.raises(BackupError):
            saved.s.coffre.save("folder", "D", {"path": p}, {}, 5)
    assert saved.as_role("operator").post("/api/destinations", json={"kind": "folder", "name": "x"}).status_code == 403


def test_s3(tmp_path):
    store, parts, auth = {}, {}, []

    def srv(q: httpx.Request):
        auth.append(q.headers["authorization"])
        k, body = q.url.path.removeprefix("/seau/"), q.read()
        if q.method == "PUT" and "partNumber" in q.url.params:
            parts[int(q.url.params["partNumber"])] = body
            return httpx.Response(200, headers={"etag": '"e"'})
        if q.method == "PUT":
            store[k] = body
        elif q.method == "POST" and "uploads" in q.url.params:
            return httpx.Response(200, text="<r><UploadId>u1</UploadId></r>")
        elif q.method == "POST":
            store[k] = b"".join(parts[i] for i in sorted(parts))
        elif q.method == "DELETE":
            store.pop(k, None)
        elif "list-type" in q.url.params:
            return httpx.Response(200, text='<L xmlns="http://s3.amazonaws.com/doc/2006-03-01/">' + "".join(f"<Contents><Key>{x}</Key></Contents>" for x in store) + "</L>")
        else:
            return httpx.Response(200, content=store[k]) if k in store else httpx.Response(404, text="<Error><Code>NoSuchKey</Code></Error>")
        return httpx.Response(200)
    cfg, sec = S3.clean({"endpoint": "https://s3.exemple.org", "bucket": "seau", "prefix": "nexus"}, {"access_key": "AK", "secret_key": "très-secret"}, {})
    x = S3(cfg, sec, httpx.MockTransport(srv))
    f, g = tmp_path / "f", tmp_path / "g"
    f.write_bytes(b"a" * 5000)
    import nexus.coffre as m
    x.put(f, "a.nexus", m.sha256(f))
    old, m.PART = m.PART, 2000
    try:
        x.put(f, "b.nexus", m.sha256(f))
    finally:
        m.PART = old
    x.get("b.nexus", g)
    assert g.read_bytes() == f.read_bytes() and x.names() == ["a.nexus", "b.nexus"] and all("très-secret" not in a and "SignedHeaders=host;x-amz-content-sha256;x-amz-date" in a for a in auth)
    with pytest.raises(BackupError, match="NoSuchKey"):
        x.get("absent", g)
    for bad in ({"endpoint": "file:///etc", "bucket": "seau"}, {"endpoint": "https://u:p@x", "bucket": "seau"}, {"endpoint": "https://x", "bucket": "../x"}):
        with pytest.raises(BackupError):
            S3.clean(bad, sec, {})


def test_sftp(tmp_path, monkeypatch):
    import asyncssh
    for n in ("LOGNAME", "USER", "LNAME", "USERNAME"):  # comme dans le conteneur, où le compte n'a pas de nom
        monkeypatch.delenv(n, raising=False)
    (tmp_path / "srv").mkdir()
    loop, ready, box = asyncio.new_event_loop(), threading.Event(), {}
    cfg, sec = Sftp.clean({"host": "127.0.0.1", "port": 1, "user": "nexus", "path": "copies"}, {}, {})
    assert "PRIVATE" in sec["key"] and "PRIVATE" not in str(cfg) and cfg["public_key"].startswith("ssh-ed25519 ")

    async def start(key=None):
        return await asyncssh.listen("127.0.0.1", box.get("port", 0), server_host_keys=[key or asyncssh.generate_private_key("ssh-ed25519")], authorized_client_keys=asyncssh.import_authorized_keys(cfg["public_key"]), sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(tmp_path / "srv").encode()))

    def serve():
        asyncio.set_event_loop(loop)
        box["srv"] = loop.run_until_complete(start())
        box["port"] = box["srv"].get_port()
        ready.set()
        loop.run_forever()
    threading.Thread(target=serve, daemon=True).start()
    assert ready.wait(10)
    x = Sftp({**cfg, "port": box["port"]}, sec)
    f, g = tmp_path / "f", tmp_path / "g"
    f.write_bytes(b"b" * 70000)
    x.prepare()
    assert x.config["fingerprint"].startswith("SHA256:")
    x.put(f, "a.nexus", "")
    x.put(f, "a.nexus", "")
    x.get("a.nexus", g)
    assert g.read_bytes() == f.read_bytes() and "a.nexus" in x.names()
    x.delete("a.nexus")
    assert "a.nexus" not in x.names()
    with pytest.raises(BackupError, match="accès refusé"):
        Sftp(x.config, {"key": asyncssh.generate_private_key("ssh-ed25519").export_private_key().decode()}).names()

    async def swap():
        box["srv"].close()
        await box["srv"].wait_closed()
        box["srv"] = await start()
    asyncio.run_coroutine_threadsafe(swap(), loop).result(10)
    with pytest.raises(BackupError, match="empreinte différente"):
        x.names()
    loop.call_soon_threadsafe(loop.stop)


def test_anciennes_bases_retirees(tmp_path):
    import os
    for i in range(6):
        for ext in ("", "-wal"):
            f = tmp_path / f"nexus-avant-restauration-2026010{i}-000000.db{ext}"
            f.write_bytes(b"x")
            os.utime(f, (1e9 + i, 1e9 + i))
    (tmp_path / "nexus.db").write_bytes(b"x")
    assert purge_old_databases(tmp_path) == 3 and len(list(tmp_path.iterdir())) == 7


# --- bouclier, compatibilité, centre Docker, recherche ---------------------------
def test_compatibilite():
    from nexus import compat
    for i, want in (({"os": "Debian GNU/Linux 12", "vendor": "UGREEN"}, "ugos"), ({"os": "Debian GNU/Linux 13"}, "debian"), ({"os": "Docker Desktop"}, "desktop"), ({"os": "Unraid OS 7"}, "unraid"), ({"os": "Debian GNU/Linux 12", "kernel": "6.8.12-4-pve"}, "proxmox"),
                    ({"os": "Debian GNU/Linux 12", "kernel": "6.12.1+rpt-rpi-v8"}, "raspberry"), ({"vendor": "Synology Inc."}, "synology"), ({"os": "Arch Linux"}, "other")):
        assert compat.detect(i) == want, i
    vide = compat.report({})
    assert all(c["status"] == "unknown" for c in vide["checks"]) and vide["level"] == "theoretical"
    r = compat.report({"os": "Debian GNU/Linux 13", "arch": "aarch64", "docker_version": "20.10.5", "memory": 4 << 30})
    assert r["level"] == "theoretical" and not r["ok"] and {c["id"]: c["status"] for c in r["checks"]}["docker"] == "bad"
    assert not [p for p in r["platforms"] if p["level"] == "certified"]  # aucune certification sans essai complet


def test_expositions():
    from nexus.shield import exposures
    d = {"privileged": False, "network_mode": "bridge", "cap_add": [], "devices": [], "mounts": [], "security_opt": []}
    assert exposures(d) == []
    x = exposures({**d, "privileged": True, "network_mode": "host", "pid_mode": "host", "cap_add": ["CAP_SYS_ADMIN", "CHOWN"], "security_opt": ["seccomp=unconfined"], "mounts": [
        {"type": "bind", "source": "/var/run/docker.sock", "rw": False}, {"type": "bind", "source": "/etc", "rw": False}, {"type": "bind", "source": "/etc/localtime", "rw": False}, {"type": "bind", "source": "/volume1/media", "rw": True}]})
    assert "socket Docker" in x and "dossier système /etc (lecture seule)" in x and "capacité SYS_ADMIN" in x and len(x) == 7


def test_bouclier_et_centre(env):
    assert env.install(env.load("web", SIMPLE), "web")["status"] == "done"
    r = env.c.get("/api/security/shield").json()
    st = {c["id"]: c["status"] for c in r["checks"]}
    assert st["https"] == st["recovery"] == st["copy"] == st["totp"] == "warn" and st["cve"] == "unknown" and st["privileged"] in ("ok", "warn")
    assert {c["id"]: c["status"] for c in env.c.get("/api/security/shield", headers={"X-Forwarded-Proto": "https"}).json()["checks"]}["https"] == "ok"
    assert env.as_role("viewer").get("/api/security/shield").status_code == 403
    o = env.c.get("/api/docker/overview").json()
    g = next(g for g in o["groups"] if g["id"] == "web")
    assert g["kind"] == "managed" and g["containers"][0]["can_control"] and o["counts"]["containers"] >= 1
    f = env.c.get("/api/search?q=web").json()
    assert f["installs"][0]["id"] == "web" and any(x["kind"] == "container" for x in f["docker"]) and f["apps"]
    assert env.c.get("/api/search?q=w").json()["apps"] == [] and env.c.get("/api/compatibility").json()["checks"]


def test_docker_muet_donne_inconnu(env, monkeypatch):
    from nexus.agent import AgentError

    def ko(*a, **k):
        raise AgentError("Docker ne répond pas", 503)
    monkeypatch.setattr(env.s.agent, "get", ko)
    st = {c["id"]: c["status"] for c in env.c.get("/api/security/shield?fresh=true").json()["checks"]}
    assert st["privileged"] == st["socket"] == st["ports"] == "unknown"
    assert all(c["status"] == "unknown" for c in env.c.get("/api/compatibility").json()["checks"] if c["id"] != "disk")


def test_cookie_reserve_a_https(env):
    from conftest import PASSWORD
    body = {"username": "chef", "password": PASSWORD}
    assert "secure" not in env.c.post("/api/auth/login", json=body).headers["set-cookie"].lower()
    assert "secure" in env.c.post("/api/auth/login", json=body, headers={"X-Forwarded-Proto": "https"}).headers["set-cookie"].lower()


def test_certificat(tmp_path):
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from nexus.shield import certificate
    assert certificate(tmp_path) == {"enabled": False}
    k, n = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "nexus")])
    now = datetime.now(timezone.utc)
    c = x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(1).not_valid_before(now - timedelta(1)).not_valid_after(now + timedelta(20, 60)).add_extension(x509.SubjectAlternativeName([x509.DNSName("nas.local")]), False).sign(k, hashes.SHA256())
    from cryptography.hazmat.primitives.serialization import Encoding
    (tmp_path / "https").mkdir()
    (tmp_path / "https/cert.pem").write_bytes(c.public_bytes(Encoding.PEM))
    r = certificate(tmp_path)
    assert r["days"] == 20 and r["names"] == ["nas.local"]
    (tmp_path / "https/cert.pem").write_text("n'importe quoi")
    assert "illisible" in certificate(tmp_path)["error"]


def test_https_autorite_locale(tmp_path):
    """Chaîne vérifiée par un vrai échange TLS, et refusée pour un nom que l'autorité n'a pas le droit de signer."""
    import ssl

    from cryptography import x509
    from nexus import tls
    for d in ("https", "ca", "public", "source"):
        (tmp_path / d).mkdir()
    assert tls.main(["local", "192.168.1.5,,NAS.local"], tmp_path) == 0
    ca = (tmp_path / "ca/ca.pem").read_bytes()
    assert not (tmp_path / "public/key.pem").exists() and not (tmp_path / "https/ca.key").exists()

    def handshake(host):
        srv, cli = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), ssl.create_default_context(cadata=ca.decode())
        srv.load_cert_chain(tmp_path / "https/cert.pem", tmp_path / "https/key.pem")
        a, b, c, d = (ssl.MemoryBIO() for _ in range(4))
        s, k = srv.wrap_bio(a, b, server_side=True), cli.wrap_bio(c, d, server_hostname=host)
        for _ in range(6):
            for o in (k, s):
                try:
                    o.do_handshake()
                except ssl.SSLWantReadError:
                    pass
                a.write(d.read())
                c.write(b.read())
        return k.version()
    assert handshake("nas.local") and handshake("192.168.1.5")
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake("banque.example")
    first = x509.load_pem_x509_certificate((tmp_path / "https/cert.pem").read_bytes()).serial_number
    assert tls.main(["local", "nas.local"], tmp_path) == 0 and (tmp_path / "ca/ca.pem").read_bytes() == ca  # renouvellement : même autorité
    assert x509.load_pem_x509_certificate((tmp_path / "https/cert.pem").read_bytes()).serial_number != first
    assert tls.main(["local", "autre.local"], tmp_path) == 0 and (tmp_path / "ca/ca.pem").read_bytes() != ca  # nouveau nom : nouvelle autorité
    before = (tmp_path / "https/cert.pem").read_bytes()
    for bad in ("", "a b", "x;rm", "1.2.3.999"):
        assert tls.main(["local", bad], tmp_path) == 1
    (tmp_path / "source/cert.pem").write_bytes(before)
    (tmp_path / "source/key.pem").write_bytes((tmp_path / "ca/ca.key").read_bytes())
    assert tls.main(["custom"], tmp_path) == 1 and (tmp_path / "https/cert.pem").read_bytes() == before  # clé d'un autre certificat
    (tmp_path / "source/key.pem").write_bytes((tmp_path / "https/key.pem").read_bytes())
    assert tls.main(["custom"], tmp_path) == 0 and not (tmp_path / "public/ca.pem").exists()
