#!/bin/sh
# Vérifie une installation de NEXUS. Lecture seule.
. "$(dirname "$0")/lib.sh"
need_docker; BAD=0
ok() { say "  OK     $1"; }; ko() { say "  ÉCHEC  $1"; BAD=1; }
for n in nexus-docker-agent nexus-backend nexus-frontend; do
  i=0; s=absent
  while [ $i -lt 45 ]; do s=$(docker inspect -f '{{.State.Health.Status}}' $n 2>/dev/null || echo absent); [ "$s" = starting ] || break; i=$((i+1)); sleep 2; done
  if [ "$s" = healthy ]; then ok "$n en bonne santé"; else ko "$n : $s (docker logs $n)"; fi
done
for n in nexus-frontend nexus-backend; do
  if docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' $n 2>/dev/null | grep -q docker.sock; then ko "$n a accès au socket Docker"; else ok "$n n'a pas accès au socket Docker"; fi
done
[ -z "$(docker port nexus-backend 2>/dev/null)$(docker port nexus-docker-agent 2>/dev/null)" ] && ok "seule l'interface publie un port" || ko "un service interne publie un port"
[ "$(docker inspect -f '{{.Config.User}}' nexus-backend 2>/dev/null | cut -d: -f1)" != 0 ] && ok "le backend ne tourne pas en root" || ko "le backend tourne en root"
U="http://$(val NEXUS_BIND_IP):$(val NEXUS_PORT)/api/health"
if docker exec nexus-frontend wget -q -T 5 -O - http://127.0.0.1:8080/api/health >/dev/null 2>&1; then ok "l'interface joint le backend"; else ko "l'interface ne joint pas le backend"; fi
if command -v curl >/dev/null 2>&1; then curl -fsS -m 5 "$U" >/dev/null 2>&1 && ok "réponse sur $U" || ko "aucune réponse sur $U"; fi
if docker exec nexus-backend python -c "import urllib.request as u;u.urlopen('https://registry-1.docker.io/v2/',timeout=6)" 2>&1 | grep -q 401; then ok "accès à Internet depuis le backend"; else ko "pas d'accès à Internet depuis le backend (sur UGREEN, voir scripts/ugreen-regles.sh)"; fi
[ $BAD = 0 ] && say "Installation vérifiée." || { say "Des contrôles ont échoué."; exit 1; }
