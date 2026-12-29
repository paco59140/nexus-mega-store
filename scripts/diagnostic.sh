#!/bin/sh
# Rapport de diagnostic en lecture seule. Les secrets de .env ne sont jamais affichés.
. "$(dirname "$0")/lib.sh"
need_docker
say "== Système"; uname -srm; [ -r /etc/os-release ] && sed -n 's/^PRETTY_NAME=//p' /etc/os-release
say "== Docker"; docker version --format 'Moteur {{.Server.Version}}, API {{.Server.APIVersion}}'; docker compose version
say "== Ressources"; free -h 2>/dev/null || true; df -h "$ROOT"
say "== Réglages"; [ -f .env ] && grep -v '^#' .env | grep '=' | sed 's/^\(NEXUS_AGENT_TOKEN\)=.*/\1=(masqué)/' || say "pas de fichier .env"
say "== Conteneurs NEXUS"; docker ps -a --filter label=com.nexus.core --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
say "== Applications gérées"; docker ps -a --filter label=com.nexus.managed --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
say "== Réseaux"; docker network ls -q | xargs docker network inspect --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}}{{end}}'
say "== Consommation"; docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}' $(docker ps -q --filter label=com.nexus.core) 2>/dev/null || true
for n in nexus-docker-agent nexus-backend nexus-frontend; do say "== Journal $n (30 dernières lignes)"; docker logs --tail 30 $n 2>&1 || true; done
