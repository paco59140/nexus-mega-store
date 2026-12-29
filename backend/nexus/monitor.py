"""NEXUS MONITORING : relevés légers et planificateur."""
import json
import threading
import time

from .agent import Agent, AgentError
from .db import DB
from .installer import Installer


class Monitor:
    def __init__(self, db: DB, agent: Agent, inst: Installer, on_tick=lambda now: None, every: float = 30):
        self.db, self.agent, self.inst, self.on_tick, self.every = db, agent, inst, on_tick, every
        self.prev: dict[str, tuple[float, int, int, int, int]] = {}
        self.latest: list[dict] = []
        self.host: dict = {}
        self.error = ""
        self.inside: dict[str, float] = {}  # applications joignables seulement de l'intérieur : test espacé
        self._stop = threading.Event()

    def sample(self) -> None:
        now, rows, latest = time.time(), [], []
        for s in self.agent.get("/v1/stats"):
            p = self.prev.get(s["name"])
            cpu = rx = tx = None
            if p and s["system"] > p[2] and s["cpu_total"] >= p[1]:
                cpu = round((s["cpu_total"] - p[1]) / (s["system"] - p[2]) * 100, 2)
                dt = max(now - p[0], 0.1)
                rx, tx = max(0, s["rx"] - p[3]) / dt, max(0, s["tx"] - p[4]) / dt
            self.prev[s["name"]] = (now, s["cpu_total"], s["system"], s["rx"], s["tx"])
            latest.append({"name": s["name"], "kind": s["kind"], "instance": s["instance"], "cpu": cpu, "memory": s["memory"], "memory_limit": s["memory_limit"], "rx": rx, "tx": tx})
            rows.append((now, s["name"], cpu, s["memory"], rx, tx))
        host, p = self.agent.get("/v1/host")["resources"], self.prev.get("@host")
        rx = tx = None
        if host.get("net_rx") is not None:
            if p and host["net_rx"] >= p[3] and host["net_tx"] >= p[4]:
                dt = max(now - p[0], 0.1)
                rx, tx = (host["net_rx"] - p[3]) / dt, (host["net_tx"] - p[4]) / dt
            self.prev["@host"] = (now, 0, 0, host["net_rx"], host["net_tx"])
        self.host = {**host, "net_rx_rate": rx, "net_tx_rate": tx, "at": now}
        rows.append((now, "@host", host["cpu_percent"], host["memory_used"], rx, tx))
        self.latest = latest
        with self.db.tx() as c:
            c.executemany("INSERT INTO metrics VALUES(?,?,?,?,?,?)", rows)
            c.execute("DELETE FROM metrics WHERE at<?", (now - 86400,))

    def http_checks(self) -> None:
        now = time.time()
        for r in self.db.all("SELECT id,plan FROM installs WHERE status='running'"):
            web = json.loads(r["plan"])["web"]
            if web and now >= self.inside.get(r["id"], 0):
                p = self.inst.probe(web, inst=r["id"])
                self.inside[r["id"]] = now + 590 if p.get("inside") else 0
                self.db.run("INSERT INTO checks VALUES(?,?,?,?,?,?)", (now, r["id"], int(bool(p["ok"])), p["status"], p["ms"], p["error"]))
        self.db.run("DELETE FROM checks WHERE at<?", (now - 7 * 86400,))

    def _loop(self) -> None:
        n = 0
        while not self._stop.is_set():
            try:
                self.sample()
                if n % 4 == 0:
                    self.http_checks()
                self.error = ""
            except AgentError as e:
                self.error = str(e)
            except Exception as e:  # noqa: BLE001 - la surveillance ne doit pas s'arrêter
                self.error = f"{type(e).__name__} : {e}"
            try:
                self.on_tick(time.time())
            except Exception as e:  # noqa: BLE001
                print(f"planificateur : {type(e).__name__} : {e}", flush=True)
            n += 1
            self._stop.wait(self.every)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def overview(self) -> dict:
        checks = self.db.all("""SELECT c.install_id,i.name,COUNT(*) total,SUM(c.ok) up,AVG(CASE WHEN c.ok THEN c.ms END) ms,MAX(c.at) last,
            (SELECT ok FROM checks x WHERE x.install_id=c.install_id ORDER BY at DESC LIMIT 1) ok,(SELECT error FROM checks x WHERE x.install_id=c.install_id ORDER BY at DESC LIMIT 1) error
            FROM checks c JOIN installs i ON i.id=c.install_id WHERE c.at>? GROUP BY c.install_id""", (time.time() - 86400,))
        return {"host": self.host, "containers": self.latest, "checks": checks, "error": self.error, "interval": self.every}

    def history(self, name: str, hours: float) -> list[dict]:
        since = time.time() - min(max(hours, 0.1), 24) * 3600
        step = max(30, (time.time() - since) / 240)
        return self.db.all("SELECT CAST(at/? AS INT)*? at,AVG(cpu) cpu,AVG(memory) memory,AVG(rx) rx,AVG(tx) tx FROM metrics WHERE name=? AND at>? GROUP BY CAST(at/? AS INT) ORDER BY at", (step, step, name, since, step))
