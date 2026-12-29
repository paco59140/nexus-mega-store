"""NEXUS TASK ENGINE : file locale, une voie pour Docker et une pour les tâches de fond."""
import json
import queue
import re
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from contextlib import contextmanager

from .db import DB


class Cancelled(Exception):
    pass


class Task:
    def __init__(self, engine: "Tasks", tid: str):
        self.e, self.id, self.cancel = engine, tid, threading.Event()
        self.secrets: set[str] = set()
        self._last = 0.0
        self.shielded = False

    def mask(self, s: str) -> str:
        for x in sorted(self.secrets, key=len, reverse=True):
            if len(x) >= 6:
                s = s.replace(x, "••••••")
        return s

    def check(self) -> None:
        if self.cancel.is_set() and not self.shielded:
            raise Cancelled("opération annulée")

    @contextmanager
    def shield(self):
        """Une remise en état ne doit pas être interrompue par la demande d'annulation qui l'a provoquée."""
        old, self.shielded = self.shielded, True
        try:
            yield
        finally:
            self.shielded = old

    def log(self, text: str, level: str = "info") -> None:
        self.e.db.run("INSERT INTO task_logs(task_id,at,level,text) VALUES(?,?,?,?)", (self.id, time.time(), level, self.mask(str(text))[:4000]))
        self.e.bump()

    def step(self, n: int, total: int, message: str) -> None:
        self.e.db.run("UPDATE tasks SET step=?,steps=?,progress=?,message=? WHERE id=?", (n, total, (n - 1) / total, message, self.id))
        self.log(f"[{n}/{total}] {message}", "step")

    def progress(self, frac: float, message: str = "") -> None:
        now = time.monotonic()
        if now - self._last < 0.3 and frac < 1:
            return
        self._last = now
        self.e.db.run("UPDATE tasks SET progress=min(1,(step-1.0+?)/max(steps,1)),message=CASE WHEN ?<>'' THEN ? ELSE message END WHERE id=?", (min(1, max(0, frac)), message, message, self.id))
        self.e.bump()


class Tasks:
    def __init__(self, db: DB):
        self.db, self.cond, self.version = db, threading.Condition(), 0
        self.live: dict[str, Task] = {}
        self.lanes = {"docker": queue.Queue(), "background": queue.Queue()}
        self.interrupted = [r["id"] for r in db.all("SELECT id FROM tasks WHERE status IN('queued','running')")]
        db.run("UPDATE tasks SET status='interrupted',finished=?,error='NEXUS a redémarré pendant cette opération' WHERE status IN('queued','running')", (time.time(),))
        db.run("DELETE FROM tasks WHERE finished < ?", (time.time() - 90 * 86400,))
        for q in self.lanes.values():
            threading.Thread(target=self._worker, args=(q,), daemon=True).start()

    def bump(self) -> None:
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    def submit(self, kind: str, title: str, fn: Callable[[Task], dict | None], *, user: str | None = None, target: str = "", lane: str = "docker") -> str:
        tid = uuid.uuid4().hex[:16]
        self.db.run("INSERT INTO tasks(id,kind,title,target,user,status,created) VALUES(?,?,?,?,?,'queued',?)", (tid, kind, title, target, user, time.time()))
        t = self.live[tid] = Task(self, tid)
        self.lanes[lane].put((t, fn, kind, user, target))
        self.bump()
        return tid

    def _worker(self, q: queue.Queue) -> None:
        while True:
            t, fn, kind, user, target = q.get()
            status, error, result = "done", "", {}
            self.db.run("UPDATE tasks SET status='running',started=? WHERE id=?", (time.time(), t.id))
            self.bump()
            try:
                t.check()
                result = fn(t) or {}
            except Cancelled as e:
                status, error = "cancelled", str(e)
            except Exception as e:  # noqa: BLE001 - une tâche ne doit jamais tuer la file
                status, error = "failed", t.mask(str(e) or type(e).__name__)[:2000]
                if type(e).__module__ == "builtins" and not isinstance(e, (RuntimeError, ValueError, KeyError)):
                    print(t.mask(traceback.format_exc()), flush=True)
            if error:
                t.log(error, "error")
            self.db.run("UPDATE tasks SET status=?,error=?,result=?,finished=?,progress=CASE WHEN ?='done' THEN 1 ELSE progress END WHERE id=?", (status, error, t.mask(json.dumps(result, ensure_ascii=False)), time.time(), status, t.id))
            self.db.audit(user, kind, target, "ok" if status == "done" else status, error)
            self.live.pop(t.id, None)
            self.bump()

    def cancel(self, tid: str) -> bool:
        t = self.live.get(tid)
        if t:
            t.cancel.set()
        return bool(t)

    def get(self, tid: str) -> dict | None:
        if not re.fullmatch(r"[0-9a-f]{16}", tid):
            return None
        t = self.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
        if t:
            t["result"] = json.loads(t["result"])
        return t

    def logs(self, tid: str, after: int = 0) -> list[dict]:
        return self.db.all("SELECT id,at,level,text FROM task_logs WHERE task_id=? AND id>? ORDER BY id LIMIT 1000", (tid, after))
