"""NEXUS NETWORK GUARD : ports, sous-réseaux, diagnostic UGREEN SAFE MODE."""
import ipaddress
import json
import time

from .agent import Agent
from .config import Config
from .db import DB


class Guard:
    def __init__(self, cfg: Config, db: DB, agent: Agent):
        self.cfg, self.db, self.agent = cfg, db, agent

    # --- ports -------------------------------------------------------------
    def used_ports(self, ignore_instance: str = "") -> tuple[dict[tuple[int, str], list[dict]], bool]:
        """(port, protocole) -> occupants ; second élément : lecture des ports système disponible."""
        out: dict[tuple[int, str], list[dict]] = {}

        def add(port, proto, who, ip, origin):
            out.setdefault((port, proto), []).append({"who": who, "ip": ip, "family": "IPv6" if ":" in (ip or "") else "IPv4", "origin": origin})
        mine: set[tuple[int, str]] = set()
        for c in self.agent.get("/v1/containers"):
            for p in c["ports"]:
                if p["host"]:
                    if ignore_instance and c["instance"] == ignore_instance:
                        mine.add((p["host"], p["protocol"]))
                    else:
                        add(p["host"], p["protocol"], f"conteneur {c['name']}", p["ip"], "docker")
        host = self.agent.get("/v1/host")
        for r in host["reserved"]:
            if not (ignore_instance and r["instance"] == ignore_instance):
                add(r["port"], r["protocol"], f"conteneur arrêté {r['name']}", r["ip"], "docker")
        for s in host["listening"]["ports"]:
            k = (s["port"], s["protocol"])
            if k not in mine and not any(x["origin"] == "docker" for x in out.get(k, [])):
                add(*k, "service du système", s["ip"], "system")
        now = time.time()
        for r in self.db.all("SELECT * FROM port_reservations WHERE until>?", (now,)):
            if r["owner"] != ignore_instance:
                add(r["port"], r["protocol"], f"installation en cours ({r['owner']})", "", "reservation")
        for p in self.cfg.reserved_ports:
            add(p, "tcp", "port réservé dans la configuration", "", "config")
        return out, host["listening"]["available"]

    def free_port(self, wanted: int | None, proto: str, used: dict, taken: set) -> int | None:
        def ok(p):
            return (p, proto) not in used and (p, proto) not in taken
        # Les ports inférieurs à 1024 restent au système : on propose l'équivalent haut.
        if wanted and wanted < 1024:
            wanted += 8000
        if wanted and ok(wanted):
            return wanted
        for p in range(wanted + 1, min(wanted + 40, 65535)) if wanted else ():
            if ok(p):
                return p
        return next((p for p in range(self.cfg.port_range[0], self.cfg.port_range[1] + 1) if ok(p)), None)

    def reserve(self, owner: str, ports: list[tuple[int, str]], ttl: int = 3600) -> None:
        with self.db.tx() as c:
            now = time.time()
            c.execute("DELETE FROM port_reservations WHERE until<=? OR owner=?", (now, owner))
            for p, proto in ports:
                c.execute("INSERT INTO port_reservations VALUES(?,?,?,?)", (p, proto, owner, now + ttl))

    def release(self, owner: str) -> None:
        self.db.run("DELETE FROM port_reservations WHERE owner=?", (owner,))

    # --- pare-feu ------------------------------------------------------------
    def firewall(self) -> dict:
        return self.agent.get("/v1/firewall")

    def filtered(self) -> bool:
        """Vrai si l'on sait que ce serveur filtre le trafic entre conteneurs : relevé importé ou diagnostic réel."""
        rep, diag = self.db.setting("firewall_report") or {}, (self.db.setting("network_diagnostic") or {}).get("results") or {}
        return bool(rep.get("chain_present")) or diag.get("interconteneurs", {}).get("ok") is False

    # --- sous-réseaux ------------------------------------------------------
    def used_subnets(self) -> list[dict]:
        out = [{"subnet": s, "who": f"réseau Docker {n['name']}"} for n in self.agent.get("/v1/networks") for s in n["subnets"]]
        docker = {x["subnet"] for x in out}
        for r in self.agent.get("/v1/host")["routes"]:
            if r["network"] not in ("0.0.0.0/0", *docker):
                out.append({"subnet": r["network"], "who": f"interface {r['interface']}"})
        return out

    def free_subnet(self) -> str:
        used = [ipaddress.ip_network(u["subnet"], strict=False) for u in self.used_subnets()]
        for n in ipaddress.ip_network(self.cfg.subnet_pool).subnets(new_prefix=24):
            if not any(u.version == 4 and u.overlaps(n) for u in used):
                return str(n)
        raise RuntimeError("plus aucun sous-réseau libre dans NEXUS_SUBNET_POOL")

    def usable(self, subnet: str) -> bool:
        """Faux si l'agent refuserait ce sous-réseau : hors de la plage de NEXUS, ou déjà pris."""
        n = ipaddress.ip_network(subnet, strict=False)
        return n.subnet_of(ipaddress.ip_network(self.cfg.subnet_pool)) and not any(u.version == 4 and u.overlaps(n) for u in (ipaddress.ip_network(x["subnet"], strict=False) for x in self.used_subnets()))

    def suggestions(self, n: int = 12) -> list[int]:
        """Premiers ports TCP libres dans la plage réservée aux applications."""
        used, _ = self.used_ports()
        out = []
        for p in range(self.cfg.port_range[0], self.cfg.port_range[1] + 1):
            if (p, "tcp") not in used:
                out.append(p)
                if len(out) == n:
                    break
        return out

    def overview(self) -> dict:
        nets, host = self.agent.get("/v1/networks"), self.agent.get("/v1/host")
        used = [(u, ipaddress.ip_network(u["subnet"], strict=False)) for u in self.used_subnets()]
        overlaps = [{"a": a["who"], "a_subnet": a["subnet"], "b": b["who"], "b_subnet": b["subnet"]} for i, (a, na) in enumerate(used) for b, nb in used[i + 1:] if na.version == nb.version and na.overlaps(nb)]
        ports, available = self.used_ports()
        return {"networks": nets, "overlaps": overlaps, "interfaces": host["interfaces"], "routes": host["routes"], "system_ports_visible": available,
                "ports": [{"port": p, "protocol": pr, "used_by": who} for (p, pr), who in sorted(ports.items())], "firewall": self.db.setting("firewall_report"), "last_diagnostic": self.db.setting("network_diagnostic")}

    def diagnose(self) -> dict:
        r = {"at": time.time(), "subnet": self.free_subnet()}
        r["results"] = self.agent.call("POST", "/v1/diagnostics/network", {"subnet": r["subnet"]}, timeout=240)
        self.db.set_setting("network_diagnostic", r)
        return r

    # --- pare-feu : lecture d'un rapport produit par l'administrateur -------
    def import_firewall(self, raw: str) -> dict:
        """Rapport JSON de scripts/ugreen-diagnostic.sh. Aucune règle n'est appliquée par NEXUS."""
        d = json.loads(raw)
        if d.get("format") != "nexus-ugreen-diagnostic-1":
            raise ValueError("ce fichier n'est pas un rapport de diagnostic NEXUS")
        rules = [str(x)[:500] for x in d.get("ug_forward") or []][:500]
        fwd = [str(x)[:500] for x in d.get("forward") or []][:500]
        policy = str(d.get("forward_policy", ""))[:20]
        plan = []
        nets = {n["instance"]: n for n in self.agent.get("/v1/networks") if n["managed"] and n["subnets"]}
        for r in self.db.all("SELECT id,plan FROM installs WHERE status IN('running','stopped')"):
            # Une règle par port réellement utilisé, jamais une ouverture de tout le réseau.
            ports = sorted({f["port"] for f in (json.loads(r["plan"]).get("net") or {}).get("flows", []) if f["protocol"] == "tcp"})
            if r["id"] not in nets or self.firewall()["active"]:
                continue
            s = nets[r["id"]]["subnets"][0]
            todo = [p for p in ports if not any(f"-s {s} " in x and f"--dport {p} " in x for x in rules)]
            if rules and todo:
                plan.append({"network": nets[r["id"]]["name"], "subnet": s, "apply": [f"sudo sh scripts/ugreen-regles.sh --app={s}:{p}" for p in todo], "rollback": [f"sudo sh scripts/ugreen-regles.sh --retirer={s}"]})
        rep = {"at": time.time(), "chain_present": bool(d.get("ug_forward_present")), "forward_policy": policy, "ug_forward": rules, "forward": fwd, "plan": plan}
        for k in ("services", "timers"):
            if isinstance(d.get(k), list):
                rep[k] = [str(x)[:120] for x in d[k]][:500]
        self.db.set_setting("firewall_report", rep)
        return rep
