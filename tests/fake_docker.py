"""Moteur Docker simulé, au niveau de l'API HTTP. Sert aux tests automatisés sans Docker.
Il ne remplace pas les essais réels : ceux-ci sont dans tests/integration."""
import base64
import io
import json
import re
import tarfile
import threading
from urllib.parse import unquote

import httpx


def _json(data, status=200):
    return httpx.Response(status, json=data)


class FakeDocker:
    def __init__(self):
        self.lock = threading.RLock()
        self.containers, self.networks, self.volumes, self.images = {}, {}, {}, {}
        self.removed: list = []
        self.n = 0
        self.tool_exit = 0
        self.dossier: dict[str, dict] = {}  # réponses de l'outil des dossiers, simulé : le vrai est essayé dans tests/reel
        self.dossiers: list[tuple[str, ...]] = []
        self.fail_pull: set[str] = set()
        self.listen: dict[str, list] = {}  # image -> ports écoutés, réponse de l'outil de détection
        self.written: dict[str, list[str]] = {}  # image -> fichiers écrits hors volume
        self.present: set[str] = set()     # chemins présents dans toutes les images
        self.fail_start: set[str] = set()  # noms dont le démarrage échoue une fois
        self.crash: set[str] = set()       # images dont le conteneur s'arrête aussitôt
        self.unhealthy: set[str] = set()   # images dont le test de santé échoue
        self.sick = "starting"             # état annoncé pour elles
        self.files: dict[str, bytes] = {}  # source de montage -> contenu
        self.calls: list[tuple[str, str]] = []
        self.networks["bridge"] = {"Id": "b" * 64, "Name": "bridge", "Driver": "bridge", "Scope": "local", "Internal": False, "Labels": {}, "IPAM": {"Config": [{"Subnet": "172.17.0.0/16"}]}}

    def id(self) -> str:
        self.n += 1
        return f"{self.n:064x}"

    def add_external(self, name, image="ext:1", ports=None, labels=None, state="running", mounts=None):
        cid = self.id()
        self.images.setdefault(image, {"Id": "sha256:" + self.id(), "User": ""})
        self.containers[cid] = {"Id": cid, "Name": "/" + name, "Config": {"Image": image, "Labels": labels or {}, "Env": ["DB_PASSWORD=ultra-secret-externe", "MODE=prod"], "Cmd": None},
                                "HostConfig": {"PortBindings": {f"{c}/tcp": [{"HostIp": "", "HostPort": str(h)}] for h, c in (ports or {}).items()}, "NetworkMode": "bridge"}, "State": {"Status": state, "Running": state == "running", "ExitCode": 0},
                                "Mounts": mounts or [], "Networks": {"bridge": {}}, "RestartCount": 0, "Image": self.images[image]["Id"], "NetworkSettings": {"Networks": {"bridge": {}}}}
        return cid

    def find(self, key):
        key = unquote(key)
        for c in self.containers.values():
            if key in (c["Id"], c["Name"][1:]) or c["Id"].startswith(key) and len(key) >= 12:
                return c
        return None

    def transport(self) -> httpx.MockTransport:
        def h(req: httpx.Request) -> httpx.Response:
            with self.lock:
                return self.handle(req)
        return httpx.MockTransport(h)

    def tool(self, c: dict, note: bool = True) -> dict | None:
        cmd = c["Config"].get("Cmd") or []
        if cmd and str(cmd[-1]).endswith("scan.py"):
            who = self.find(str(c["HostConfig"].get("NetworkMode", "")).removeprefix("container:"))
            return {"scan": self.listen.get(who["Config"]["Image"], [])}
        if len(cmd) < 5 or not str(cmd[2]).endswith("dossier.py"):
            return None
        if note:
            self.dossiers.append((cmd[3], *cmd[4:]))
        base = {"look": {"exists": False, "empty": True, "entries": 0, "free": 100 << 30, "files": 2, "bytes": 2048, "uid": 1000, "gid": 1000}, "prepare": {"files": 2, "bytes": 2048, "uid": 1000, "gid": 1000, "made": ["x"]}, "attempt": {"writable": True, "open": True},
                "copy": {"files": 2, "bytes": 2048, "skipped": 0}, "aside": {"aside": "x.ancien"}, "ensure": {"made": [], "empty": True}, "folders": {"folders": []}, "finish": {"aside": ""}}
        return self.dossier.get(cmd[3], base.get(cmd[3], {"ok": True}))

    def handle(self, r: httpx.Request) -> httpx.Response:
        path, m, q = r.url.path, r.method, dict(r.url.params)
        self.calls.append((m, path))
        body = json.loads(r.content) if r.content and r.headers.get("content-type", "").startswith("application/json") else {}
        if path == "/version":
            return _json({"Version": "29.6.2", "ApiVersion": "1.52"})
        if path == "/info":
            run = sum(c["State"]["Running"] for c in self.containers.values())
            return _json({"OperatingSystem": "Debian (simulé)", "KernelVersion": "6", "Architecture": "x86_64", "NCPU": 8, "MemTotal": 40 << 30, "Containers": len(self.containers), "ContainersRunning": run, "ContainersStopped": len(self.containers) - run, "Images": len(self.images), "Driver": "overlay2", "Runtimes": {"runc": {}}})
        if path == "/images/create":
            img = f"{q['fromImage']}{'@' if q['tag'].startswith('sha256') else ':'}{q['tag']}"
            if img in self.fail_pull:
                return httpx.Response(200, text=json.dumps({"error": f"manifest for {img} not found"}) + "\n")
            self.images.setdefault(img, {"Id": "sha256:" + self.id(), "User": ""})
            return httpx.Response(200, text='{"status":"Downloading","id":"a","progressDetail":{"current":5,"total":10}}\n{"status":"Status: Downloaded"}\n')
        if path == "/images/json":
            return _json([{"Id": i["Id"], "RepoTags": [n], "RepoDigests": [f"{n.split(':')[0]}@sha256:{i['Id'][-8:]}"], "Size": 1000, "Created": 1} for n, i in self.images.items()])
        if (x := re.fullmatch(r"/images/(.+)/json", path)):
            i = self.images.get(unquote(x[1]))
            return _json({"Id": i["Id"], "Architecture": "amd64", "Size": 1, "Config": {"User": i["User"], "Volumes": i.get("Volumes"), **i.get("Config", {})}, "RepoDigests": [f"x@sha256:{i['Id'][-8:]}"]}) if i else _json({"message": "No such image"}, 404)
        if (x := re.fullmatch(r"/images/(.+)", path)) and m == "DELETE":
            return _json([{}]) if self.images.pop(unquote(x[1]), None) else _json({"message": "No such image"}, 404)
        if path == "/networks" and m == "GET":
            return _json(list(self.networks.values()))
        if path == "/networks/create":
            self.networks[body["Name"]] = {"Id": self.id(), "Scope": "local", **body}
            return _json({"Id": self.networks[body["Name"]]["Id"]}, 201)
        if (x := re.fullmatch(r"/networks/([^/]+)/(connect|disconnect)", path)):
            n = next((n for n in self.networks.values() if x[1] in (n["Id"], n["Name"])), None)
            c = self.find(body["Container"])
            if not n or not c:
                return _json({"message": "not found"}, 404)
            for d in (c["Networks"], c["NetworkSettings"]["Networks"]):
                if x[2] == "connect":
                    d[n["Name"]] = body.get("EndpointConfig") or {}
                else:
                    d.pop(n["Name"], None)
            return httpx.Response(200)
        if (x := re.fullmatch(r"/networks/(.+)", path)):
            n = next((n for n in self.networks.values() if x[1] in (n["Id"], n["Name"])), None)
            if not n:
                return _json({"message": "network not found"}, 404)
            if m == "DELETE":
                if any(n["Name"] in c["Networks"] for c in self.containers.values()):
                    return _json({"message": "network has active endpoints"}, 403)
                del self.networks[n["Name"]]
                return httpx.Response(204)
            return _json(n)
        if path == "/volumes" and m == "GET":
            return _json({"Volumes": list(self.volumes.values())})
        if path == "/volumes/create":
            self.volumes.setdefault(body["Name"], {"Name": body["Name"], "Driver": "local", "Labels": body.get("Labels"), "CreatedAt": ""})
            return _json(self.volumes[body["Name"]], 201)
        if (x := re.fullmatch(r"/volumes/(.+)", path)):
            v = self.volumes.get(x[1])
            if not v:
                return _json({"message": "no such volume"}, 404)
            if m == "DELETE":
                if any(mm.get("Name") == x[1] for c in self.containers.values() for mm in c["Mounts"]):
                    return _json({"message": "volume is in use"}, 409)
                del self.volumes[x[1]]
                self.files.pop(x[1], None)
                return httpx.Response(204)
            return _json(v)
        if path == "/containers/json":
            return _json([{"Id": c["Id"], "Names": [c["Name"]], "Image": c["Config"]["Image"], "ImageID": self.images.get(c["Config"]["Image"], {}).get("Id"), "State": c["State"]["Status"], "Status": c["State"]["Status"], "Created": 1, "Labels": c["Config"]["Labels"],
                           "Ports": [{"IP": ip, "PrivatePort": int(k.split("/")[0]), "PublicPort": int(b["HostPort"]), "Type": k.split("/")[1]} for k, bs in c["HostConfig"].get("PortBindings", {}).items() for b in bs for ip in ("0.0.0.0", "::")] if c["State"]["Running"] else [],
                           "NetworkSettings": {"Networks": c["Networks"]}, "Mounts": c["Mounts"]} for c in self.containers.values()])
        if path == "/containers/create":
            if body["Image"] not in self.images and body["Image"] != "sha256:agent":
                return _json({"message": "No such image"}, 404)
            name = q.get("name") or "auto" + str(self.n)
            if self.find(name):
                return _json({"message": "Conflict. The container name is already in use"}, 409)
            cid, hc = self.id(), body.get("HostConfig", {})
            net = hc.get("NetworkMode", "bridge")
            self.containers[cid] = {"Id": cid, "Name": "/" + name, "Image": body.get("Image", ""), "Config": body, "HostConfig": hc, "State": {"Status": "created", "Running": False, "ExitCode": 0}, "RestartCount": 0, "NetworkSettings": {"Networks": {net: (body.get("NetworkingConfig") or {}).get("EndpointsConfig", {}).get(net, {})}}, "Networks": {net: {}} if net not in ("host", "none") else {},
                                    "Mounts": [{"Type": x["Type"], "Source": x.get("Source", ""), "Name": x.get("Source", "") if x["Type"] == "volume" else "", "Destination": x["Target"], "RW": not x.get("ReadOnly")} for x in hc.get("Mounts", [])]}
            return _json({"Id": cid, "Warnings": []}, 201)
        if (x := re.fullmatch(r"/containers/([^/]+)(?:/(\w+))?", path)):
            c = self.find(x[1])
            if not c and x[1] == "nexus-docker-agent" and x[2] == "json":
                return _json({"Id": "agent", "Image": "sha256:agent"})
            if not c:
                return _json({"message": "No such container"}, 404)
            act = x[2]
            if m == "DELETE":
                self.removed.append((c["Name"], q.get("v")))
                del self.containers[c["Id"]]
                return httpx.Response(204)
            if act == "json":
                return _json(c)
            if act == "changes":
                return _json([{"Path": p, "Kind": 1} for p in self.written.get(c["Config"]["Image"], [])])
            if act == "archive" and m == "HEAD":
                if q["path"] not in self.present:
                    return httpx.Response(404)
                return httpx.Response(200, headers={"X-Docker-Container-Path-Stat": base64.b64encode(json.dumps({"name": "x", "mode": 1 << 31}).encode()).decode()})
            if act == "update":
                c["HostConfig"] |= {k: v for k, v in body.items() if v}
                return _json({"Warnings": []})
            if act == "start" and c["Name"][1:] in self.fail_start:
                self.fail_start.discard(c["Name"][1:])
                return _json({"message": "panne simulée au démarrage"}, 500)
            if act == "start":
                for k, bs in c["HostConfig"].get("PortBindings", {}).items():
                    for b in bs:
                        for o in self.containers.values():
                            if o is not c and o["State"]["Running"] and any(b2["HostPort"] == b["HostPort"] for b2 in o["HostConfig"].get("PortBindings", {}).get(k, [])):
                                return _json({"message": f"Bind for 0.0.0.0:{b['HostPort']} failed: port is already allocated"}, 500)
                if "nexus-tool-" in c["Name"] and not c["HostConfig"].get("PortBindings"):  # outil à commande fixe : il se termine aussitôt
                    r = self.tool(c)
                    c["State"] = {"Status": "exited", "Running": False, "ExitCode": 1 if r and "error" in r else self.tool_exit}
                    return httpx.Response(204)
                img = c["Config"]["Image"]
                bad = img in self.crash
                c["State"] = {"Status": "exited" if bad else "running", "Running": not bad, "ExitCode": 1 if bad else 0}
                if c["Config"].get("Healthcheck"):
                    c["State"]["Health"] = {"Status": self.sick if img in self.unhealthy else "healthy", "Log": [{"Output": "connexion refusée"}]}
                return httpx.Response(204)
            if act in ("stop", "restart"):
                c["State"] = {"Status": "exited" if act == "stop" else "running", "Running": act != "stop", "ExitCode": 0}
                return httpx.Response(204)
            if act == "rename":
                c["Name"] = "/" + q["name"]
                return httpx.Response(204)
            if act == "logs" and (r := self.tool(c, False)) is not None:
                line = ("2026-01-01T00:00:00Z " + ("NEXUS-SCAN " + json.dumps({"ports": r["scan"]}) if "scan" in r else "NEXUS-DOSSIER " + json.dumps(r)) + "\n").encode()
                return httpx.Response(200, content=b"\x01\0\0\0" + len(line).to_bytes(4, "big") + line, headers={"content-type": "application/vnd.docker.multiplexed-stream"})
            if act == "logs":
                line = b"2026-01-01T00:00:00Z demarrage password=" + next((e.split("=", 1)[1] for e in c["Config"].get("Env") or [] if "PASSWORD" in e), "").encode() + b"\n"
                return httpx.Response(200, content=b"\x01\0\0\0" + len(line).to_bytes(4, "big") + line, headers={"content-type": "application/vnd.docker.multiplexed-stream"})
            if act == "stats":
                return _json({"memory_stats": {"usage": 1000, "limit": 2000, "stats": {}}, "cpu_stats": {"cpu_usage": {"total_usage": 5}, "system_cpu_usage": 100, "online_cpus": 8}, "networks": {}})
            if act == "archive":
                mt = next((mm for mm in c["Mounts"] if (mm["Destination"] == q["path"] if m == "GET" else mm["Destination"].rsplit("/", 1)[0] in (q["path"], "") and q["path"] in (mm["Destination"].rsplit("/", 1)[0] or "/",))), None)
                if q["path"] == "/etc/passwd" or not mt:
                    return _json({"message": "not found"}, 404)
                key = mt["Name"] or mt["Source"]
                if m == "PUT" and not mt["RW"]:
                    return _json({"message": f"failed to Lchown \"{mt['Destination']}\": read-only file system"}, 500)
                if m == "PUT":
                    with tarfile.open(fileobj=io.BytesIO(r.read()), mode="r|") as t:
                        for i in t:
                            if i.isfile():
                                top = (q["path"].rstrip("/") + "/" + i.name.split("/")[0])
                                at = next((mm for mm in c["Mounts"] if mm["Destination"] == top), mt)  # plusieurs montages dans le même dossier
                                self.files[at["Name"] or at["Source"]] = t.extractfile(i).read()
                    return httpx.Response(200)
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as t:
                    i = tarfile.TarInfo(q["path"].rsplit("/", 1)[1] + "/donnees")
                    d = self.files.get(key, b"")
                    i.size = len(d)
                    t.addfile(i, io.BytesIO(d))
                return httpx.Response(200, content=buf.getvalue(), headers={"content-type": "application/x-tar"})
        return _json({"message": f"non simulé : {m} {path}"}, 501)
