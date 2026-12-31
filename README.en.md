# NEXUS MEGA STORE V1.2.3 — UNIVERSAL DOCKER EDITOR
*Version française : [README.md](README.md)*

Self-hosted Docker app store: public catalogues merged into one, guided installs, full editing of the Docker configuration after installation, encrypted backups, updates with rollback, an assistant and monitoring. French and English interface, on desktop, tablet and phone.

> **Status: release candidate.** Tested with a real Docker on Debian 13 (AMD64). ARM64 images were only started under emulation. Licence: **AGPL-3.0** (see `LICENSE`).

## Install
Linux, Docker 24+ and Docker Compose 2.17+, 5 GB of free space.

    sh scripts/install.sh --verifier   # checks only, changes nothing
    sh scripts/install.sh --guide --telecharger   # asks three questions, pulls the images, then installs
    sh scripts/https.sh --activer      # optional: HTTPS with a local authority
    sudo sh scripts/gardien.sh         # optional, UGREEN: firewall rules, after confirmation

Script messages are in French. Then open `http://SERVER:13400` and enter the setup code shown by the installer. Remove with `sh scripts/uninstall.sh`: your apps and data stay.

## Security
Only `docker-agent` has the Docker socket, which is equivalent to root on the host. It has no published port and enforces its own policy even if the backend is compromised. Keep NEXUS on a private network. See `SECURITY.md`.

## Outgoing connections
No telemetry. NEXUS contacts the enabled catalogues, image registries, and what you configure yourself (Ollama, notifications, backup destination). Every source can be disabled in **Sources**.
