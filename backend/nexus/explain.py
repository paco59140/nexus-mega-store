"""Explication des échecs : un message technique devient une cause probable et des corrections, jamais appliquées seules."""
import re

# (code, motif, titre, cause, corrections). L'ordre compte : du plus précis au plus général.
CASES: list[tuple[str, str, str, str, list[str]]] = [
    ("rate-limit", r"toomanyrequests|rate limit|429", "Limite de téléchargement du registre atteinte", "Le registre d'images limite le nombre de téléchargements anonymes par adresse Internet.",
     ["Attendez quelques heures puis relancez l'installation : les images déjà reçues ne sont pas retéléchargées.", "Choisissez un modèle qui utilise un autre registre, comme ghcr.io ou lscr.io, dans la liste des variantes."]),
    ("dns", r"lookup .*(no such host|server misbehaving|i/o timeout)|temporary failure in name resolution|EAI_AGAIN|could not resolve host|name or service not known|getaddrinfo", "Un nom de domaine n'est pas résolu", "Le serveur ou un conteneur n'arrive pas à trouver l'adresse d'un nom. La cause est souvent le serveur DNS du réseau, ou un nom de service qui n'existe pas dans l'application.",
     ["Lancez un diagnostic dans la page Réseaux : il teste séparément le DNS interne et le DNS vers Internet.", "Vérifiez le serveur DNS configuré sur le serveur ou sur votre box."]),
    ("image", r"manifest (for .* )?(unknown|not found)|not found: manifest|pull access denied|repository does not exist|image introuvable|no matching manifest|unauthorized: |denied: |registre privé|accès refusé par le registre", "Image indisponible", "Le registre ne connaît plus cette image ou cette version, ou bien elle n'existe pas pour ce processeur.",
     ["Choisissez une autre variante du modèle dans la fiche de l'application.", "Synchronisez la source : le modèle a peut-être été corrigé depuis."]),
    ("disk", r"no space left on device|espace disque insuffisant|disk quota exceeded|ENOSPC", "Espace disque insuffisant", "Le disque qui contient les images ou les données est plein.",
     ["Retirez des images inutilisées dans la page Images Docker.", "Supprimez d'anciennes sauvegardes, après en avoir copié une ailleurs.", "Libérez de la place sur le volume du serveur."]),
    ("memory", r"mémoire insuffisante|out of memory|OOMKilled|cannot allocate memory|code 137|heap out of memory", "Mémoire insuffisante", "Le système a arrêté le conteneur parce qu'il demandait plus de mémoire que disponible ou que sa limite.",
     ["Augmentez la limite de mémoire dans le mode Avancé de l'installation.", "Arrêtez une application inutilisée pendant l'essai.", "Cherchez une alternative plus légère dans la fiche de l'application."]),
    ("port", r"port is already allocated|address already in use|EADDRINUSE|déjà utilisé par|ports are not available", "Port déjà occupé", "Un autre conteneur ou un service du serveur utilise ce port.",
     ["Laissez le champ du port vide : NEXUS choisit un port libre.", "La page Réseaux indique qui occupe chaque port."]),
    ("subnet", r"pool overlaps|chevauch|plus aucun sous-réseau libre|invalid pool request|no available network|could not find an available", "Réseau incompatible", "L'adresse du réseau prévu chevauche un réseau existant du serveur.",
     ["Relancez la vérification : NEXUS cherche un autre sous-réseau libre.", "Changez la plage NEXUS_SUBNET_POOL dans le fichier .env si votre réseau local l'utilise déjà."]),
    ("policy", r"autorisation sensible|refusé par la politique|n'est pas dans la liste autorisée|accès .*n'accorde jamais|registre .*non reconnu", "Bloqué par la politique de sécurité", "Cette application demande un droit que l'agent refuse par défaut, ou une image d'un registre non reconnu.",
     ["Lisez l'analyse des risques dans la fiche. Une autre variante demande peut-être moins de droits.", "Un administrateur peut ouvrir cette seule autorisation dans le fichier .env, en connaissance de cause."]),
    ("permission", r"permission denied|EACCES|operation not permitted|EPERM|read-only file system|code 126|can't open config file", "Permission refusée dans le conteneur", "L'application n'a pas le droit de lire ou d'écrire un de ses fichiers, souvent parce que le dossier appartient à un autre utilisateur ou que l'image attend un fichier que le modèle ne fournit pas.",
     ["Essayez une autre variante du modèle : l'image et l'utilisateur prévus peuvent différer.", "Réinstallez avec un nouveau nom pour repartir de dossiers propres, si l'application n'avait pas encore de données."]),
    ("credentials", r"password authentication failed|access denied for user|authentication failed|role .* does not exist|WRONGPASS", "Mot de passe de base de données refusé", "La base existante a été créée avec un autre mot de passe : il n'est lu qu'à la première création des données.",
     ["Remettez l'ancien mot de passe dans les réglages.", "Restaurez une sauvegarde : elle contient les réglages d'origine.", "Pour une nouvelle installation, choisissez un nom qui n'a jamais servi."]),
    ("firewall", r"délai dépassé|connection timed out|i/o timeout|ETIMEDOUT|no route to host|EHOSTUNREACH|ConnectTimeout", "Trafic probablement bloqué", "Une connexion part mais ne reçoit aucune réponse, ce qui est typique d'un pare-feu. Sur UGREEN, la chaîne UG_FORWARD coupe les échanges entre conteneurs.",
     ["Vérifiez dans la page Réseaux que le gardien du pare-feu est actif.", "Si l'application contacte Internet sur un port particulier, ajoutez ce port dans le choix de sortie Internet."]),
    ("dependency", r"connection refused|ECONNREFUSED|could not connect to server|can't connect to (mysql|local)|dependency failed|waiting for (database|db|postgres|redis)|n'est pas prêt", "Un service attendu ne répond pas", "Un conteneur dépend d'un autre qui n'est pas encore prêt, ou qui a échoué.",
     ["Regardez d'abord les journaux de la base de données ou du service nommé dans le message.", "Relancez l'installation : un premier démarrage peut être lent sur un disque chargé."]),
    ("restart-loop", r"redémarre en boucle|ne reste pas démarré|back-off restarting", "Redémarrage en boucle", "Le programme démarre puis s'arrête aussitôt. La raison figure presque toujours dans ses derniers journaux.",
     ["Lisez les dernières lignes du journal ci-dessous.", "Vérifiez les variables obligatoires dans le mode Avancé."]),
    ("health", r"unhealthy|health ?check|bonne santé", "Test de santé en échec", "Le conteneur tourne, mais le contrôle prévu par son modèle ne réussit pas.",
     ["Un premier démarrage long peut suffire à l'expliquer : relancez une fois.", "Comparez avec une autre variante du modèle."]),
    ("interrupted", r"interrompue|injoignable|ConnectError|annulée par", "Opération interrompue", "NEXUS ou son agent s'est arrêté pendant l'opération. Au redémarrage, il retire seul ce qui était inachevé.",
     ["Vérifiez que les trois conteneurs NEXUS sont en bonne santé, puis recommencez."]),
    ("exit", r"arrêté avec le code \d+|exited with code", "Le programme s'est arrêté", "Le conteneur s'est terminé avec une erreur.", ["Lisez les dernières lignes du journal ci-dessous.", "Essayez une autre variante du modèle."]),
]


def explain(error: str, logs: str = "") -> dict | None:
    """L'erreur nomme le symptôme ; les journaux du conteneur, s'ils disent mieux, donnent la cause."""
    if not error and not logs:
        return None
    vague = {"restart-loop", "health", "exit", "dependency"}
    hit = next((c for c in CASES if re.search(c[1], error, re.I)), None)
    proof = error
    if logs and (hit is None or hit[0] in vague):
        for c in CASES:
            m = None if c[0] in vague - {"dependency"} or c[0] == "interrupted" else re.search(rf"^.*(?:{c[1]}).*$", logs, re.I | re.M)
            if m:
                hit, proof = c, m[0].strip()
                break
    if not hit:
        return {"code": "unknown", "title": "Cause non reconnue", "why": "NEXUS ne reconnaît pas ce message. Le journal complet reste la meilleure information.", "fixes": ["Lisez le journal de l'opération.", "Posez la question à l'assistant en joignant les journaux du conteneur."], "proof": error[:300]}
    return {"code": hit[0], "title": hit[2], "why": hit[3], "fixes": hit[4], "proof": proof[:300]}


def container(d: dict, logs: str) -> dict | None:
    """Diagnostic d'un conteneur déjà installé."""
    if d["state"] == "running" and d["health"] in (None, "healthy") and d["restart_count"] < 3:
        return None
    err = "OOMKilled" if d["oom_killed"] else f"redémarre en boucle ({d['restart_count']} redémarrages)" if d["restart_count"] >= 3 else "unhealthy" if d["health"] == "unhealthy" else f"arrêté avec le code {d['exit_code']}" if d["exit_code"] else ""
    return explain(f"{d['error']} {err}".strip(), logs[-6000:]) if err or d["error"] else None
