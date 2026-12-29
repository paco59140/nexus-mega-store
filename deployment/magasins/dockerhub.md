# NEXUS MEGA STORE
Self-hosted Docker app store: public catalogues merged into one, guided installs, encrypted backups, updates with rollback. French and English interface.

**Do not run a single image alone.** Use the project's `docker-compose.yml` and `scripts/install.sh`.

| Image | Role |
|---|---|
| `frontend` | web interface (nginx, not root) |
| `backend` | API and catalogue, no access to Docker |
| `docker-agent` | the only component with the Docker socket, no published port |

- Architectures: `linux/amd64`, `linux/arm64` (ARM64 images were built and started under emulation, not tested on real ARM64 hardware).
- Needs Docker 24+, Compose 2.17+, 2 GiB of memory.
- **The Docker socket gives root-equivalent access to the host.** Read SECURITY.md first and keep NEXUS on a private network.
- No telemetry.

- Source code: https://github.com/paco59140/nexus-mega-store (AGPL-3.0)
- Status: release candidate.
