# NEXUS MEGA STORE V1.2.3 — UNIVERSAL DOCKER EDITOR
*English version: [README.en.md](README.en.md)*

Magasin d'applications Docker auto-hébergé : catalogues publics réunis en un seul, installations guidées, modification complète de la configuration Docker après installation, sauvegardes chiffrées, mises à jour avec retour arrière, assistant et surveillance. Interface en français et en anglais, sur ordinateur, tablette et téléphone.

> **État : version candidate.** Essayée avec un vrai Docker sous Debian 13 (AMD64). Les images ARM64 ont seulement démarré sous émulation. Licence : **AGPL-3.0** (voir `LICENSE`).

## Installer
Il faut Linux, Docker 24 et Docker Compose 2.17 au minimum, 5 Go libres.

    sh scripts/install.sh --verifier   # contrôles seulement, ne modifie rien
    sh scripts/install.sh --guide --telecharger   # pose trois questions, télécharge les images, puis installe
    sh scripts/https.sh --activer      # facultatif : HTTPS avec une autorité locale
    sudo sh scripts/gardien.sh         # facultatif, UGREEN : règles de pare-feu, après confirmation

Guide : `docs/INSTALLATION.md`. Mise à jour depuis la V1.2.2 : `docs/MISE_A_JOUR.md`. Retrait : `sh scripts/uninstall.sh` (vos applications et vos données restent).

![Catalogue](docs/catalogue.png)

## Architecture
    navigateur -> frontend (nginx, port 13400) -> backend (FastAPI, SQLite) -> docker-agent -> Docker
                                                                                   |
                                          gardien (service du serveur) <- demande de règles (fichier)
Seul `docker-agent` voit le socket Docker, ce qui équivaut à un accès administrateur du serveur. Il n'a pas de port publié et applique sa propre politique, même si le backend est compromis. Gardez NEXUS sur un réseau privé.

| Dossier | Contenu |
|---|---|
| `frontend/` | Interface React et TypeScript |
| `backend/` | API, catalogue, installation, sauvegarde, mise à jour, surveillance, assistant |
| `docker-agent/` | Seul accès à Docker, politique de sécurité, registre de propriété |
| `deployment/` | Gardien du pare-feu, HTTPS, entrées préparées pour les magasins publics |
| `scripts/` | Installation, vérification, diagnostic, sauvegarde, restauration, mise à jour, retrait, livraison |
| `tests/` | Tests avec un Docker simulé |

## Connexions vers Internet
NEXUS n'envoie aucune statistique d'utilisation. Il contacte les catalogues activés, les registres d'images, et ce que vous configurez vous-même (Ollama, notifications, destination de sauvegarde). Chaque source se désactive dans **Sources**, et la page **Aide** en donne la liste.

## Développer
    uv venv --python 3.12 .venv && uv pip install -r backend/requirements.txt -r backend/requirements-dev.txt
    .venv/bin/python -m pytest tests
    cd frontend && npm ci && npm run build && npm test && npm run e2e

Voir `CONTRIBUTING.md` et `SECURITY.md`.
