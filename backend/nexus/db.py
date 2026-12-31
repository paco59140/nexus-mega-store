"""SQLite : une connexion par fil d'exécution, migrations numérotées."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .vault import MARK, Vault, seal_existing

MIGRATIONS = [
    """
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN('admin','operator','viewer')), totp_secret TEXT, totp_last INTEGER NOT NULL DEFAULT 0,
      disabled INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
    CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL, expires REAL NOT NULL, ip TEXT, agent TEXT);
    CREATE TABLE login_failures(key TEXT PRIMARY KEY, count INTEGER NOT NULL, until REAL NOT NULL, last REAL NOT NULL);
    CREATE TABLE audit(id INTEGER PRIMARY KEY, at REAL NOT NULL, user TEXT, action TEXT NOT NULL, target TEXT, result TEXT NOT NULL, detail TEXT);
    CREATE TABLE sources(id TEXT PRIMARY KEY, name TEXT NOT NULL, format TEXT NOT NULL, url TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '',
      license TEXT NOT NULL DEFAULT '', homepage TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, builtin INTEGER NOT NULL DEFAULT 0,
      priority INTEGER NOT NULL DEFAULT 50, note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'never', error TEXT NOT NULL DEFAULT '',
      last_sync REAL, revision TEXT NOT NULL DEFAULT '', entries INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE templates(id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE, entry TEXT NOT NULL,
      app_id TEXT, manifest TEXT NOT NULL, hash TEXT NOT NULL, state TEXT NOT NULL, risk TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(source_id, entry));
    CREATE INDEX templates_app ON templates(app_id);
    CREATE TABLE template_history(id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, entry TEXT NOT NULL, app_id TEXT, at REAL NOT NULL, change TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
    CREATE INDEX history_app ON template_history(app_id);
    CREATE TABLE import_errors(source_id TEXT NOT NULL, entry TEXT NOT NULL, error TEXT NOT NULL, PRIMARY KEY(source_id, entry));
    CREATE TABLE apps(id TEXT PRIMARY KEY, name TEXT NOT NULL, sort TEXT NOT NULL, logo TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', description_fr TEXT NOT NULL DEFAULT '',
      category TEXT NOT NULL, subcategory TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', repository TEXT NOT NULL DEFAULT '',
      license TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, risk TEXT NOT NULL, sources INTEGER NOT NULL, variants INTEGER NOT NULL, services INTEGER NOT NULL, architectures TEXT NOT NULL DEFAULT '', template_id INTEGER, updated REAL NOT NULL);
    CREATE INDEX apps_cat ON apps(category, sort);
    CREATE INDEX apps_state ON apps(state, sort);
    CREATE VIRTUAL TABLE apps_fts USING fts5(id UNINDEXED, name, tags, publisher, description, tokenize='unicode61 remove_diacritics 2', prefix='2 3');
    CREATE TABLE categories(id TEXT PRIMARY KEY, fr TEXT NOT NULL, en TEXT NOT NULL, custom INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 100);
    CREATE TABLE app_overrides(app_id TEXT PRIMARY KEY, category TEXT, description_fr TEXT, description_fr_by TEXT);
    CREATE TABLE installs(id TEXT PRIMARY KEY, app_id TEXT, template_id INTEGER, name TEXT NOT NULL, manifest TEXT NOT NULL, plan TEXT NOT NULL, secrets TEXT NOT NULL DEFAULT '{}',
      status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, verified INTEGER NOT NULL DEFAULT 0, critical INTEGER NOT NULL DEFAULT 0, auto_update INTEGER NOT NULL DEFAULT 0, report TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE tests(template_hash TEXT PRIMARY KEY, app_id TEXT, level TEXT NOT NULL, at REAL NOT NULL, detail TEXT NOT NULL DEFAULT '');
    CREATE TABLE tasks(id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', user TEXT, status TEXT NOT NULL, step INTEGER NOT NULL DEFAULT 0, steps INTEGER NOT NULL DEFAULT 0,
      progress REAL NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, started REAL, finished REAL);
    CREATE TABLE task_logs(id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, at REAL NOT NULL, level TEXT NOT NULL, text TEXT NOT NULL);
    CREATE INDEX task_logs_task ON task_logs(task_id, id);
    CREATE TABLE backups(id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL, size INTEGER NOT NULL, files TEXT NOT NULL, verified REAL, ok INTEGER);
    CREATE TABLE schedules(target TEXT PRIMARY KEY, every_hours INTEGER NOT NULL, keep INTEGER NOT NULL, next REAL NOT NULL);
    CREATE TABLE scans(image TEXT PRIMARY KEY, at REAL NOT NULL, result TEXT NOT NULL);
    CREATE TABLE updates(install_id TEXT PRIMARY KEY REFERENCES installs(id) ON DELETE CASCADE, checked REAL NOT NULL, available INTEGER NOT NULL, detail TEXT NOT NULL);
    CREATE TABLE update_history(id INTEGER PRIMARY KEY, install_id TEXT NOT NULL, at REAL NOT NULL, from_version TEXT, to_version TEXT, result TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
    CREATE TABLE metrics(at REAL NOT NULL, name TEXT NOT NULL, cpu REAL, memory REAL, rx REAL, tx REAL);
    CREATE INDEX metrics_name ON metrics(name, at);
    CREATE TABLE checks(at REAL NOT NULL, install_id TEXT NOT NULL, ok INTEGER, status INTEGER, ms REAL, error TEXT);
    CREATE INDEX checks_install ON checks(install_id, at);
    CREATE TABLE port_reservations(port INTEGER NOT NULL, protocol TEXT NOT NULL, owner TEXT NOT NULL, until REAL NOT NULL, PRIMARY KEY(port, protocol));
    """,
    # 2 : V1.1.0
    """
    CREATE TABLE pending_ops(install_id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, at REAL NOT NULL);
    """,
    # 3 : fiches enrichies, décisions manuelles, instantanés de sources. La table « apps » est recalculée au démarrage.
    """
    DROP TABLE apps;
    CREATE TABLE apps(id TEXT PRIMARY KEY, name TEXT NOT NULL, sort TEXT NOT NULL, logo TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', description_fr TEXT NOT NULL DEFAULT '',
      category TEXT NOT NULL, subcategory TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', repository TEXT NOT NULL DEFAULT '',
      license TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, risk TEXT NOT NULL, sources INTEGER NOT NULL, variants INTEGER NOT NULL, services INTEGER NOT NULL, architectures TEXT NOT NULL DEFAULT '', template_id INTEGER, updated REAL NOT NULL,
      documentation TEXT NOT NULL DEFAULT '', released TEXT NOT NULL DEFAULT '', min_memory INTEGER NOT NULL DEFAULT 0, gpu TEXT NOT NULL DEFAULT 'none', stars INTEGER NOT NULL DEFAULT 0, pulls INTEGER NOT NULL DEFAULT 0,
      storage INTEGER NOT NULL DEFAULT 0, ports TEXT NOT NULL DEFAULT '', maintenance TEXT NOT NULL DEFAULT 'unknown', badges TEXT NOT NULL DEFAULT '[]', badge_ids TEXT NOT NULL DEFAULT ',');
    CREATE INDEX apps_cat ON apps(category, sort);
    CREATE INDEX apps_state ON apps(state, sort);
    CREATE TABLE catalog_decisions(id INTEGER PRIMARY KEY, at REAL NOT NULL, user TEXT, kind TEXT NOT NULL CHECK(kind IN('merge','split')), data TEXT NOT NULL, undone REAL);
    CREATE TABLE source_snapshots(id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE, at REAL NOT NULL, revision TEXT NOT NULL, entries INTEGER NOT NULL, complete INTEGER NOT NULL, data BLOB NOT NULL);
    CREATE TABLE favorites(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, app_id TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(user_id, app_id));
    CREATE TABLE lab_runs(id INTEGER PRIMARY KEY, template_hash TEXT NOT NULL, app_id TEXT, name TEXT NOT NULL, category TEXT NOT NULL, at REAL NOT NULL, host TEXT NOT NULL, level INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE INDEX lab_app ON lab_runs(app_id);
    ALTER TABLE sources ADD COLUMN every_hours INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sources ADD COLUMN next_sync REAL NOT NULL DEFAULT 0;
    ALTER TABLE sources ADD COLUMN seconds REAL NOT NULL DEFAULT 0;
    ALTER TABLE tests ADD COLUMN host TEXT NOT NULL DEFAULT '';
    ALTER TABLE tests ADD COLUMN memory INTEGER NOT NULL DEFAULT 0;
    """,
    # 4 : sauvegarde liée à chaque mise à jour, pour un retour volontaire.
    """
    ALTER TABLE update_history ADD COLUMN backup TEXT NOT NULL DEFAULT '';
    """,
    # 5 : V1.1.1, conversations de l'assistant (contenu chiffré).
    """
    CREATE TABLE conversations(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
    CREATE INDEX conversations_user ON conversations(user_id, updated);
    CREATE TABLE messages(id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL, extra TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL);
    CREATE INDEX messages_conv ON messages(conversation_id, id);
    """,
    # 6 : V1.2.0, indice de confiance, lecture incrémentale des sources, coffre des sauvegardes.
    """
    ALTER TABLE apps ADD COLUMN trust INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE apps ADD COLUMN coverage INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX apps_trust ON apps(trust);
    ALTER TABLE sources ADD COLUMN read_at REAL NOT NULL DEFAULT 0;
    ALTER TABLE sources ADD COLUMN read_by TEXT NOT NULL DEFAULT '';
    CREATE TABLE destinations(id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN('folder','sftp','s3')), name TEXT NOT NULL, config TEXT NOT NULL, secret TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, keep INTEGER NOT NULL DEFAULT 5, created REAL NOT NULL, checked REAL, error TEXT NOT NULL DEFAULT '');
    CREATE TABLE copies(backup_id TEXT NOT NULL, destination_id TEXT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE, name TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, at REAL NOT NULL, verified REAL, PRIMARY KEY(backup_id, destination_id));
    """,
    # 7 : V1.2.3, historique des configurations. « custom » est chiffré : il contient les secrets de la version gardée.
    """
    CREATE TABLE config_history(id INTEGER PRIMARY KEY, install_id TEXT NOT NULL, at REAL NOT NULL, user TEXT, kind TEXT NOT NULL, ok INTEGER NOT NULL, changes TEXT NOT NULL, custom TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
    CREATE INDEX config_history_install ON config_history(install_id, id);
    """,
]


class DB:
    def __init__(self, path: Path, key_file: Path | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write = threading.RLock()
        self.vault = Vault(key_file or self.path.parent / "secret.key")
        self.migrate()
        seal_existing(self)

    def _row(self, r: sqlite3.Row) -> dict:
        return {k: self.vault.open(v) if isinstance(v, str) and v.startswith(MARK) else v for k, v in dict(r).items()}

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            for p in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON", "secure_delete=ON", "busy_timeout=30000", "cache_size=-4000"):
                c.execute(f"PRAGMA {p}")
            self._local.conn = c
        return c

    def migrate(self) -> None:
        v = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if v > len(MIGRATIONS):
            raise RuntimeError(f"base créée par une version plus récente (schéma {v})")
        if 0 < v < len(MIGRATIONS):
            self._copy_before(v)
        for i, sql in enumerate(MIGRATIONS[v:], v + 1):
            self.conn.executescript(f"BEGIN; {sql}; PRAGMA user_version={i}; COMMIT;")

    def _copy_before(self, v: int) -> None:
        """Copie contrôlée de la base avant sa conversion. Sans elle, la conversion ne commence pas."""
        f = self.path.with_name(f"nexus-avant-schema-{len(MIGRATIONS)}-depuis-{v}.db")
        tmp = f.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        c = sqlite3.connect(tmp)
        try:
            self.conn.backup(c)
            ok = c.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            c.close()
        if ok != "ok":
            tmp.unlink()
            raise RuntimeError(f"base abîmée ({ok}) : conversion refusée, rien n'a été modifié")
        tmp.replace(f)

    @contextmanager
    def tx(self):
        with self._write:
            c = self.conn
            if c.in_transaction:
                yield c
                return
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def run(self, sql: str, args=()) -> sqlite3.Cursor:
        with self._write:
            return self.conn.execute(sql, args)

    def all(self, sql: str, args=()) -> list[dict]:
        return [self._row(r) for r in self.conn.execute(sql, args)]

    def one(self, sql: str, args=()) -> dict | None:
        r = self.conn.execute(sql, args).fetchone()
        return self._row(r) if r else None

    def val(self, sql: str, args=()):
        r = self.conn.execute(sql, args).fetchone()
        return None if not r else self.vault.open(r[0]) if isinstance(r[0], str) and r[0].startswith(MARK) else r[0]

    def setting(self, key: str, default=None):
        v = self.val("SELECT value FROM settings WHERE key=?", (key,))
        return default if v is None else json.loads(v)

    def set_setting(self, key: str, value) -> None:
        self.run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def audit(self, user: str | None, action: str, target: str = "", result: str = "ok", detail: str = "") -> None:
        self.run("INSERT INTO audit(at,user,action,target,result,detail) VALUES(?,?,?,?,?,?)", (time.time(), user, action, target, result, detail[:1000]))
