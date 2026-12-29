"""SECURITY SHIELD : contrôles de sécurité sans intelligence artificielle. « Inconnu » n'est jamais présenté comme « bon »."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .agent import AgentError
from .vault import VaultError

CORE = ("nexus-frontend", "nexus-backend", "nexus-docker-agent")
RISKY = {"SYS_ADMIN", "NET_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_RAWIO", "ALL", "DAC_READ_SEARCH", "BPF"}
SYSTEM = ("/etc", "/boot", "/root", "/usr", "/lib", "/sys", "/var/lib/docker", "/var/run/docker.sock", "/run/docker.sock")


def certificate(folder: Path) -> dict:
    """Certificat public posé par scripts/https.sh. La clé privée n'est jamais visible d'ici."""
    f = folder / "https" / "cert.pem"
    if not f.is_file():
        return {"enabled": False}
    from cryptography import x509
    try:
        c = x509.load_pem_x509_certificates(f.read_bytes())[0]
        try:
            san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            names = [str(x.value) for x in san]
        except x509.ExtensionNotFound:
            names = []
        end = c.not_valid_after_utc
        return {"enabled": True, "names": names[:20], "issuer": c.issuer.rfc4514_string()[:200], "expires": end.timestamp(), "days": (end - datetime.now(timezone.utc)).days, "local": (folder / "https" / "ca.pem").is_file()}
    except (ValueError, IndexError) as e:
        return {"enabled": True, "error": f"certificat illisible : {e}"[:200]}


def exposures(d: dict) -> list[str]:
    """Accès sensibles d'un conteneur, lus dans sa configuration réelle."""
    out = []
    if d["privileged"]:
        out.append("mode privilégié")
    out += [f"réseau, processus ou mémoire du serveur ({k})" for k, v in (("réseau", d["network_mode"]), ("processus", d.get("pid_mode")), ("mémoire partagée", d.get("ipc_mode"))) if v == "host"]
    out += [f"capacité {c.removeprefix('CAP_')}" for c in d["cap_add"] if c.upper().removeprefix("CAP_") in RISKY]
    out += [f"périphérique {x}" for x in d["devices"] if x]
    for m in d["mounts"]:
        src = str(m["source"] or "")
        if src.endswith("docker.sock"):
            out.append("socket Docker")
        elif m["type"] == "bind" and (src == "/" or any(src == s or src.startswith(s + "/") for s in SYSTEM)) and src not in ("/etc/localtime", "/etc/timezone"):
            out.append(f"dossier système {src}" + ("" if m["rw"] else " (lecture seule)"))
    if any("unconfined" in str(x) for x in d["security_opt"]):
        out.append("protections du noyau désactivées")
    return list(dict.fromkeys(out))


class Shield:
    def __init__(self, s):
        self.s, self._at, self._seen = s, 0.0, []

    def containers(self, fresh: bool = False) -> list[dict]:
        """Relevé en lecture seule de tous les conteneurs, gardé cinq minutes."""
        if fresh or time.time() - self._at > 300:
            out = []
            for c in self.s.agent.get("/v1/containers")[:300]:
                try:
                    out.append({"id": c["id"], "name": c["name"], "kind": "core" if c["name"] in CORE else "managed" if c["kind"] == "managed" else "external", "instance": c["instance"], "exposures": exposures(self.s.agent.get(f"/v1/containers/{c['id']}")),
                                "public_ports": sorted({p["host"] for p in c["ports"] if p["host"] and p["ip"] in ("0.0.0.0", "::", "")})})
                except AgentError:
                    continue  # conteneur disparu entre la liste et le détail
            self._seen, self._at = out, time.time()
        return self._seen

    def report(self, https: bool = False, fresh: bool = False) -> dict:
        s, checks = self.s, []

        def add(k: str, group: str, label: str, status: str, detail: str, fix: str = "") -> None:
            checks.append({"id": k, "group": group, "label": label, "status": status, "detail": detail, "fix": fix})
        try:
            cs, err = self.containers(fresh), ""
        except AgentError as e:
            cs, err = [], str(e)
        mine, ext = [c for c in cs if c["kind"] == "managed"], [c for c in cs if c["kind"] == "external"]

        def group(k: str, label: str, words: tuple[str, ...], fix: str) -> None:
            if err:
                return add(k, "docker", label, "unknown", "Docker ne répond pas : contrôle impossible")
            bad, other = ([f"{c['name']} : {x}" for c in g for x in c["exposures"] if x.startswith(words)] for g in (mine, ext))
            add(k, "docker", label, "bad" if bad else "warn" if other else "ok", " ; ".join([*bad, *other][:12]) or f"rien trouvé dans {len(cs)} conteneur(s)", fix if bad or other else "")
        group("privileged", "Conteneurs privilégiés", ("mode privilégié", "protections du noyau"), "Un conteneur privilégié équivaut à un accès complet au serveur. NEXUS ne modifie pas les conteneurs des autres services.")
        group("socket", "Accès au socket Docker", ("socket",), "Réservez cet accès aux outils d'administration de confiance.")
        group("host", "Réseau, processus ou mémoire du serveur", ("réseau,",), "Préférez un réseau Docker dédié lorsque l'application le permet.")
        group("caps", "Capacités et périphériques sensibles", ("capacité", "périphérique"), "Vérifiez que l'application en a vraiment besoin.")
        group("paths", "Dossiers système montés", ("dossier système",), "Un montage en lecture seule limite les dégâts possibles.")
        # Images et vulnérabilités
        scans = {r["image"]: json.loads(r["result"]) for r in s.db.all("SELECT image,result FROM scans")}
        try:
            used = sorted({x["image"] for r in s.db.all("SELECT plan FROM installs WHERE status<>'removed'") for x in json.loads(r["plan"])["images"]})
        except VaultError:  # signalé plus bas par « Secrets chiffrés »
            used = []
        crit = [f"{i} ({scans[i]['counts']['CRITICAL']})" for i in used if i in scans and scans[i]["counts"].get("CRITICAL")]
        todo = [i for i in used if i not in scans]
        add("cve", "images", "Vulnérabilités critiques connues", "bad" if crit else "unknown" if todo else "ok", " ; ".join(crit[:8]) or (f"{len(todo)} image(s) installée(s) jamais analysée(s)" if todo else f"{len(used)} image(s) analysée(s)"), "Lancez l'analyse, puis mettez à jour les applications concernées." if crit or todo else "")
        old = [r["name"] for r in s.db.all("SELECT i.name FROM installs i JOIN apps a ON a.id=i.app_id WHERE i.status<>'removed' AND a.maintenance='abandoned'")]
        add("maintained", "images", "Applications maintenues", "warn" if old else "ok", ("projet abandonné : " + ", ".join(old[:8])) if old else "aucune application installée n'est connue comme abandonnée", "Cherchez une alternative dans la fiche de l'application." if old else "")
        # NEXUS lui-même
        cert = certificate(s.cfg.data_dir)
        if cert.get("error"):
            add("https", "acces", "HTTPS", "bad", cert["error"], "Relancez scripts/https.sh.")
        elif cert["enabled"]:
            d = cert["days"]
            add("https", "acces", "HTTPS", "bad" if d < 0 else "warn" if d < 30 else "ok", f"certificat expiré depuis {-d} jour(s)" if d < 0 else f"certificat valable encore {d} jour(s)", "sudo sh scripts/https.sh --renouveler" if d < 30 else "")
        else:
            add("https", "acces", "HTTPS", "ok" if https or s.cfg.cookie_secure else "warn", "connexion chiffrée par un mandataire" if https or s.cfg.cookie_secure else "l'interface est servie en HTTP : le mot de passe circule en clair sur le réseau local", "" if https or s.cfg.cookie_secure else "Voir Aide, « Activer HTTPS ».")
        add("cookie", "acces", "Cookie de session", "ok" if https or s.cfg.cookie_secure else "warn", "réservé à HTTPS, invisible des scripts, limité à NEXUS" if https or s.cfg.cookie_secure else "invisible des scripts et limité à NEXUS, mais transmis en HTTP")
        bare = s.db.val("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0 AND (totp_secret IS NULL OR totp_secret='')")
        add("totp", "acces", "Double authentification des administrateurs", "warn" if bare else "ok", f"{bare} administrateur(s) sans deuxième facteur" if bare else "active pour tous les administrateurs", "Activez-la dans Paramètres, Mon compte." if bare else "")
        add("vault", "secrets", "Secrets chiffrés", "ok" if s.db.vault.can_open(s.db.setting("vault_check", "")) else "bad", "AES-256-GCM, clé dans un fichier séparé de la base")
        rec = bool(s.db.setting("recovery_key"))
        add("recovery", "secrets", "Phrase de récupération", "ok" if rec else "warn", "définie" if rec else "absente : après la perte du serveur, les secrets sauvegardés seraient illisibles", "" if rec else "Sauvegardes, « Phrase de récupération ».")
        last = s.db.one("SELECT created,ok FROM backups ORDER BY created DESC LIMIT 1")
        copies = s.db.val("SELECT MAX(verified) FROM copies")
        add("backup", "secrets", "Sauvegarde récente et relue", "warn" if not last or time.time() - last["created"] > 8 * 86400 else "ok" if last["ok"] else "bad" if last["ok"] == 0 else "unknown", "aucune sauvegarde" if not last else f"dernière le {time.strftime('%d/%m/%Y', time.localtime(last['created']))}", "" if last and last["ok"] else "Planifiez une sauvegarde.")
        add("copy", "secrets", "Copie hors du serveur", "ok" if copies and time.time() - copies < 31 * 86400 else "warn", f"dernière copie relue le {time.strftime('%d/%m/%Y', time.localtime(copies))}" if copies else "aucune copie extérieure vérifiée", "" if copies else "Sauvegardes, « Destinations ».")
        wide = sorted({p for c in ext + mine for p in c["public_ports"]})
        add("ports", "reseau", "Ports ouverts sur toutes les interfaces", "unknown" if err else "ok" if not wide else "warn", err or (f"{len(wide)} port(s) : {', '.join(map(str, wide[:25]))}" if wide else "aucun"), "Normal sur un réseau privé. Ne redirigez jamais ces ports depuis votre box." if wide else "")
        try:
            g = s.agent.get("/v1/firewall")
            st = g.get("status") or {}
            bad = [*(st.get("conflicts") or []), *(st.get("overlaps") or [])]
            add("guard", "reseau", "Gardien du pare-feu", "warn" if bad or (g.get("active") and st.get("ok") is False) else "ok" if g.get("active") else "unknown", " ; ".join(bad[:5]) or st.get("message") or ("actif" if g.get("active") else "non installé, utile seulement si votre système filtre les échanges entre conteneurs"))
        except AgentError:
            add("guard", "reseau", "Gardien du pare-feu", "unknown", "état illisible")
        for k, label, detail in (("ssrf", "Adresses contactées par NEXUS", "HTTPS seulement, adresses privées refusées, adresse vérifiée puis imposée"), ("csrf", "Requêtes falsifiées et scripts injectés", "jeton par session, origine contrôlée, politique de contenu stricte"),
                                 ("separation", "Séparation des privilèges", "l'interface et le serveur n'ont pas accès à Docker ; seul l'agent, sans port publié, l'utilise"), ("code", "Catalogues", "leur contenu est lu comme une donnée, aucun script de catalogue n'est exécuté")):
            add(k, "conception", label, "ok", detail + " (couvert par les tests automatiques)")
        n = {k: sum(c["status"] == k for c in checks) for k in ("ok", "warn", "bad", "unknown")}
        return {"checks": checks, "counts": n, "certificate": cert, "containers": [c for c in cs if c["exposures"]], "at": self._at or None, "error": err}
