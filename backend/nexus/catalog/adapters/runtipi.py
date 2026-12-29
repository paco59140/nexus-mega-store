import json
import re

from ...compose import ComposeError, Context, build, load_yaml
from ...models import Variable
from .base import Adapter, adapter, as_list, clean, https, reader

BUILTIN = {
    "APP_PORT": "${NEXUS_APP_PORT}", "APP_DOMAIN": "${NEXUS_APP_HOSTPORT}", "APP_HOST": "${NEXUS_HOST}", "APP_PROTOCOL": "http",
    "TZ": "${NEXUS_TZ}", "INTERNAL_IP": "${NEXUS_HOST}", "LOCAL_DOMAIN": "local", "NETWORK_INTERFACE": "${NEXUS_HOST}", "DNS_IP": "1.1.1.1",
    "APP_EXPOSED": "false", "ROOT_FOLDER_HOST": "/runtipi", "APP_DATA_DIR": "/runtipi/app-data", "APP_ID": "${NEXUS_INSTANCE}",
}


def app_path(p: str) -> str | None:
    p = p.replace("${APP_DATA_DIR}", "/runtipi/app-data").replace("${ROOT_FOLDER_HOST}", "/runtipi")
    for pre in ("/runtipi/app-data", "/runtipi"):
        if p == pre or p.startswith(pre + "/"):
            return p[len(pre):].lstrip("/") or "."
    return None


def dynamic(data: dict) -> tuple[dict, tuple[str, int] | None]:
    """docker-compose.json « dynamique » de Runtipi -> structure Compose."""
    out, web = {}, None
    keys = {"command": "command", "entrypoint": "entrypoint", "user": "user", "networkMode": "network_mode", "privileged": "privileged", "capAdd": "cap_add",
            "capDrop": "cap_drop", "tty": "tty", "stdinOpen": "stdin_open", "hostname": "hostname", "devices": "devices", "securityOpt": "security_opt",
            "sysctls": "sysctls", "pid": "pid", "deploy": "deploy", "shmSize": "shm_size", "workingDir": "working_dir", "ulimits": "ulimits", "extraHosts": "extra_hosts", "readOnly": "read_only"}
    for s in data.get("services") or []:
        d: dict = {"image": s["image"]}
        for a, b in keys.items():
            if a in s:
                d[b] = s[a]
        env = s.get("environment") or {}
        d["environment"] = {e["key"]: e.get("value") for e in env} if isinstance(env, list) else env
        d["volumes"] = [{"type": "bind", "source": v["hostPath"], "target": v["containerPath"], "read_only": v.get("readOnly", False)} for v in s.get("volumes") or []]
        d["ports"] = []
        for p in s.get("addPorts") or []:
            for proto in ["tcp"] * bool(p.get("tcp")) + ["udp"] * bool(p.get("udp")) or ["tcp"]:
                d["ports"].append(f"{p['hostPort']}:{p['containerPort']}/{proto}")
        dep = s.get("dependsOn")
        if dep:
            d["depends_on"] = dep
        if s.get("healthCheck"):
            h = s["healthCheck"]
            d["healthcheck"] = {"test": h["test"], "interval": h.get("interval"), "timeout": h.get("timeout"), "retries": h.get("retries"), "start_period": h.get("startPeriod")}
        if s.get("isMain") and s.get("internalPort"):
            web = (s["name"], int(s["internalPort"]))
        out[s["name"]] = d
    return {"services": out}, web


@adapter
class Runtipi(Adapter):
    format, label = "runtipi", "Runtipi"
    sparse = ["/apps/*/config.json", "/apps/*/docker-compose.*", "/apps/*/metadata/description.md", "/apps/*/data/**"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?apps/[^/]+/config\.json"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        c = json.loads(tree.read(entry) or "")
        variables = {}
        for f in c.get("form_fields") or []:
            n = f.get("env_variable")
            if not n:
                continue
            t = f.get("type")
            opts = [str(o.get("value") if isinstance(o, dict) else o) for o in f.get("options") or []]
            default = f.get("default", "")
            variables[n] = Variable(
                name=n, label=f.get("label") or n, description=clean(f.get("hint", ""), 500), required=bool(f.get("required")) and t != "random",
                type="secret" if t == "random" else "select" if opts else {"password": "password", "boolean": "bool", "number": "number", "email": "email", "url": "url"}.get(t, "text"),
                generator=("base64" if f.get("encoding") == "base64" else "hex") if t == "random" else "", length=min(max(int(f.get("min") or 32), 1), 512),
                default=("true" if default else "false") if t == "boolean" else str(default if default is not None else ""), options=opts)
        web = None
        dyn = tree.read(f"{base}/docker-compose.json")
        if dyn:
            data, web = dynamic(json.loads(dyn.replace("\"${APP_PORT}\"", str(c.get("port") or 8080))))
        else:
            raw = tree.read(f"{base}/docker-compose.yml")
            if not raw:
                raise ComposeError("fichier Compose absent")
            data = load_yaml(raw)
        ctx = Context(variables=variables, builtins=BUILTIN.get, app_path=app_path, web=web, **reader(tree, base))
        # Le port public par défaut vient de config.json.
        ctx.builtins = lambda n: str(c.get("port") or 8080) if n == "APP_PORT" else BUILTIN.get(n)
        m = build(data, ctx, key=c.get("id") or base.rsplit("/", 1)[-1], name=c["name"], description=clean(tree.read(f"{base}/metadata/description.md") or c.get("short_desc", "")),
                  categories=as_list(c.get("categories")), version=str(c.get("version", "")), publisher=str(c.get("author", "")), website=https(c.get("website")), repository=https(c.get("source")),
                  architectures=[str(a) for a in c.get("supported_architectures") or []], deprecated=bool(c.get("deprecated")) or c.get("available") is False, template_url=tree.file_url(base))
        for s in m.services:
            for p in s.ports:
                if m.web and s.name == m.web.service and p.container == m.web.port and not p.host:
                    p.host = int(c.get("port") or 0) or None
        if c.get("https"):
            m.web and setattr(m.web, "scheme", "https")
        if c.get("url_suffix") and m.web:
            m.web.path = "/" + re.sub(r"[^\w/.?=#&-]", "", c["url_suffix"]).lstrip("/")
        if c.get("dynamic_config") is False and "nginx.conf" in str(data):
            m.notes.append("configuration réseau spécifique à vérifier")
        return m
