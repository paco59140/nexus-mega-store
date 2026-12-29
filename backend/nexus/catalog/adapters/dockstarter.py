import re
import tomllib

from ...compose import ComposeError, Context, build, load_yaml
from ...models import Variable
from .base import Adapter, adapter, clean, https

BUILTIN = {"PUID": "${NEXUS_UID}", "PGID": "${NEXUS_GID}", "TZ": "${NEXUS_TZ}", "UMASK": "022", "DOCKER_HOSTNAME": "${NEXUS_HOST}", "DOCKER_GID": "0",
           "DOCKER_VOLUME_CONFIG": "/dockstarter-config", "DOCKER_VOLUME_STORAGE": "/mnt/storage", "HOME": "/home/nexus", "LAN_NETWORK": "192.168.0.0/16"}


def deep(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        cur = out.get(k)
        out[k] = deep(cur, v) if isinstance(cur, dict) and isinstance(v, dict) else [*cur, *v] if isinstance(cur, list) and isinstance(v, list) else v
    return out


def dotenv(s: str) -> dict[str, str]:
    out = {}
    for line in s.splitlines():
        m = re.match(r"\s*([A-Za-z_]\w*)\s*=\s*(?:'([^']*)'|\"([^\"]*)\"|([^#\s]*))", line)
        if m:
            out[m[1]] = m[2] or m[3] or m[4] or ""
    return out


@adapter
class DockStarter(Adapter):
    format, label = "dockstarter", "DockSTARTer"
    sparse = ["/.apps/**"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?\.apps/([^/]+)/\1\.labels\.yml"))

    def parse(self, tree, entry):
        base, file = entry.rsplit("/", 1)
        app = file.removesuffix(".labels.yml")

        def read(n):
            s = tree.read(f"{base}/{n}") or ""
            return re.sub(r"<__instance>", "", s, flags=re.I)
        data: dict = {}
        for part in (f"{app}.yml", f"{app}.labels.yml", f"{app}.x86_64.yml", f"{app}.ports.yml", f"{app}.hostname.yml"):
            s = read(part)
            if s:
                data = deep(data, load_yaml(s) or {})
        if not read(f"{app}.x86_64.yml"):
            raise ComposeError("aucune image x86_64")
        svc = (data.get("services") or {}).get(app)
        if not svc:
            raise ComposeError("service principal absent")
        labels = svc.get("labels") or {}
        svc.pop("env_file", None)
        env = dotenv(read(".env"))
        appenv = dotenv(read(f".env.app.{app}"))
        variables = {}
        for k, v in env.items():
            if not k.endswith(("__ENABLED", "__NETWORK_MODE", "__STORAGE_ON", "__IMAGE_SOURCE")):
                variables[k] = Variable(name=k, label=k.split("__")[-1].replace("_", " ").title(), default=v)
        extra = {}
        for k, v in appenv.items():
            variables.setdefault(k, Variable(name=k, label=k, default=v if "$" not in v else "", type="password" if re.search("PASS|SECRET|TOKEN|KEY", k) else "text"))
            extra[k] = f"${{{k}}}"
        cur = svc.get("environment") or {}
        svc["environment"] = {**extra, **(dict(str(x).split("=", 1) for x in cur) if isinstance(cur, list) else cur)}
        meta = {}
        try:
            meta = tomllib.loads(read(f"{app}.meta.toml"))
        except tomllib.TOMLDecodeError:
            pass
        links = re.findall(r"\((https?://[^)\s]+)\)", read("README.md"))
        repo = next((u for u in links if re.match(r"https://github\.com/[^/]+/[^/]+/?$", u) and "linuxserver/docker" not in u and "hotio" not in u and "GhostWriters" not in u), "")

        def pth(p):
            return p.split("/", 3)[3] if p.startswith("/dockstarter-config/") and p.count("/") > 2 else "config" if p.startswith("/dockstarter-config/") else None

        def app_path(p):
            return pth(p.replace("${DOCKER_VOLUME_CONFIG?}", "/dockstarter-config").replace("${DOCKER_VOLUME_CONFIG}", "/dockstarter-config"))
        return build(data, Context(variables=variables, builtins=BUILTIN.get, app_path=app_path), key=app, name=str(labels.get("com.dockstarter.appinfo.nicename") or app),
                     description=clean(labels.get("com.dockstarter.appinfo.description", "")), repository=https(repo), categories=[str(x) for x in meta.get("categories") or []],
                     deprecated=str(labels.get("com.dockstarter.appinfo.deprecated")).lower() == "true", template_url=tree.file_url(base))
