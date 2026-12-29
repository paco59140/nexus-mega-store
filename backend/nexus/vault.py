"""NEXUS VAULT : secrets chiffrés au repos (AES-256-GCM). La clé vit dans un fichier séparé de la base et des sauvegardes."""
import base64
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MARK = "nx1:"
N = 2**15


class VaultError(RuntimeError):
    pass


def _kdf(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=N, r=8, p=1).derive(passphrase.encode())


class Vault:
    def __init__(self, key_file: Path):
        self.file = key_file
        if not key_file.exists():
            key_file.parent.mkdir(parents=True, exist_ok=True)
            self._write(key_file, AESGCM.generate_key(256))
        self._load()

    def _load(self) -> None:
        try:
            self.key = base64.b64decode(self.file.read_text().strip(), validate=True)
            self.aes = AESGCM(self.key)
        except ValueError as e:
            raise SystemExit(f"clé de chiffrement illisible : {self.file}") from e

    @staticmethod
    def _write(path: Path, key: bytes) -> None:
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(base64.b64encode(key).decode() + "\n")
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)

    def seal(self, text: str) -> str:
        n = os.urandom(12)
        return MARK + base64.b64encode(n + self.aes.encrypt(n, text.encode(), None)).decode()

    def open(self, text: str) -> str:
        """Une valeur non chiffrée (sauvegarde de la V1.0.0) est rendue telle quelle."""
        if not text.startswith(MARK):
            return text
        raw = base64.b64decode(text[len(MARK):])
        try:
            return self.aes.decrypt(raw[:12], raw[12:], None).decode()
        except InvalidTag as e:
            raise VaultError("secret illisible : il a été chiffré avec une autre clé. Restaurez la clé avec votre phrase de récupération.") from e

    # --- phrase de récupération : la clé, elle-même chiffrée, voyage dans les sauvegardes
    def wrap(self, passphrase: str) -> dict:
        if len(passphrase) < 12:
            raise VaultError("la phrase de récupération doit contenir au moins 12 caractères")
        salt, n = os.urandom(16), os.urandom(12)
        return {"kdf": "scrypt", "n": N, "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(n).decode(), "key": base64.b64encode(AESGCM(_kdf(passphrase, salt)).encrypt(n, self.key, b"nexus-key")).decode()}

    @staticmethod
    def unwrap(blob: dict, passphrase: str) -> bytes:
        b = {k: base64.b64decode(blob[k]) for k in ("salt", "nonce", "key")}
        try:
            return AESGCM(_kdf(passphrase, b["salt"])).decrypt(b["nonce"], b["key"], b"nexus-key")
        except InvalidTag as e:
            raise VaultError("phrase de récupération incorrecte") from e

    def can_open(self, text: str) -> bool:
        try:
            self.open(text)
            return True
        except VaultError:
            return False

    @staticmethod
    def opens(key: bytes, text: str) -> bool:
        raw = base64.b64decode(text[len(MARK):])
        try:
            AESGCM(key).decrypt(raw[:12], raw[12:], None)
            return True
        except InvalidTag:
            return False


def seal_existing(db) -> int:
    """Chiffre ce que la V1.0.0 gardait en clair, puis efface les anciennes pages de la base."""
    n = 0
    with db.tx():
        for table, cols, key in (("installs", ("secrets", "plan"), "id"), ("users", ("totp_secret",), "id")):
            for r in db.conn.execute(f"SELECT {key},{','.join(cols)} FROM {table}").fetchall():
                for c in cols:
                    if r[c] and not r[c].startswith(MARK):
                        db.conn.execute(f"UPDATE {table} SET {c}=? WHERE {key}=?", (db.vault.seal(r[c]), r[key]))
                        n += 1
        for r in db.conn.execute("SELECT key,value FROM settings WHERE key LIKE 'totp_pending:%'").fetchall():
            if not json.loads(r["value"]).startswith(MARK):
                db.conn.execute("DELETE FROM settings WHERE key=?", (r["key"],))
        if not db.setting("vault_check"):
            db.set_setting("vault_check", db.vault.seal("nexus"))
    if n:
        db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.conn.execute("VACUUM")
        db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return n
