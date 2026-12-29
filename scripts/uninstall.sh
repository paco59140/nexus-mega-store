#!/bin/sh
# Retire NEXUS sans supprimer aucune donnée. Les applications installées continuent de tourner.
# Option : --images (retire aussi les images de NEXUS)
. "$(dirname "$0")/lib.sh"
need_docker
say "Seront retirés : les conteneurs nexus-frontend, nexus-backend, nexus-docker-agent et leurs deux réseaux."
say "Seront conservés : $ROOT/data, $(val NEXUS_APPS_ROOT), tous les volumes et ces applications :"
docker ps -a --filter label=com.nexus.managed --format '  {{.Names}} ({{.Status}})'
ask "Continuer ?" || { say "Abandon, rien n'a été modifié."; exit 0; }
docker compose down
if [ "${1:-}" = --images ]; then docker image ls -q 'nexus-mega-store/*' | sort -u | xargs -r docker image rm -f; fi
say "NEXUS est retiré. Pour tout effacer, supprimez vous-même les dossiers ci-dessus après vérification."
