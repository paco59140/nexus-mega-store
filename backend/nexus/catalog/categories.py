"""Catégories du magasin et classement automatique par mots-clés."""
import re

CATEGORIES = [
    ("ai", "Intelligence artificielle", "Artificial intelligence", r"\b(ai|llm|llms|gpt|chatgpt|openai|ollama|machine.?learning|artificial|rag|localai|chatbot|inference|langchain|flowise|人工智能)\b"),
    ("agents", "Agents autonomes", "Autonomous agents", r"\b(ai.agents?|agents? (framework|platform|orchestrat)|agentic|autonomous agent|mcp)\b"),
    ("image", "Génération d'images", "Image generation", r"\b(stable.?diffusion|comfyui|image generat\w*|text.to.image|automatic1111|invokeai|fooocus)\b"),
    ("video", "Génération vidéo", "Video generation", r"\b(video generat\w*|text.to.video)\b"),
    ("audio", "Audio et voix", "Audio and voice", r"\b(text.to.speech|speech.to.text|tts|stt|whisper|voice (clon|assist|synth)\w*|transcri\w+|speech)\b"),
    ("automation", "Automatisation", "Automation", r"\b(automation|workflows?|n8n|node-?red|low.?code|no.?code|scheduler|cron)\b"),
    ("games", "Jeux", "Games", r"\b(games?|gaming|minecraft|valheim|terraria|steam|palworld|factorio|rust server|retro|emulat\w+|arcade)\b"),
    ("print3d", "Impression 3D", "3D printing", r"\b(3d.?print\w*|octoprint|klipper|mainsail|fluidd|spoolman|manyfold|filament|slicer|stl)\b"),
    ("smarthome", "Domotique", "Smart home", r"\b(home.?automation|smart.?home|home.?assistant|zigbee|z-?wave|mqtt|iot|homekit|esphome|homebridge|matter)\b"),
    ("backup", "Sauvegardes", "Backup", r"\b(backups?|restic|borg|duplicati|kopia|snapshots?)\b"),
    ("security", "Cybersécurité", "Cybersecurity", r"\b(security|password|vault|auth(entication|entik|elia)?|sso|2fa|totp|firewall|crowdsec|siem|identity|secrets?|bitwarden|encrypt\w*|oidc)\b"),
    ("network", "Réseau", "Network", r"\b(network(ing)?|dns|vpn|wireguard|proxy|proxies|ad.?block\w*|dhcp|tunnel|ddns|tailscale|openvpn|load.?balanc\w*|router)\b"),
    ("database", "Bases de données", "Databases", r"\b(databases?|sql|nosql|postgres\w*|mysql|mariadb|mongodb|redis|vector (db|database|store)|dbms|sqlite)\b"),
    ("monitoring", "Supervision", "Monitoring", r"\b(monitor\w*|metrics|uptime|observability|logs?|logging|status page|alerting|grafana|prometheus|speedtest|analytics)\b"),
    ("docker", "Outils Docker", "Docker tools", r"\b(docker|containers?|portainer|dozzle|watchtower|kubernetes|registry)\b"),
    ("multimedia", "Multimédia", "Multimedia", r"\b(media|movies?|tv|series|music|photos?|photography|video|stream\w*|torrents?|usenet|downloaders?|downloads?|podcasts?|audiobooks?|books?|ebooks?|comics?|manga|iptv|gallery|plex|jellyfin|subtitles|indexers?|audio|image)\b"),
    ("cloud", "Cloud personnel", "Personal cloud", r"\b(file.?(shar|sync|manag|brows)\w*|files?|cloud|storage|sync\w*|s3|nextcloud|ftp|webdav|nas)\b"),
    ("communication", "Communication", "Communication", r"\b(chat|messag\w+|e?mail|smtp|video.?conferenc\w*|communication|forum|matrix|irc|social|discord|telegram|notifications?|newsletter|community)\b"),
    ("education", "Éducation", "Education", r"\b(education|learning|school|course|lms|moodle|flashcards?|quiz|language learning)\b"),
    ("finance", "Finance personnelle", "Personal finance", r"\b(financ\w+|budget\w*|accounting|invoic\w+|expenses?|money|crypto|bitcoin|billing|subscription tracker|wallet)\b"),
    ("search", "Recherche", "Search", r"\b(search.?engine|meta.?search|searxng|full.?text|crawler|elasticsearch|meilisearch|typesense|search)\b"),
    ("development", "Développement", "Development", r"\b(develop\w*|git|code|ide|ci.?cd|api|devops|programming|repository|sdk|backend|testing|web.?server|cms|website|blog\w*)\b"),
    ("sysadmin", "Administration système", "System administration", r"\b(admin\w*|system|server management|remote desktop|terminal|ssh|desktop|dashboard|inventory|itsm|utilit\w+|os|browser)\b"),
    ("productivity", "Productivité", "Productivity", r"\b(productivity|notes?|wiki|documents?|office|tasks?|to.?do|project management|kanban|calendar|bookmarks?|recipes?|crm|erp|pdf|knowledge|rss|reader|tools?|business|forms?|surveys?|e-?commerce|time.?track\w*|pastebin|link|food|travel|health|fitness)\b"),
    ("nexus", "Applications NEXUS", "NEXUS applications", None),
    ("other", "Autres applications", "Other applications", None),
]
_RX = [(cid, re.compile(rx, re.I)) for cid, _, _, rx in CATEGORIES if rx]


def classify(tags: list[str], name: str, description: str) -> str:
    """Les étiquettes de la source pèsent plus que la description."""
    score: dict[str, float] = {}
    t, d = " | ".join(tags).replace("-", " ").replace("_", " "), description[:500]
    for i, (cid, rx) in enumerate(_RX):
        s = 3 * len(set(m.group().lower() for m in rx.finditer(t))) + 2 * bool(rx.search(name)) + 1.0 * min(3, len(set(m.group().lower() for m in rx.finditer(d))))
        if s:
            score[cid] = s - i * 0.01
    return max(score, key=score.get) if score else "other"
