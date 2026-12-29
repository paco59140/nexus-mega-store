# Fonctions communes. Fichier inclus par les autres scripts, à ne pas lancer seul.
set -eu
SCRIPT=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")
cd "${NEXUS_RACINE:-$(dirname "$0")/..}"
ROOT=$(pwd)
say() { printf '%s\n' "$*"; }
die() { printf 'ERREUR : %s\n' "$*" >&2; exit 1; }
ask() { printf '%s [oui/non] ' "$1"; read -r r || r=non; [ "$r" = oui ]; }
val() { [ -f .env ] && sed -n "s/^$1=//p" .env | tail -n 1; }
need_docker() {
  command -v docker >/dev/null 2>&1 || die "Docker est introuvable. NEXUS n'installe jamais Docker lui-même."
  docker info >/dev/null 2>&1 || die "Docker ne répond pas, ou cet utilisateur n'y a pas accès."
  docker compose version >/dev/null 2>&1 || die "Le module Docker Compose est absent."
}
sum() { sha256sum "$@"; }
free_kb() { df -Pk "$1" | awk 'NR==2 {print $4}'; }
version() { docker exec nexus-frontend wget -q -T 5 -O - http://127.0.0.1:8080/api/health 2>/dev/null | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p'; }
# Dossier des copies de sauvegarde. Un dossier déjà rempli garde son propriétaire.
copies() {
  C=$(val NEXUS_COPIES_DIR || true); C=${C:-$ROOT/data/copies}
  mkdir -p "$C" || return 1
  if [ "$(id -u)" = 0 ] && [ -z "$(ls -A "$C")" ]; then chown "$(val NEXUS_UID):$(val NEXUS_GID)" "$C" && chmod 700 "$C"; fi
}
