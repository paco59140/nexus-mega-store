"""Travaux lourds du catalogue dans un processus séparé : la mémoire est rendue au système dès la fin."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path


def main() -> None:
    from ..db import DB
    from .service import Catalog
    if hasattr(os, "nice"):
        os.nice(10)
    job = json.loads(sys.stdin.readline())

    def out(**k) -> None:
        print(json.dumps(k, ensure_ascii=False), flush=True)
    cat = Catalog(DB(Path(job["db"]), Path(job["key"])), Path(job["cache"]), Path(job["sources"]), lambda: job["server"])
    try:
        res = getattr(cat, job["op"])(*job["args"], log=lambda text, level="info": out(log=str(text), level=level), step=lambda n, t, m: out(step=[n, t, m]))
        out(result=res)
    except Exception as e:  # noqa: BLE001 - renvoyée au processus principal
        out(error=str(e.args[0] if e.args else e)[:1000] or type(e).__name__)


def run(job: dict, t=None) -> dict:
    """Lance le travail, relaie son journal, et l'arrête si la tâche est annulée."""
    p = subprocess.Popen([sys.executable, "-m", "nexus.catalog.worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", cwd=Path(__file__).parents[2],
                         env={**os.environ, "PYTHONIOENCODING": "utf-8", "MALLOC_ARENA_MAX": "2"})
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            if t and t.cancel.is_set():
                p.terminate()
                return
    threading.Thread(target=watch, daemon=True).start()
    res, err = None, ""
    try:
        p.stdin.write(json.dumps(job) + "\n")
        p.stdin.close()
        for line in p.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if "log" in d and t:
                t.log(d["log"], d["level"])
            elif "step" in d and t:
                t.step(*d["step"])
            elif "result" in d:
                res = d["result"] or {}
            elif "error" in d:
                err = d["error"]
        p.wait()
    finally:
        done.set()
        if p.poll() is None:
            p.kill()
    if t:
        t.check()
    if err or res is None:
        raise RuntimeError(err or f"le travail du catalogue s'est arrêté (code {p.returncode}), souvent faute de mémoire")
    return res


if __name__ == "__main__":
    main()
