"""Plan de pare-feu : ce que le gardien (service séparé du serveur) doit ouvrir. L'agent écrit une demande, il ne touche à aucune règle."""
import json
import time
from pathlib import Path

from .models import FlowPlan
from .policy import PolicyError
from .registry import Registry, write_json

FRESH = 200  # le gardien se manifeste toutes les minutes


class FirewallPlan:
    def __init__(self, reg: Registry, state_dir: str, guard_dir: str):
        self.reg, self.file, self.status_file = reg, Path(state_dir) / "pare-feu" / "plan.json", Path(guard_dir) / "etat.json"

    def set(self, instance: str, plan: FlowPlan) -> dict:
        mine = {c["service"] for c in self.reg.data["containers"].values() if c["instance"] == instance}
        for f in plan.flows:
            if f.source not in mine or f.target not in mine or f.source == f.target:
                raise PolicyError(f"flux refusé : {f.source} vers {f.target} ne relie pas deux services de « {instance} »")
        for e in plan.egress:
            if e.service not in mine:
                raise PolicyError(f"sortie refusée : {e.service} n'est pas un service de « {instance} »")
        with self.reg.edit() as d:
            d["flows"][instance] = plan.model_dump()
        return self.write()

    def forget(self, instance: str) -> None:
        if instance in self.reg.data["flows"] and not any(c["instance"] == instance for c in self.reg.data["containers"].values()):
            with self.reg.edit() as d:
                d["flows"].pop(instance, None)

    def write(self) -> dict:
        """Les conteneurs sont désignés par leur identifiant Docker : le gardien relit lui-même leur adresse."""
        with self.reg.edit() as d:
            d["seq"] += 1
            apps = []
            for inst, p in sorted(d["flows"].items()):
                ids: dict[str, list[str]] = {}
                for cid, c in d["containers"].items():
                    if c["instance"] == inst:
                        ids.setdefault(c["service"], []).append(cid)
                apps.append({"instance": inst,
                             "flows": [{"from": a, "to": b, "from_service": f["source"], "to_service": f["target"], "protocol": f["protocol"], "port": f["port"]} for f in p["flows"] for a in ids.get(f["source"], []) for b in ids.get(f["target"], [])],
                             "egress": [{"from": a, "service": e["service"], "protocol": e["protocol"], "port": e["port"]} for e in p["egress"] for a in ids.get(e["service"], [])]})
            write_json(self.file, {"format": "nexus-firewall-plan-1", "seq": d["seq"], "written": time.time(), "apps": apps})
        return {"seq": d["seq"]}

    def status(self) -> dict:
        out = {"installed": False, "active": False, "seq": self.reg.data["seq"], "applied": 0, "ok": None, "status": None,
               "apps": [{"instance": k, "flows": len(v["flows"]), "egress": len(v["egress"])} for k, v in sorted(self.reg.data["flows"].items())]}
        try:
            s = json.loads(self.status_file.read_text(encoding="utf-8"))
            out |= {"installed": True, "active": time.time() - float(s.get("checked", 0)) < FRESH, "applied": int(s.get("seq", 0)), "ok": bool(s.get("ok")), "status": s}
        except (OSError, ValueError, TypeError):
            pass
        return out
