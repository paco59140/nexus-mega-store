import json
import re
import tomllib

from ...compose import ComposeError, Context, build, load_yaml
from ...models import Variable
from .base import Adapter, adapter, as_list, clean, https

HELPER = re.compile(r"\$\{(password|base64|hash|jwt|uuid|username|email|domain|timestamp|timestampms|timestamps|randomPort)(?::([^}]*))?\}")


@adapter
class Dokploy(Adapter):
    format, label = "dokploy", "Dokploy Templates"
    sparse = ["/blueprints/*/docker-compose.yml", "/blueprints/*/template.toml", "/blueprints/*/meta.json"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?blueprints/[^/]+/template\.toml"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        key = base.rsplit("/", 1)[-1]
        meta = json.loads(tree.read(f"{base}/meta.json") or "{}")
        raw = tree.read(f"{base}/docker-compose.yml")
        if not raw:
            raise ComposeError("fichier Compose absent")
        try:
            t = tomllib.loads(tree.read(entry) or "")
        except tomllib.TOMLDecodeError as e:
            raise ComposeError(f"template.toml invalide : {e}") from e
        cfg, variables, missing, n = t.get("config") or {}, {}, [], [0]

        def helper(v: str, owner: str) -> str:
            """${password:32}… -> variable secrète NEXUS ; les autres citations restent des variables."""
            def sub(m):
                kind, arg = m[1], m[2] or ""
                if kind == "domain":
                    return "${NEXUS_APP_HOSTPORT}"
                if kind == "email":
                    return "admin@example.com"
                if kind == "username":
                    return "nexus"
                if kind in ("jwt", "timestamp", "timestampms", "timestamps", "randomPort"):
                    missing.append(f"fonction Dokploy non prise en charge : {kind}")
                    return ""
                n[0] += 1
                name = re.sub(r"\W", "_", f"{owner}_{n[0]}").upper()
                if not re.match(r"[A-Z_]", name):
                    name = "V_" + name
                variables[name] = Variable(name=name, label=owner, type="secret", length=int(arg) if arg.isdigit() and 1 <= int(arg) <= 512 else 32,
                                           generator={"password": "alnum", "base64": "base64", "hash": "hex", "uuid": "uuid"}[kind])
                return f"${{{name}}}"
            return HELPER.sub(sub, v)
        decl = {k: helper(str(v), k) for k, v in (t.get("variables") or {}).items()}

        def expand(v: str, owner: str) -> str:
            for _ in range(5):
                new = re.sub(r"\$\{(\w+)\}", lambda m: decl.get(m[1], m[0]), v)
                if new == v:
                    break
                v = new
            return helper(v, owner)
        env = cfg.get("env") or {}
        if isinstance(env, list):
            env = {k: v for x in env for k, v in (x.items() if isinstance(x, dict) else [str(x).partition("=")[::2]])}
        for k, v in env.items():
            if re.fullmatch(r"[A-Za-z_]\w*", str(k)):
                v = expand(("true" if v else "false") if isinstance(v, bool) else str(v), k)
                variables[k] = Variable(name=k, label=k, default=v, type="password" if re.search("PASS|SECRET|TOKEN|KEY", k) and "${" not in v else "text")
        files = {}
        for m in as_list(cfg.get("mounts")):
            p = re.sub(r"^(\.\./)?(\./)?(files/)?", "", str(m.get("filePath", "")).lstrip("/"))
            if p and ".." not in p:
                files[p] = expand(str(m.get("content", "")), p)

        def app_path(p):
            r = re.sub(r"^(\.\./files|\./files|\.)(/|$)", "", p) if p.startswith(("../files", "./")) else None
            return (r or ".") if r is not None else None
        web = next(((d["serviceName"], int(d["port"])) for d in as_list(cfg.get("domains")) if d.get("serviceName") and d.get("port")), None)
        links = meta.get("links") or {}
        # Un dossier monté peut contenir des fichiers fournis : ils doivent être écrits aussi.
        m = build(load_yaml(raw), Context(variables=variables, app_path=app_path, extra_files=files, web=web, builtins={"APP_NAME": "${NEXUS_INSTANCE}"}.get), key=str(meta.get("id") or key), name=str(meta.get("name") or key),
                  description=clean(meta.get("description")), version=str(meta.get("version") or ""), categories=[str(x) for x in as_list(meta.get("tags"))], website=https(links.get("website")),
                  repository=https(links.get("github")), template_url=tree.file_url(base), missing=sorted(set(missing)))
        have = {f.path for f in m.files}
        from ...models import FileSpec
        dirs = {x.source for s in m.services for x in s.mounts if x.kind == "app"}
        for p, c in files.items():
            if p not in have and any(d == "" or p.startswith(d + "/") for d in dirs):
                m.files.append(FileSpec(path=p, content=c, interpolate=True))
        return m
