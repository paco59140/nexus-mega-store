import json
import re

from ...compose import Context, build
from ...models import Manifest, Variable
from .base import Adapter, adapter, clean, https


@adapter
class LinuxServer(Adapter):
    """API publique https://api.linuxserver.io/api/v1/images?include_config=true"""
    format, label = "linuxserver", "LinuxServer.io"

    def entries(self, tree):
        self._d = {x["name"]: x for x in json.loads(tree.read("images.json") or "{}")["data"]["repositories"]["linuxserver"]}
        return iter(self._d)

    def parse(self, tree, entry):
        x = self._d[entry]
        c = x.get("config") or {}
        name = re.sub(r"[-_]+", " ", entry).title()
        meta = dict(key=entry, name=name, description=clean(x.get("description")), categories=[s.strip() for s in str(x.get("category") or "").split(",") if s.strip()], version=str(x.get("version") or ""), publisher="LinuxServer.io", website=https(x.get("project_url")),
                    repository=https(x.get("project_url")) if "github.com" in str(x.get("project_url")) else "", logo=https(x.get("project_logo")), architectures=[{"x86_64": "amd64"}.get(a["arch"], a["arch"]) for a in x.get("architectures") or []], deprecated=bool(x.get("deprecated")),
                    template_url=https(x.get("github_url")))
        if not c or not (c.get("ports") or c.get("volumes") or c.get("env_vars")):
            return Manifest(**meta, missing=["configuration non publiée par l'éditeur"])
        env, variables = {"PUID": "${NEXUS_UID}", "PGID": "${NEXUS_GID}", "TZ": "${NEXUS_TZ}"}, {}
        for e in c.get("env_vars") or []:
            n = str(e.get("name"))
            if n in env or not re.fullmatch(r"[A-Za-z_]\w*", n):
                continue
            opt = bool(e.get("optional"))
            variables[n] = Variable(name=n, label=n, description=clean(e.get("desc"), 600), default="" if opt else str(e.get("value") or ""), required=not opt and not e.get("value"), type="password" if re.search("PASS|SECRET|TOKEN|KEY", n) else "text")
            env[n] = f"${{{n}}}"
        svc = {"image": f"lscr.io/linuxserver/{entry}:latest", "environment": env, "ports": [f"{p['external']}:{p['internal']}" for p in c.get("ports") or [] if not p.get("optional")],
               "volumes": [f"{v['host_path']}:{v['path']}{':ro' if v.get('read_only') else ''}" for v in c.get("volumes") or [] if not v.get("optional")], "restart": "unless-stopped"}
        if c.get("privileged"):
            svc["privileged"] = True
        for src, dst in (("caps", "cap_add"), ("cap_add", "cap_add")):
            if c.get(src):
                svc[dst] = [str(z.get("cap_add") if isinstance(z, dict) else z) for z in c[src] if not (isinstance(z, dict) and z.get("optional"))]
        if c.get("devices"):
            svc["devices"] = [f"{z['host_path']}:{z['path']}" for z in c["devices"] if not z.get("optional") and z.get("host_path")]
        if c.get("networking") == "host" or c.get("network_mode") == "host":
            svc["network_mode"] = "host"
        if c.get("security_opt"):
            svc["security_opt"] = [str(z.get("run_var") or z.get("compose_var")) for z in c["security_opt"] if isinstance(z, dict) and not z.get("optional")]
        if c.get("shm_size"):
            svc["shm_size"] = str(c["shm_size"])

        def app_path(p):
            m = re.match(r"/path/to/[^/]+(?:/(.*))?$", p)
            return (m[1] or p.rsplit("/", 1)[-1]) if m else None
        return build({"services": {entry: svc}}, Context(variables=variables, app_path=app_path), **meta)
