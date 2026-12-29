"""Déduplication : deux modèles ne sont réunis que si une preuve d'identité existe."""
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit

_DB = r"postgres(?:ql)?|mysql|mariadb|sqlite|mongo(?:db)?|redis|clickhouse|mssql|external-?(?:db|database)|s3|minio|garage|traefik|caddy|gpu|cuda|nvidia|cpu|vpn|gluetun|worker|elasticsearch|meilisearch|rabbitmq|kafka"
VARIANT = re.compile(rf"[-_ ]+(?:(?:with|and|w|using|mit|avec|without)[-_ ]+.+|(?:{_DB})|only|official|standalone|simple|docker|app|stack|compose|ce|oss|community(?:[-_ ]edition)?|self[-_ ]?hosted|latest|beta|dev|develop|nightly|stable|legacy|lts|alpine|container|server|v?\d+)$", re.I)
GENERIC = {"nginx", "alpine", "ubuntu", "debian", "node", "python", "php", "httpd", "busybox", "postgres", "mysql", "mariadb", "redis", "mongo", "caddy", "traefik", "openjdk", "ruby", "golang", "bash", "valkey/valkey", "linuxserver/nginx",
           "ich777/steamcmd", "cm2network/steamcmd", "docker", "tomcat", "amir20/dozzle-empty", "gcr.io/distroless/static"}
# Ce qui peut entourer le nom d'une application sans en faire une autre : empaqueteur, variante ou composant.
PART = re.compile(r"(binhex|hotio|linuxserver|lsio|ich777|imagegenius|jlesage|official|unraid|docker|)(\d*|4k|nightly|gpu|nvidia|cuda|rocm|vpn|db|database|postgres(ql)?\d*|mysql|mariadb|mongo(db)?|redis|valkey|cache|worker|web|webui|ui|api|frontend|backend|server|nginx|proxy|certbot|celery(beat|flower)?|cron|"
                  r"scheduler|queue|runner|runtime|migrat\w*|ingest(er|or)?|gateway|search|admin(frontend)?|gotrue|minio|ml|machinelearning|transactor|collaborator|workspace|front|account|stats|rekoni|app|main|core)(unraid|docker)?")
DATABASES = ("postgres", "mysql", "mariadb", "redis", "mongo", "memcached", "valkey/valkey", "influxdb", "rabbitmq")
STORE_REPOS = re.compile(r"github\.com/(linuxserver/|hotio/|portainer/templates|getumbrel/|runtipi/|IceWhaleTech/|bigbeartechworld/|azukaar/cosmos-servapps|dokploy/templates|docker-library/|docker/)", re.I)

SHARED_HOSTS = re.compile(r"(^|\.)(github\.(com|io)|gitlab\.(com|io)|codeberg\.org|docker\.com|linuxserver\.io|readthedocs\.io|gitbook\.io|sourceforge\.net|(co|com|org)\.\w\w|netlify\.app|vercel\.app|pages\.dev|wikipedia\.org|steampowered\.com)$")


@dataclass
class Item:
    tid: int
    key: str
    name: str
    repo: str
    website: str
    image: str
    family: str = ""


def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s.replace("&", " and ").replace("+", " plus ")).strip("-")


def base_name(s: str) -> str:
    """Nom canonique : sans suffixe de variante ni séparateurs."""
    s = slug(re.sub(r"\s*\([^)]*\)\s*$", "", s) or s)
    for _ in range(4):
        new = VARIANT.sub("", s)
        if new == s or len(new) < 2:
            break
        s = new
    return s.replace("-", "")


def norm_repo(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?(github\.com|gitlab\.com|codeberg\.org)/([^/\s]+)/([^/\s#?]+)", url or "", re.I)
    if not m or STORE_REPOS.search(url):
        return ""
    name = m[3].removesuffix(".git").lower().replace("_", "-")
    if re.search(r"^docker-|-docker$|dockerfiles?$|docker-stacks|^containers?$|-container$|-library-image$", name):
        return ""  # dépôt d'empaquetage, pas le projet lui-même
    return f"{m[1]}/{m[2]}/{name}".lower()


def norm_image(image: str) -> str:
    s = image.split("@")[0]
    head, sep, last = s.rpartition("/")
    s = (head + sep + last.split(":")[0]).lower()
    for p in ("docker.io/", "index.docker.io/", "registry.hub.docker.com/", "library/"):
        s = s.removeprefix(p)
    return re.sub(r"^(?:lscr\.io|ghcr\.io)/linuxserver/", "linuxserver/", s)


def site(url: str) -> str:
    """Domaine du site officiel, sauf hébergeurs communs à de nombreux projets."""
    h = (urlsplit(url or "").hostname or "").lower().removeprefix("www.")
    if not h or SHARED_HOSTS.search(h):
        return ""
    return ".".join(h.split(".")[-2:])


def group(items: list[Item]) -> tuple[dict[int, int], dict[int, str]]:
    """Retourne (modèle -> représentant, modèle -> preuve)."""
    parent = {i.tid: i.tid for i in items}
    why: dict[int, str] = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, reason: str) -> None:
        if a == b:
            return
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
        why.setdefault(a, reason)
        why.setdefault(b, reason)

    info = {i.tid: (base_name(i.name), base_name(i.key), norm_repo(i.repo), norm_image(i.image)) for i in items}
    by_repo, by_image, by_name = defaultdict(list), defaultdict(list), defaultdict(list)
    for i in items:
        n, k, r, im = info[i.tid]
        if r:
            by_repo[r].append(i.tid)
        if im and im not in GENERIC:
            by_image[im].append(i.tid)
        for x in {n, k} - {""}:
            by_name[x].append(i.tid)

    def same_name(a, b) -> bool:
        return bool({*info[a][:2]} & {*info[b][:2]} - {""})

    def close(a, b) -> bool:
        x, y = sorted((info[a][0], info[b][0]), key=len)
        return same_name(a, b) or (len(x) >= 4 and (y.startswith(x) or y.endswith(x)))

    for tids in by_repo.values():
        seen: dict = {}
        for t in tids:
            for key in (("n", info[t][0]), ("n", info[t][1]), ("i", info[t][3] if info[t][3] not in GENERIC else "")):
                if key[1]:
                    if key in seen:
                        union(seen[key], t, "même dépôt officiel")
                    seen.setdefault(key, t)
    def core(t: int, repo: str) -> bool:
        """Le nom contient celui du dépôt officiel : « binhex-sonarr », « sonarr-4k » ou « sonarr-db » décrivent Sonarr, pas une autre application."""
        r = repo.rsplit("/", 1)[-1].replace("-", "").replace(".", "")
        return len(r) >= 3 and any(n.count(r) == 1 and PART.fullmatch(n.replace(r, "", 1)) for n in info[t][:2])
    families = defaultdict(list)
    for i in items:
        if i.family:
            families[i.family].append(i.tid)
    for tids in families.values():
        for t in tids[1:]:
            union(tids[0], t, "morceaux d'une même application")
    for repo, tids in by_repo.items():
        same = [t for t in tids if core(t, repo)]
        for t in same[1:]:
            union(same[0], t, "même dépôt officiel")
    for im in DATABASES:
        # « postgresql15 » et « Postgres 17 » : la même base, dans une autre version.
        same = [i.tid for i in items if norm_image(i.image) == im and re.fullmatch(rf"{im}(ql|db|server)?\d*(alpine)?", info[i.tid][0])]
        for t in same[1:]:
            union(same[0], t, "même image officielle")
    for tids in by_image.values():
        for i, t in enumerate(tids):
            for o in tids[:i]:
                if close(o, t):
                    union(o, t, "même image Docker principale")
                    break
    # Les preuves se comparent entre groupes entiers : un modèle sans dépôt ne doit pas servir de pont entre deux logiciels homonymes.
    members = defaultdict(set)
    for t in parent:
        members[find(t)].add(t)
    sites = {i.tid: site(i.website) for i in items}

    raw = {i.tid: slug(i.name) for i in items}

    def owners(repos: set, images: set) -> set:
        return {r.split("/")[1] for r in repos} | {p[-2] for i in images - GENERIC if len(p := i.split("/")) > 1} - {"linuxserver"}

    def verdict(a: int, b: int) -> str:
        ga, gb = members[find(a)], members[find(b)]
        name = info[b][0]
        # Même nom, mais dépôt ou site de celui qui publie le modèle : ce n'est pas la preuve d'un autre logiciel.
        if len(ga) >= 4 and len(gb) == 1 and slug(name) == slug(info[a][0]) and len(name) >= 5 and not any(name in r.rsplit("/", 1)[-1].replace("-", "").replace(".", "") for r in {info[t][2] for t in gb} - {""}) \
                and not (sites[b] and name in sites[b].replace("-", "")) and name in norm_image(info[b][3]).replace("-", "").replace("_", ""):
            return "même nom et image du même nom, dépôt d'empaquetage"
        (ra, rb), (ia, ib), (wa, wb) = (({f(t) for t in ga} - {""}, {f(t) for t in gb} - {""}) for f in (lambda t: info[t][2], lambda t: info[t][3], lambda t: sites[t]))
        if ra & rb or ia & ib - GENERIC:
            return "même nom, même dépôt ou même image"
        if ra and rb:
            if {x.rsplit("/", 1)[1] for x in ra} & {x.rsplit("/", 1)[1] for x in rb}:
                return "même nom et même nom de dépôt (dépôt déplacé)"
            return "même nom et même éditeur" if {x.split("/")[1] for x in ra} & {x.split("/")[1] for x in rb} else ""
        if owners(ra, ia) & owners(rb, ib):
            return "même nom et même éditeur"
        # « X avec Y » est une variante de X, pas une application de plus.
        alias = any(re.search(r"-(with|and|avec)-", raw[t]) for t in ga | gb)
        return "" if wa and wb and not wa & wb and not alias else "même nom canonique, sans contradiction"

    for tids in by_name.values():
        for t in sorted(tids, key=lambda t: (-len(members[find(t)]), t)):
            for main in sorted({find(x) for x in tids}, key=lambda r: (-len(members[r]), r)):
                if find(t) == find(main):
                    break
                if len(members[find(t)]) <= len(members[find(main)]) and (reason := verdict(main, t)):
                    joined = members[find(main)] | members[find(t)]
                    union(main, t, reason)
                    members[find(t)] = joined
                    break
    return {t: find(t) for t in parent}, why
