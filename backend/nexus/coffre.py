"""BACKUP VAULT : copies chiffrées des sauvegardes, export portable, destinations extérieures.

Un fichier .nexus est une archive tar chiffrée par blocs en AES-256-GCM. Chaque bloc est lié à l'en-tête, à son rang et à la fin du fichier :
un bloc modifié, déplacé ou manquant fait échouer la lecture. La clé du fichier est elle-même chiffrée, par la clé de NEXUS ou par une phrase."""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import struct
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .backup import BackupError, Backups, sha256
from .tasks import Task
from .vault import VaultError, _kdf

MAGIC, CHUNK, PART = b"NEXUSBAK1\n", 1 << 20, 64 << 20
NAME = re.compile(r"[\w.-]{1,120}")
KINDS = {"folder": "Dossier", "sftp": "SFTP", "s3": "Stockage S3"}


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def lock(key: bytes, passphrase: str) -> dict:
    salt, n = os.urandom(16), os.urandom(12)
    return {"kdf": "scrypt", "salt": b64(salt), "nonce": b64(n), "key": b64(AESGCM(_kdf(passphrase, salt)).encrypt(n, key, b"nexus-export"))}


def unlock(blob: dict, passphrase: str) -> bytes:
    b = {k: base64.b64decode(blob[k]) for k in ("salt", "nonce", "key")}
    try:
        return AESGCM(_kdf(passphrase, b["salt"])).decrypt(b["nonce"], b["key"], b"nexus-export")
    except InvalidTag as e:
        raise VaultError("phrase incorrecte") from e


class Sealer(io.RawIOBase):
    """Écrit un flux chiffré. close() pose le dernier bloc : sans lui, le fichier est refusé à la lecture."""

    def __init__(self, f, header: dict, key: bytes):
        h = json.dumps(header).encode()
        f.write(MAGIC + struct.pack(">I", len(h)) + h)
        self.f, self.aes, self.tag, self.n, self.buf = f, AESGCM(key), hashlib.sha256(h).digest(), 0, bytearray()

    def writable(self):
        return True

    def _put(self, data: bytes, last: bool) -> None:
        nonce = struct.pack(">IQ", int(last), self.n)
        out = self.aes.encrypt(nonce, data, self.tag)
        self.f.write(struct.pack(">I", len(out) | (0x80000000 if last else 0)) + out)
        self.n += 1

    def write(self, b):
        self.buf += b
        while len(self.buf) > CHUNK:
            self._put(bytes(self.buf[:CHUNK]), False)
            del self.buf[:CHUNK]
        return len(b)

    def close(self):
        if not self.closed:
            self._put(bytes(self.buf), True)
        super().close()


def header(f) -> tuple[dict, bytes]:
    if f.read(len(MAGIC)) != MAGIC:
        raise BackupError("ce fichier n'est pas une sauvegarde NEXUS chiffrée")
    n = struct.unpack(">I", f.read(4).rjust(4, b"\0"))[0]
    if not 2 <= n <= 65536:
        raise BackupError("en-tête de sauvegarde illisible")
    raw = f.read(n)
    try:
        h = json.loads(raw)
        return {"id": str(h["id"]), "kind": str(h["kind"]), "target": str(h["target"]), "created": float(h["created"]), "nexus": str(h["nexus"]), "keys": dict(h["keys"])}, raw
    except (ValueError, KeyError, TypeError) as e:
        raise BackupError("en-tête de sauvegarde illisible") from e


class Opener(io.RawIOBase):
    def __init__(self, f, raw_header: bytes, key: bytes):
        self.f, self.aes, self.tag, self.n, self.buf, self.end = f, AESGCM(key), hashlib.sha256(raw_header).digest(), 0, b"", False

    def readable(self):
        return True

    def _next(self) -> None:
        head = self.f.read(4)
        if len(head) < 4:
            raise BackupError("sauvegarde chiffrée incomplète : la fin du fichier manque")
        n = struct.unpack(">I", head)[0]
        last, n = bool(n >> 31), n & 0x7FFFFFFF
        if n > CHUNK + 16:
            raise BackupError("sauvegarde chiffrée altérée")
        try:
            self.buf = self.aes.decrypt(struct.pack(">IQ", int(last), self.n), self.f.read(n), self.tag)
        except (InvalidTag, ValueError) as e:
            raise BackupError("sauvegarde chiffrée altérée") from e
        self.n += 1
        if last:
            self.end = True
            if self.f.read(1):
                raise BackupError("données ajoutées après la fin de la sauvegarde")

    def readinto(self, b):
        while not self.buf and not self.end:
            self._next()
        n = min(len(b), len(self.buf))
        b[:n], self.buf = self.buf[:n], self.buf[n:]
        return n


class Coffre:
    def __init__(self, backups: Backups, copies_root: Path):
        self.b, self.db, self.copies = backups, backups.db, copies_root
        self.tmp = backups.cfg.data_dir / "exports"
        shutil.rmtree(self.tmp, ignore_errors=True)  # fichiers de travail d'un arrêt précédent
        self.tmp.mkdir(mode=0o700)

    # --- fichier chiffré ---------------------------------------------------
    def pack(self, bid: str, out: Path, passphrase: str = "") -> dict:
        """Chiffre une sauvegarde contrôlée, puis relit entièrement le résultat."""
        man, d = self.b.verify(bid), self.b.path(bid)
        need = sum(f["size"] for f in man["files"])
        self.b._room(need)
        key = AESGCM.generate_key(256)
        if passphrase:
            if len(passphrase) < 12:
                raise VaultError("la phrase doit contenir au moins 12 caractères")
            keys = {"phrase": lock(key, passphrase)}
        else:
            rec = self.db.setting("recovery_key")
            if not rec:
                raise BackupError("définissez d'abord la phrase de récupération : sans elle, une copie chiffrée serait illisible si ce serveur était perdu")
            keys = {"nexus": self.db.vault.seal(b64(key)), "recuperation": rec}
        h = {"id": bid, "kind": man["kind"], "target": man["target"], "created": man["created"], "nexus": man["nexus"], "keys": keys}
        try:
            with out.open("wb") as f:
                z = Sealer(f, h, key)
                with tarfile.open(fileobj=z, mode="w|") as t:
                    # La clé de la base voyage dans la partie chiffrée : la copie se restaure sur un autre serveur.
                    k = tarfile.TarInfo("cle")
                    raw = b64(self.db.vault.key).encode()
                    k.size, k.mode = len(raw), 0o600
                    t.addfile(k, io.BytesIO(raw))
                    for n in ["manifest.json", *(x["name"] for x in man["files"])]:
                        t.add(d / n, n, recursive=False)
                z.close()
                f.flush()
                os.fsync(f.fileno())
            self._read(out, key, None, {x["name"]: x["sha256"] for x in man["files"]})
        except BaseException:
            out.unlink(missing_ok=True)
            raise
        return {"id": bid, "size": out.stat().st_size, "sha256": sha256(out)}

    def _key(self, h: dict, passphrase: str) -> bytes:
        k = h["keys"]
        if "phrase" in k:
            if not passphrase:
                raise BackupError("saisissez la phrase choisie lors de l'export")
            return unlock(k["phrase"], passphrase)
        if "nexus" in k and self.db.vault.can_open(k["nexus"]):
            return base64.b64decode(self.db.vault.open(k["nexus"]))
        if not passphrase:
            raise BackupError("cette copie vient d'une autre installation : saisissez sa phrase de récupération")
        raw = base64.b64decode(k["nexus"][4:])
        try:
            return base64.b64decode(AESGCM(self.db.vault.unwrap(k["recuperation"], passphrase)).decrypt(raw[:12], raw[12:], None))
        except InvalidTag as e:
            raise VaultError("phrase de récupération incorrecte") from e

    def _read(self, src: Path, key: bytes, dest: Path | None, expect: dict | None = None) -> tuple[dict, bytes]:
        """Relit tout le fichier et contrôle chaque empreinte. dest : où déposer les fichiers, ou None pour un simple contrôle."""
        sums, man, vkey = {}, b"", b""
        with src.open("rb") as f:
            _, raw = header(f)
            op = io.BufferedReader(Opener(f, raw, key), CHUNK)
            try:
                with tarfile.open(fileobj=op, mode="r|") as t:
                    for m in t:
                        if not m.isreg() or not NAME.fullmatch(m.name) or m.name.startswith(".") or m.name in sums:
                            raise BackupError(f"élément refusé dans la sauvegarde : {m.name[:80]}")
                        r, h = t.extractfile(m), hashlib.sha256()
                        w = (dest / m.name).open("xb") if dest and m.name != "cle" else None
                        small = b""
                        try:
                            while c := r.read(CHUNK):
                                h.update(c)
                                w and w.write(c)
                                if m.name in ("cle", "manifest.json"):
                                    small += c
                                    if len(small) > 8 << 20:
                                        raise BackupError("manifeste de sauvegarde trop gros")
                        finally:
                            w and w.close()
                        sums[m.name] = h.hexdigest()
                        vkey = small if m.name == "cle" else vkey
                        man = small if m.name == "manifest.json" else man
                while op.read(CHUNK):
                    pass
            except (tarfile.TarError, EOFError) as e:
                raise BackupError("sauvegarde chiffrée illisible") from e
        try:
            info = json.loads(man)
            known = {x["name"]: x["sha256"] for x in info["files"]}
        except (ValueError, KeyError, TypeError) as e:
            raise BackupError("manifeste de sauvegarde absent ou illisible") from e
        sums.pop("cle", None)
        sums.pop("manifest.json", None)
        if sums != known or (expect is not None and known != expect):
            raise BackupError("empreintes différentes : cette sauvegarde est altérée")
        return info, base64.b64decode(vkey)

    def check(self, src: Path, passphrase: str = "") -> dict:
        with src.open("rb") as f:
            h, _ = header(f)
        man, _ = self._read(src, self._key(h, passphrase), None)
        return {"id": man["id"], "kind": man["kind"], "target": man["target"], "files": len(man["files"])}

    def unpack(self, src: Path, passphrase: str = "") -> dict:
        """Importe un fichier chiffré : la sauvegarde rejoint la liste, rien n'est restauré."""
        with src.open("rb") as f:
            h, _ = header(f)
        key = self._key(h, passphrase)
        bid = h["id"]
        if not NAME.fullmatch(bid) or bid.startswith("."):
            raise BackupError("identifiant de sauvegarde refusé")
        if (self.b.root / bid).exists() or self.db.val("SELECT 1 FROM backups WHERE id=?", (bid,)):
            raise BackupError("cette sauvegarde est déjà dans la liste")
        self.b._room(src.stat().st_size)
        d = self.b.root / f".{bid}.partial"
        d.mkdir(mode=0o700)
        try:
            man, vkey = self._read(src, key, d)
            if man["id"] != bid or man["kind"] not in ("app", "nexus"):
                raise BackupError("manifeste et en-tête ne correspondent pas")
            if vkey and vkey != self.db.vault.key:
                self._rekey(d, man, vkey, passphrase)
            d.rename(self.b.root / bid)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        self.b.rescan()
        self.b.verify(bid)
        return {"backup": bid, "kind": man["kind"], "target": man["target"]}

    def _rekey(self, d: Path, man: dict, vkey: bytes, passphrase: str) -> None:
        """Sauvegarde d'un autre NEXUS : ses secrets sont chiffrés de nouveau pour celui-ci."""
        if man["kind"] == "nexus":
            if not man.get("recovery"):
                n, salt = os.urandom(12), os.urandom(16)
                man["recovery"] = {"kdf": "scrypt", "n": 2**15, "salt": b64(salt), "nonce": b64(n), "key": b64(AESGCM(_kdf(passphrase, salt)).encrypt(n, vkey, b"nexus-key"))}
        else:
            f = d / "install.json"
            s, aes = json.loads(f.read_text(encoding="utf-8")), AESGCM(vkey)
            for k in ("plan", "secrets"):
                if s[k].startswith("nx1:"):
                    raw = base64.b64decode(s[k][4:])
                    s[k] = self.db.vault.seal(aes.decrypt(raw[:12], raw[12:], None).decode())
            f.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
            for x in man["files"]:
                if x["name"] == f.name:
                    x.update(size=f.stat().st_size, sha256=sha256(f))
        (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- destinations ------------------------------------------------------
    def all(self) -> list[dict]:
        out = []
        for r in self.db.all("SELECT * FROM destinations ORDER BY name"):
            c = json.loads(r["config"])
            out.append({k: r[k] for k in ("id", "kind", "name", "enabled", "keep", "checked", "error")} | {"config": c, "copies": self.db.val("SELECT COUNT(*) FROM copies WHERE destination_id=? AND verified IS NOT NULL", (r["id"],)), "last": self.db.val("SELECT MAX(at) FROM copies WHERE destination_id=?", (r["id"],))})
        return out

    def save(self, kind: str, name: str, config: dict, secret: dict, keep: int, did: str = "") -> str:
        old = self.db.one("SELECT * FROM destinations WHERE id=?", (did,)) if did else None
        if did and (not old or old["kind"] != kind):
            raise KeyError("destination introuvable")
        cls = {"folder": Folder, "sftp": Sftp, "s3": S3}.get(kind)
        if not cls:
            raise BackupError("type de destination inconnu")
        cur = json.loads(old["secret"]) if old and old["secret"] else {}
        cfg, sec = cls.clean(config, {**cur, **{k: v for k, v in secret.items() if v}}, json.loads(old["config"]) if old else {})
        did = did or uuid.uuid4().hex[:12]
        self.db.run("INSERT INTO destinations(id,kind,name,config,secret,keep,created) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,config=excluded.config,secret=excluded.secret,keep=excluded.keep,checked=NULL,error=''",
                    (did, kind, name[:80], json.dumps(cfg), self.db.vault.seal(json.dumps(sec)), keep, time.time()))
        return did

    def _dest(self, did: str):
        r = self.db.one("SELECT * FROM destinations WHERE id=?", (did,))
        if not r:
            raise KeyError("destination introuvable")
        c, s = json.loads(r["config"]), json.loads(r["secret"] or "{}")
        return r, Folder(c, self.copies, self.b.root) if r["kind"] == "folder" else Sftp(c, s) if r["kind"] == "sftp" else S3(c, s)

    def test(self, did: str) -> dict:
        """Écrit, relit puis efface un petit fichier. Retient l'empreinte d'un serveur SFTP à la première connexion."""
        r, d = self._dest(did)
        try:
            warn = d.prepare()
            if d.config != json.loads(r["config"]):
                self.db.run("UPDATE destinations SET config=? WHERE id=?", (json.dumps(d.config), did))
            with tempfile.TemporaryDirectory(dir=self.tmp) as t:
                a, b, n = Path(t) / "a", Path(t) / "b", f"essai-nexus-{uuid.uuid4().hex[:8]}.tmp"
                a.write_bytes(os.urandom(2048))
                d.put(a, n, sha256(a))
                try:
                    d.get(n, b)
                    if sha256(a) != sha256(b):
                        raise BackupError("le fichier relu est différent du fichier envoyé")
                finally:
                    d.delete(n)
        except (OSError, RuntimeError, httpx.HTTPError) as e:
            why = str(e)[:300] or type(e).__name__
            if isinstance(e, (TimeoutError, httpx.TimeoutException)) or isinstance(e.__cause__, TimeoutError):
                why = "aucune réponse. L'adresse est fausse, ou un pare-feu bloque ce port (UGREEN : NEXUS_COPIES_TARGET dans .env, puis scripts/gardien.sh)"
            self.db.run("UPDATE destinations SET checked=?,error=? WHERE id=?", (time.time(), why, did))
            raise BackupError(f"destination inutilisable : {why}") from e
        self.db.run("UPDATE destinations SET checked=?,error='' WHERE id=?", (time.time(), did))
        return {"ok": True, "warning": warn, "fingerprint": d.config.get("fingerprint", "")}

    def copy(self, t: Task, bid: str, did: str) -> dict:
        """Copie chiffrée, puis relecture complète chez la destination : une copie n'est annoncée qu'après ce contrôle."""
        r, d = self._dest(did)
        d.prepare()
        man = self.b.verify(bid)
        name = f"{bid}.nexus"
        with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
            f = Path(tmp) / name
            t.step(1, 3, "Chiffrement et relecture")
            p = self.pack(bid, f)
            t.check()
            t.step(2, 3, f"Envoi vers {r['name']} ({p['size'] >> 20} Mio)")
            self.db.run("INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?,?,NULL)", (bid, did, name, p["size"], p["sha256"], time.time()))
            try:
                d.put(f, name, p["sha256"])
                f.unlink()
                t.step(3, 3, "Relecture de la copie envoyée")
                back = Path(tmp) / "relu"
                d.get(name, back)
                if sha256(back) != p["sha256"]:
                    raise BackupError("la copie relue chez la destination est différente")
            except (OSError, RuntimeError, httpx.HTTPError) as e:
                self.db.run("UPDATE destinations SET error=?,checked=? WHERE id=?", (str(e)[:300], time.time(), did))
                raise BackupError(f"copie non confirmée vers {r['name']} : {str(e)[:300]}") from e
        self.db.run("UPDATE copies SET verified=? WHERE backup_id=? AND destination_id=?", (time.time(), bid, did))
        self.db.run("UPDATE destinations SET error='',checked=? WHERE id=?", (time.time(), did))
        old = self.db.all("SELECT c.* FROM copies c WHERE c.destination_id=? AND c.verified IS NOT NULL AND c.name LIKE ? ORDER BY c.at DESC LIMIT -1 OFFSET ?", (did, f"{'_' * 8}-{'_' * 6}-{man['target'][:40]}-____.nexus", max(1, r["keep"])))
        gone = 0
        for o in old:
            try:
                d.delete(o["name"])
                self.db.run("DELETE FROM copies WHERE backup_id=? AND destination_id=?", (o["backup_id"], did))
                gone += 1
            except (OSError, RuntimeError, httpx.HTTPError) as e:
                t.log(f"ancienne copie {o['name']} non retirée : {e}", "warn")
        return {"copy": name, "destination": r["name"], "size": p["size"], "pruned": gone}

    def after(self, t: Task, bid: str) -> dict:
        """Après une sauvegarde planifiée : une copie vers chaque destination active. Un échec est signalé, jamais masqué."""
        done, bad = [], {}
        for r in self.db.all("SELECT id,name FROM destinations WHERE enabled=1"):
            try:
                self.copy(t, bid, r["id"])
                done.append(r["name"])
            except (BackupError, VaultError) as e:
                bad[r["name"]] = str(e)
                t.log(f"{r['name']} : {e}", "error")
        if bad:
            raise BackupError(f"la sauvegarde locale {bid} est valide, mais la copie extérieure a échoué : " + " ; ".join(f"{k} : {v}" for k, v in bad.items()))
        return {"copies": done}

    def remote(self, did: str) -> list[str]:
        _, d = self._dest(did)
        d.prepare()
        return sorted((n for n in d.names() if n.endswith(".nexus") and NAME.fullmatch(n)), reverse=True)[:500]

    def fetch(self, t: Task, did: str, name: str, passphrase: str) -> dict:
        if not NAME.fullmatch(name) or not name.endswith(".nexus"):
            raise BackupError("nom de copie refusé")
        _, d = self._dest(did)
        d.prepare()
        if passphrase:
            t.secrets.add(passphrase)
        with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
            f = Path(tmp) / "copie"
            t.step(1, 2, "Récupération de la copie")
            d.get(name, f)
            t.step(2, 2, "Déchiffrement et contrôle")
            return self.unpack(f, passphrase)


class Folder:
    """Dossier du serveur monté dans /copies : autre disque, ou partage SMB/NFS déjà monté par le système."""

    def __init__(self, config: dict, root: Path, backups: Path | None = None):
        self.config, self.root, self.backups = config, root, backups

    @staticmethod
    def clean(c: dict, s: dict, old: dict) -> tuple[dict, dict]:
        p = str(c.get("path", "")).strip("/ ")
        if p and not all(re.fullmatch(r"[\w][\w .-]{0,80}", x) for x in p.split("/")):
            raise BackupError("sous-dossier invalide")
        return {"path": p}, {}

    @property
    def dir(self) -> Path:
        d = (self.root / self.config["path"]).resolve()
        if not d.is_relative_to(self.root.resolve()):
            raise BackupError("dossier hors de l'emplacement des copies")
        return d

    def prepare(self) -> str:
        if not self.root.is_dir():
            raise BackupError("aucun dossier de copies n'est relié à NEXUS (NEXUS_COPIES_DIR dans .env)")
        self.dir.mkdir(parents=True, exist_ok=True)
        same = self.backups and self.dir.stat().st_dev == self.backups.stat().st_dev
        return "Ce dossier est sur le même disque que les sauvegardes : il ne protège pas d'une panne de ce disque." if same else ""

    def put(self, f: Path, name: str, sha: str) -> None:
        if shutil.disk_usage(self.dir).free < f.stat().st_size + (64 << 20):
            raise BackupError("espace insuffisant dans le dossier des copies")
        tmp = self.dir / f".{name}.partial"
        try:
            shutil.copyfile(f, tmp)
            with tmp.open("rb+") as x:
                os.fsync(x.fileno())
            tmp.replace(self.dir / name)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, name: str, dest: Path) -> None:
        shutil.copyfile(self.dir / name, dest)

    def delete(self, name: str) -> None:
        (self.dir / name).unlink(missing_ok=True)

    def names(self) -> list[str]:
        return [x.name for x in self.dir.iterdir() if x.is_file()]


class Sftp:
    """SFTP avec empreinte du serveur retenue : un serveur différent est refusé."""

    def __init__(self, config: dict, secret: dict):
        self.config, self.secret = config, secret

    @staticmethod
    def clean(c: dict, s: dict, old: dict) -> tuple[dict, dict]:
        import asyncssh
        host, user, path = str(c.get("host", "")).strip(), str(c.get("user", "")).strip(), str(c.get("path", "")).strip() or "."
        if not re.fullmatch(r"[A-Za-z0-9][\w.:-]{0,200}", host) or not re.fullmatch(r"[\w.@-]{1,64}", user) or ".." in path.split("/") or not re.fullmatch(r"[\w./ -]{1,300}", path):
            raise BackupError("adresse, compte ou dossier SFTP invalide")
        port = int(c.get("port") or 22)
        if not 1 <= port <= 65535:
            raise BackupError("port invalide")
        out = {"host": host, "port": port, "user": user, "path": path.rstrip("/") or "/"}
        if (old.get("host"), old.get("port")) == (host, port):
            out |= {k: old[k] for k in ("host_key", "fingerprint") if k in old}
        if not s.get("key"):  # clé propre à cette destination : seule sa partie publique est affichée
            k = asyncssh.generate_private_key("ssh-ed25519", comment="nexus-mega-store")
            s = {**s, "key": k.export_private_key().decode()}
        out["public_key"] = asyncssh.import_private_key(s["key"]).export_public_key().decode().strip()
        return out, {k: s[k] for k in ("key", "password") if s.get(k)}

    def _run(self, fn):
        import asyncio

        import asyncssh
        os.environ.setdefault("LOGNAME", "nexus")  # le conteneur tourne sous un numéro sans nom, qu'asyncssh refuse

        async def go():
            c = self.config
            if not c.get("host_key"):
                hk = await asyncio.wait_for(asyncssh.get_server_host_key(c["host"], c["port"], config=None), 20)
                self.config = c = {**c, "host_key": hk.export_public_key().decode().strip(), "fingerprint": hk.get_fingerprint()}
            known = asyncssh.import_public_key(c["host_key"])
            async with asyncssh.connect(c["host"], c["port"], username=c["user"], password=self.secret.get("password"), client_keys=[asyncssh.import_private_key(self.secret["key"])], agent_path=None, config=None, connect_timeout=20, login_timeout=30,
                                        keepalive_interval=30, known_hosts=lambda *_: ([known], [], [], [], [], [], [])) as conn, conn.start_sftp_client() as s:
                return await fn(s)
        try:
            return asyncio.run(go())
        except asyncssh.HostKeyNotVerifiable as e:
            raise BackupError("le serveur SFTP n'est plus celui de la première connexion (empreinte différente) : envoi refusé") from e
        except asyncssh.PermissionDenied as e:
            raise BackupError("accès refusé par le serveur SFTP : ajoutez la clé publique de NEXUS à ce compte, ou vérifiez le mot de passe") from e
        except (asyncssh.Error, OSError) as e:
            raise BackupError(f"SFTP : {str(e)[:200] or type(e).__name__}") from e

    def _p(self, name: str) -> str:
        return f"{self.config['path'].rstrip('/')}/{name}"

    def prepare(self) -> str:
        async def fn(s):
            await s.makedirs(self.config["path"], exist_ok=True)
        self._run(fn)
        return ""

    def put(self, f: Path, name: str, sha: str) -> None:
        async def fn(s):
            await s.put(str(f), self._p(name + ".partial"))
            if await s.exists(self._p(name)):
                await s.remove(self._p(name))
            await s.rename(self._p(name + ".partial"), self._p(name))
        self._run(fn)

    def get(self, name: str, dest: Path) -> None:
        async def fn(s):
            await s.get(self._p(name), str(dest))
        self._run(fn)

    def delete(self, name: str) -> None:
        async def fn(s):
            if await s.exists(self._p(name)):
                await s.remove(self._p(name))
        self._run(fn)

    def names(self) -> list[str]:
        async def fn(s):
            return [str(x) for x in await s.listdir(self.config["path"])]
        return self._run(fn)


class S3:
    """Stockage compatible S3 (signature AWS v4), sans bibliothèque supplémentaire."""

    def __init__(self, config: dict, secret: dict, transport=None):
        self.config, self.secret, self.transport = config, secret, transport

    @staticmethod
    def clean(c: dict, s: dict, old: dict) -> tuple[dict, dict]:
        u = urlsplit(str(c.get("endpoint", "")).strip().rstrip("/"))
        bucket, prefix = str(c.get("bucket", "")).strip(), str(c.get("prefix", "")).strip("/ ")
        if u.scheme not in ("https", "http") or not u.hostname or u.username or u.query or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,62}", bucket) or (prefix and not re.fullmatch(r"[\w./-]{1,200}", prefix)):
            raise BackupError("adresse, compartiment ou préfixe S3 invalide")
        if not s.get("access_key") or not s.get("secret_key"):
            raise BackupError("clé d'accès et clé secrète S3 requises")
        return {"endpoint": f"{u.scheme}://{u.netloc}{u.path}", "bucket": bucket, "prefix": prefix, "region": re.sub(r"[^\w-]", "", str(c.get("region") or "us-east-1"))}, {k: s[k] for k in ("access_key", "secret_key")}

    def _send(self, method: str, name: str = "", query: dict | None = None, body=b"", sha: str = "", size: int | None = None, stream_to: Path | None = None) -> httpx.Response:
        c = self.config
        u = urlsplit(c["endpoint"])
        key = "/".join(x for x in (c["prefix"], name) if x) if name else ""
        path = f"{u.path}/{c['bucket']}" + (f"/{quote(key, safe='/-_.~')}" if key else "")
        q = "&".join(f"{quote(k, safe='-_.~')}={quote(str(v), safe='-_.~')}" for k, v in sorted((query or {}).items()))
        now = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        sha = sha or hashlib.sha256(body if isinstance(body, bytes) else b"").hexdigest()
        h = {"host": u.netloc, "x-amz-content-sha256": sha, "x-amz-date": now}
        names = ";".join(h)
        scope = f"{now[:8]}/{c['region']}/s3/aws4_request"
        canon = "\n".join([method, path, q, *(f"{k}:{v}" for k, v in h.items()), "", names, sha])
        k = b"AWS4" + self.secret["secret_key"].encode()
        for p in (now[:8], c["region"], "s3", "aws4_request"):
            k = hmac.new(k, p.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, f"AWS4-HMAC-SHA256\n{now}\n{scope}\n{hashlib.sha256(canon.encode()).hexdigest()}".encode(), hashlib.sha256).hexdigest()
        h["authorization"] = f"AWS4-HMAC-SHA256 Credential={self.secret['access_key']}/{scope}, SignedHeaders={names}, Signature={sig}"
        if size is not None:
            h["content-length"] = str(size)
        with httpx.Client(timeout=httpx.Timeout(30, read=300, write=300), follow_redirects=False, transport=self.transport, trust_env=False) as x, x.stream(method, f"{u.scheme}://{u.netloc}{path}" + (f"?{q}" if q else ""), headers=h, content=body or None) as r:
            if r.status_code >= 300 and not (method == "DELETE" and r.status_code == 404):
                r.read()
                code = re.search(r"<Code>([\w.]{1,60})</Code>", r.text)
                raise BackupError(f"S3 : réponse {r.status_code}" + (f" ({code[1]})" if code else ""))
            if stream_to:
                with stream_to.open("wb") as f:
                    for b in r.iter_bytes(CHUNK):
                        f.write(b)
            else:
                r.read()
            return r

    def prepare(self) -> str:
        return "Connexion S3 sans HTTPS : les données sont déjà chiffrées, mais préférez une adresse https://." if self.config["endpoint"].startswith("http://") else ""

    def put(self, f: Path, name: str, sha: str) -> None:
        size = f.stat().st_size
        if size <= PART:
            self._send("PUT", name, body=f.read_bytes(), sha=sha)
            return
        up = re.search(r"<UploadId>([^<]+)</UploadId>", self._send("POST", name, {"uploads": ""}).text)
        if not up:
            raise BackupError("S3 : envoi en plusieurs parties refusé")
        try:
            tags, part = [], max(PART, size // 9000)
            with f.open("rb") as z:
                while b := z.read(part):
                    tags.append(self._send("PUT", name, {"partNumber": len(tags) + 1, "uploadId": up[1]}, body=b).headers.get("etag", ""))
            xml = "<CompleteMultipartUpload>" + "".join(f"<Part><PartNumber>{i}</PartNumber><ETag>{e}</ETag></Part>" for i, e in enumerate(tags, 1)) + "</CompleteMultipartUpload>"
            if "<Error>" in self._send("POST", name, {"uploadId": up[1]}, body=xml.encode()).text:
                raise BackupError("S3 : assemblage de l'envoi refusé")
        except BaseException:
            try:
                self._send("DELETE", name, {"uploadId": up[1]})
            except (BackupError, httpx.HTTPError):
                pass
            raise

    def get(self, name: str, dest: Path) -> None:
        self._send("GET", name, stream_to=dest)

    def delete(self, name: str) -> None:
        self._send("DELETE", name)

    def names(self) -> list[str]:
        import xml.etree.ElementTree as ET
        pre, out, token = self.config["prefix"] + "/" if self.config["prefix"] else "", [], ""
        while len(out) < 5000:
            raw = self._send("GET", query={"list-type": 2, "prefix": pre, **({"continuation-token": token} if token else {})}).content
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise BackupError("S3 : réponse refusée")
            x = ET.fromstring(raw)
            out += [e.text.removeprefix(pre) for e in x.iter() if e.tag.endswith("}Key") or e.tag == "Key"]
            token = next((e.text for e in x.iter() if e.tag.endswith("NextContinuationToken")), "")
            if not token:
                break
        return [n for n in out if "/" not in n]
