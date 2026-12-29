"""Comptes, sessions, TOTP, limitation des tentatives."""
import base64
import hashlib
import hmac
import os
import re
import secrets
import struct
import time
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .db import DB

ROLES = ["viewer", "operator", "admin"]
IDLE, MAX_AGE = 2 * 3600, 7 * 86400
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_DUMMY = _ph.hash("nexus-dummy-password")


class AuthError(Exception):
    def __init__(self, msg: str, status: int = 401, code: str = ""):
        super().__init__(msg)
        self.status, self.code = status, code


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def totp(secret: str, counter: int) -> str:
    """RFC 6238, SHA-1, 6 chiffres, pas de 30 s."""
    d = hmac.new(base64.b32decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    o = d[-1] & 15
    return f"{(struct.unpack('>I', d[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def check_password_rules(username: str, password: str) -> None:
    if not 12 <= len(password) <= 256:
        raise AuthError("le mot de passe doit contenir entre 12 et 256 caractères", 422)
    if username.lower() in password.lower() or len(set(password)) < 6:
        raise AuthError("mot de passe trop prévisible", 422)


class Auth:
    def __init__(self, db: DB, data_dir: Path):
        self.db, self.setup_file = db, data_dir / "setup-code"
        if self.needs_setup() and not self.setup_file.exists():
            fd = os.open(self.setup_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(8))

    def needs_setup(self) -> bool:
        return not self.db.val("SELECT 1 FROM users LIMIT 1")

    def setup(self, code: str, username: str, password: str, ip: str) -> dict:
        self._throttle(f"setup:{ip}")
        with self.db.tx():
            if not self.needs_setup():
                raise AuthError("l'administrateur existe déjà", 409)
            expected = self.setup_file.read_text().strip() if self.setup_file.exists() else ""
            ok = bool(expected) and hmac.compare_digest(code.strip().encode(), expected.encode())
            u = self.create_user(username, password, "admin") if ok else None
        if not u:
            self._fail(f"setup:{ip}")
            raise AuthError("code d'installation incorrect", 403)
        self.setup_file.unlink(missing_ok=True)
        return u

    def create_user(self, username: str, password: str, role: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,31}", username):
            raise AuthError("nom d'utilisateur invalide (3 à 32 caractères : lettres, chiffres, . _ -)", 422)
        if role not in ROLES:
            raise AuthError("rôle inconnu", 422)
        check_password_rules(username, password)
        if self.db.val("SELECT 1 FROM users WHERE username=?", (username,)):
            raise AuthError("ce nom d'utilisateur existe déjà", 409)
        uid = self.db.run("INSERT INTO users(username,password_hash,role,created) VALUES(?,?,?,?)", (username, _ph.hash(password), role, time.time())).lastrowid
        return self.db.one("SELECT id,username,role FROM users WHERE id=?", (uid,))

    # --- limitation --------------------------------------------------------
    def _throttle(self, *keys: str) -> None:
        now = time.time()
        for k in keys:
            u = self.db.val("SELECT until FROM login_failures WHERE key=?", (k,))
            if u and u > now:
                raise AuthError(f"trop de tentatives, réessayez dans {int(u - now) + 1} s", 429)

    def _fail(self, *keys: str) -> None:
        now = time.time()
        for k in keys:
            free = 5 if not k.startswith("ip:") else 20
            r = self.db.one("SELECT * FROM login_failures WHERE key=?", (k,))
            n = r["count"] + 1 if r and now - r["last"] < 86400 else 1
            wait = min(3600, 30 * 2 ** (n - free)) if n >= free else 0
            self.db.run("INSERT OR REPLACE INTO login_failures VALUES(?,?,?,?)", (k, n, now + wait, now))

    # --- connexion ---------------------------------------------------------
    def _password_ok(self, user: dict | None, password: str) -> bool:
        try:
            _ph.verify(user["password_hash"] if user else _DUMMY, password[:256])
            return user is not None
        except (VerificationError, InvalidHashError):
            return False

    def _totp_ok(self, user: dict, code: str) -> bool:
        now = int(time.time() // 30)
        for c in (now - 1, now, now + 1):
            if c > user["totp_last"] and hmac.compare_digest(totp(user["totp_secret"], c), re.sub(r"\D", "", code)):
                self.db.run("UPDATE users SET totp_last=? WHERE id=?", (c, user["id"]))
                return True
        return False

    def login(self, username: str, password: str, code: str, ip: str, agent: str) -> tuple[str, dict]:
        keys = (f"user:{username.lower()[:64]}:{ip}", f"ip:{ip}")
        self._throttle(*keys)
        u = self.db.one("SELECT * FROM users WHERE username=?", (username,))
        if not self._password_ok(u, password) or u["disabled"]:
            self._fail(*keys)
            raise AuthError("identifiants incorrects")
        if u["totp_secret"]:
            if not code:
                raise AuthError("code de vérification requis", 401, "totp_required")
            if not self._totp_ok(u, code):
                self._fail(*keys)
                raise AuthError("code de vérification incorrect", 401, "totp_required")
        self.db.run("DELETE FROM login_failures WHERE key=?", (keys[0],))
        if _ph.check_needs_rehash(u["password_hash"]):
            self.db.run("UPDATE users SET password_hash=? WHERE id=?", (_ph.hash(password), u["id"]))
        token, now = secrets.token_urlsafe(32), time.time()
        self.db.run("DELETE FROM sessions WHERE expires<? OR seen<?", (now, now - IDLE))
        self.db.run("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?)", (_h(token), u["id"], secrets.token_urlsafe(24), now, now, now + MAX_AGE, ip, agent[:200]))
        return token, self.session(token)

    def session(self, token: str | None) -> dict | None:
        if not token:
            return None
        now = time.time()
        s = self.db.one("SELECT s.token_hash,s.csrf,s.seen,s.expires,u.id,u.username,u.role,u.totp_secret IS NOT NULL totp FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND u.disabled=0", (_h(token),))
        if not s:
            return None
        if s["expires"] < now or s["seen"] < now - IDLE:
            self.db.run("DELETE FROM sessions WHERE token_hash=?", (s["token_hash"],))
            return None
        if now - s["seen"] > 60:
            self.db.run("UPDATE sessions SET seen=? WHERE token_hash=?", (now, s["token_hash"]))
        return s

    def logout(self, token: str) -> None:
        self.db.run("DELETE FROM sessions WHERE token_hash=?", (_h(token),))

    def change_password(self, uid: int, old: str, new: str, keep: str) -> None:
        u = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        self._throttle(f"pw:{uid}")
        if not self._password_ok(u, old):
            self._fail(f"pw:{uid}")
            raise AuthError("mot de passe actuel incorrect", 403)
        check_password_rules(u["username"], new)
        self.db.run("UPDATE users SET password_hash=? WHERE id=?", (_ph.hash(new), uid))
        self.db.run("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (uid, keep))

    def update_user(self, uid: int, actor: int, role: str | None, disabled: bool | None, password: str | None) -> None:
        with self.db.tx():
            u = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
            if not u:
                raise AuthError("utilisateur introuvable", 404)
            new_role = role or u["role"]
            if new_role not in ROLES:
                raise AuthError("rôle inconnu", 422)
            off = u["disabled"] if disabled is None else int(disabled)
            self._keep_admin(uid, removing=new_role != "admin" or bool(off))
            if password:
                check_password_rules(u["username"], password)
                self.db.run("UPDATE users SET password_hash=? WHERE id=?", (_ph.hash(password), uid))
            self.db.run("UPDATE users SET role=?,disabled=? WHERE id=?", (new_role, off, uid))
            if uid != actor:
                self.db.run("DELETE FROM sessions WHERE user_id=?", (uid,))

    def delete_user(self, uid: int) -> None:
        with self.db.tx():
            self._keep_admin(uid, True)
            self.db.run("DELETE FROM users WHERE id=?", (uid,))

    def _keep_admin(self, uid: int, removing: bool) -> None:
        if removing and not self.db.val("SELECT 1 FROM users WHERE role='admin' AND disabled=0 AND id<>?", (uid,)):
            raise AuthError("il doit rester au moins un administrateur actif", 409)

    # --- TOTP --------------------------------------------------------------
    def totp_begin(self, uid: int) -> dict:
        s = base64.b32encode(secrets.token_bytes(20)).decode()
        self.db.set_setting(f"totp_pending:{uid}", self.db.vault.seal(s))
        name = self.db.val("SELECT username FROM users WHERE id=?", (uid,))
        return {"secret": s, "uri": f"otpauth://totp/NEXUS%20MEGA%20STORE:{name}?secret={s}&issuer=NEXUS%20MEGA%20STORE"}

    def totp_enable(self, uid: int, code: str) -> None:
        s = self.db.vault.open(self.db.setting(f"totp_pending:{uid}") or "")
        now = int(time.time() // 30)
        if not s or re.sub(r"\D", "", code) not in {totp(s, now - 1), totp(s, now), totp(s, now + 1)}:
            raise AuthError("code incorrect", 422)
        self.db.run("UPDATE users SET totp_secret=?,totp_last=? WHERE id=?", (self.db.vault.seal(s), now, uid))
        self.db.run("DELETE FROM settings WHERE key=?", (f"totp_pending:{uid}",))

    def totp_disable(self, uid: int, password: str) -> None:
        self._throttle(f"pw:{uid}")
        if not self._password_ok(self.db.one("SELECT * FROM users WHERE id=?", (uid,)), password):
            self._fail(f"pw:{uid}")
            raise AuthError("mot de passe incorrect", 403)
        self.db.run("UPDATE users SET totp_secret=NULL WHERE id=?", (uid,))
