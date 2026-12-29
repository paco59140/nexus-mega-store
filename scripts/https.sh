#!/bin/sh
# HTTPS pour l'interface de NEXUS, sans ouvrir de port sur votre box ni toucher à un autre service.
# --activer [--noms=nas.local,…]            autorité locale créée ici, puis certificat d'un an
# --activer --cert=fichier.pem --cle=fichier.pem   votre propre certificat (chaîne complète)
# --renouveler    nouveau certificat, même autorité       --desactiver    retour à HTTP seul, fichiers conservés
# --etat          lecture seule
. "$(dirname "$0")/lib.sh"
MODE=; NAMES=; CERT=; KEY=
for a in "$@"; do case "$a" in
  --activer|--renouveler|--desactiver|--etat) MODE=${a#--} ;; --noms=*) NAMES=${a#--noms=} ;; --cert=*) CERT=${a#--cert=} ;; --cle=*) KEY=${a#--cle=} ;; *) die "option inconnue : $a" ;;
esac; done
need_docker; [ -f .env ] || die "NEXUS n'est pas installé ici."
OVER=deployment/https/compose.yml; IP=$(val NEXUS_BIND_IP); PORT=$(val NEXUS_HTTPS_PORT || true); PORT=${PORT:-13443}
active() { val COMPOSE_FILE | grep -q "$OVER"; }
if [ "$MODE" = etat ]; then active && say "HTTPS actif : https://$IP:$PORT" || say "HTTPS inactif."; exit 0; fi
[ -n "$MODE" ] || die "précisez --activer, --renouveler, --desactiver ou --etat."
[ "$(id -u)" = 0 ] || die "ce script doit être lancé avec sudo : il protège la clé du certificat."
set_env() { cp .env .env.avant-https; { grep -v "^$1=" .env || true; [ -z "$2" ] || printf '%s=%s\n' "$1" "$2"; } > .env.tmp; cat .env.tmp > .env; rm -f .env.tmp; }
undo() { cat .env.avant-https > .env; docker compose up -d --no-build frontend >/dev/null 2>&1 || true; die "$1 Réglages précédents rétablis."; }
if [ "$MODE" = desactiver ]; then
  active || die "HTTPS n'est pas actif."
  set_env COMPOSE_FILE ""; docker compose up -d --no-build frontend || undo "l'interface n'a pas redémarré."
  mkdir -p data/nexus/https; mv -f data/nexus/https/cert.pem data/nexus/https/cert.pem.inactif 2>/dev/null || true
  say "HTTPS désactivé. Les certificats restent dans data/https et data/https-ca."; exit 0
fi
[ "$MODE" = activer ] || active || die "HTTPS n'est pas actif : utilisez --activer."
[ -z "$CERT$KEY" ] || { [ -f "$CERT" ] && [ -f "$KEY" ]; } || die "certificat ou clé introuvable."
if ! active; then
  HEX=$(printf '%04X' "$PORT")
  if cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | awk '$4=="0A" {print $2}' | grep -qi ":$HEX\$" || docker ps -a --format '{{.Ports}}' | grep -q ":$PORT->"; then die "le port $PORT est déjà utilisé. Changez NEXUS_HTTPS_PORT dans .env."; fi
fi
umask 077; mkdir -p data/https data/https-ca data/nexus/https; umask 022
chmod 755 data/https; chmod 700 data/https-ca; chmod 755 data/nexus/https; chown "$(val NEXUS_UID):$(val NEXUS_GID)" data/nexus/https
[ -n "$NAMES" ] || NAMES=$(cat data/https/noms 2>/dev/null || true)
ALL="$IP,$(val NEXUS_ALLOWED_HOSTS || true),$NAMES"
IMG=$(docker inspect -f '{{.Config.Image}}' nexus-backend 2>/dev/null) || die "NEXUS n'est pas démarré."
gen() { docker run --rm --network none --read-only --user 0:0 --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges:true \
  -v "$ROOT/data/https:/https" -v "$ROOT/data/https-ca:/ca" -v "$ROOT/data/nexus/https:/public" "$@"; }
mkdir -p data/https-avant; chmod 700 data/https-avant; cp -p data/https/*.pem data/https-avant/ 2>/dev/null || true
if [ -n "$CERT" ]; then
  gen -v "$(cd "$(dirname "$CERT")" && pwd)/$(basename "$CERT"):/source/cert.pem:ro" -v "$(cd "$(dirname "$KEY")" && pwd)/$(basename "$KEY"):/source/key.pem:ro" "$IMG" python -m nexus.tls custom || die "certificat refusé, rien n'a changé."
elif [ "$MODE" = renouveler ] && [ ! -f data/nexus/https/ca.pem ]; then die "vous utilisez votre propre certificat : relancez avec --activer --cert= --cle=."
else gen "$IMG" python -m nexus.tls local "$ALL" || die "certificat non créé, rien n'a changé."; fi
printf '%s' "$NAMES" > data/https/noms
# Les noms demandés sont aussi acceptés par NEXUS (protection contre le détournement de nom).
H=$(printf '%s,%s' "$(val NEXUS_ALLOWED_HOSTS || true)" "$NAMES" | tr ',' '\n' | sed '/^$/d' | sort -u | paste -sd, -)
set_env NEXUS_ALLOWED_HOSTS "$H"; cp .env.avant-https .env.origine; set_env COMPOSE_FILE "docker-compose.yml:$OVER"; mv .env.origine .env.avant-https; chmod 600 .env.avant-https
docker compose up -d --no-build || undo "NEXUS n'a pas redémarré."
docker restart nexus-frontend >/dev/null
i=0; until docker exec nexus-frontend wget -q -T 4 --no-check-certificate -O /dev/null https://127.0.0.1:8443/index.html 2>/dev/null; do i=$((i+1)); [ $i -lt 20 ] || undo "l'interface ne répond pas en HTTPS."; sleep 2; done
rm -f .env.avant-https
say "HTTPS actif : https://$IP:$PORT"
[ ! -f data/nexus/https/ca.pem ] || say "Pour supprimer l'avertissement du navigateur, installez data/nexus/https/ca.pem sur vos appareils (page Aide de NEXUS)."
