#!/bin/sh
# Installe NEXUS MEGA STORE. Ne touche ni aux conteneurs existants, ni au pare-feu, ni à Docker.
# Options : --oui (sans question), --verifier (contrôles seulement, aucune modification),
# --images=fichier.tar.gz (images déjà construites : aucun téléchargement pendant l'installation)
# --telecharger (images publiées, depuis NEXUS_IMAGES), --guide (pose les questions utiles, puis installe)
. "$(dirname "$0")/lib.sh"
YES=0; CHECK=0; IMAGES=; PULL=0; GUIDE=0
for a in "$@"; do case "$a" in --oui) YES=1 ;; --verifier) CHECK=1 ;; --images=*) IMAGES=${a#--images=} ;; --telecharger) PULL=1 ;; --guide) GUIDE=1 ;; *) die "option inconnue : $a" ;; esac; done
need_docker
def() { printf '%s [%s] : ' "$1" "$2" >&2; read -r r || r=; printf '%s' "${r:-$2}"; }
new() { grep -v "^$1=" .env > .env.tmp || true; printf '%s=%s\n' "$1" "$2" >> .env.tmp; cat .env.tmp > .env; rm -f .env.tmp; }
if [ "$GUIDE" = 1 ] && [ "$CHECK" = 0 ]; then
  [ ! -f .env ] || die "NEXUS est déjà réglé ici : modifiez .env, puis lancez scripts/install.sh sans --guide."
  P=$(def "Port de l'interface" 13400); A=$(def "Dossier des applications (chemin complet)" "$ROOT/apps"); C=$(def "Dossier des copies de sauvegarde, si possible sur un autre disque" "$ROOT/data/copies")
  case "$P" in *[!0-9]*|"") die "port refusé : $P" ;; esac
  for x in "$A" "$C"; do case "$x" in /*) ;; *) die "un chemin complet commence par / : $x" ;; esac; done
  ( umask 077; cp .env.example .env ); new NEXUS_PORT "$P"; new NEXUS_APPS_ROOT "$A"; new NEXUS_COPIES_DIR "$C"
  # Connecté directement en root, sans sudo : NEXUS tourne quand même sous un compte ordinaire.
  if [ "${SUDO_UID:-$(id -u)}" = 0 ]; then new NEXUS_UID 1000; new NEXUS_GID 1000; say "Vous êtes root : NEXUS tournera sous le compte 1000."; fi
fi
[ -z "$IMAGES" ] || [ -f "$IMAGES" ] || die "fichier d'images introuvable : $IMAGES"

DV=$(docker version --format '{{.Server.Version}}' | cut -d. -f1); [ "${DV:-0}" -ge 24 ] 2>/dev/null || die "Docker 24 ou plus récent est nécessaire."
CV=$(docker compose version --short | sed 's/^v//' | awk -F. '{print $1*1000+$2}'); [ "${CV:-0}" -ge 2017 ] || die "Docker Compose 2.17 ou plus récent est nécessaire."
case "$(uname -m)" in x86_64|aarch64) ;; *) die "architecture non prise en charge : $(uname -m)" ;; esac
PORT=$(val NEXUS_PORT || true); PORT=${PORT:-13400}
IP=$(val NEXUS_HOST_IP || true)
[ -n "$IP" ] || IP=$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)
[ -n "$IP" ] || die "adresse locale introuvable. Copiez .env.example vers .env et renseignez NEXUS_HOST_IP."
APPS=$(val NEXUS_APPS_ROOT || true); APPS=${APPS:-$ROOT/apps}
U=$(val NEXUS_UID || true); U=${U:-${SUDO_UID:-$(id -u)}}; G=$(val NEXUS_GID || true); G=${G:-${SUDO_GID:-$(id -g)}}
[ "$U" != 0 ] || die "le backend ne doit pas tourner en root. Lancez ce script avec votre utilisateur, ou renseignez NEXUS_UID et NEXUS_GID dans .env."
FREE=$(df -Pk "$ROOT" | awk 'NR==2 {print int($4/1048576)}')
[ "$FREE" -ge 5 ] || die "moins de 5 Go libres sur ce volume."

MINE=$(docker ps -aq --filter label=com.docker.compose.project=nexus-mega-store | wc -l | tr -d ' ')
if [ "$MINE" = 0 ]; then
  for n in nexus-frontend nexus-backend nexus-docker-agent; do
    [ -z "$(docker ps -aq --filter "name=^/$n\$")" ] || die "un conteneur nommé $n existe déjà et n'appartient pas à cette installation."
  done
  HEX=$(printf '%04X' "$PORT")
  if cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | awk '$4=="0A" {print $2}' | grep -qi ":$HEX\$"; then die "le port $PORT est déjà utilisé. Changez NEXUS_PORT dans .env."; fi
  if docker ps -a --format '{{.Names}} {{.Ports}}' | grep -q ":$PORT->"; then die "le port $PORT est réservé par un autre conteneur."; fi
fi

# Chevauchement des sous-réseaux avec les réseaux Docker et les routes du serveur.
EDGE=$(val NEXUS_EDGE_SUBNET || true); AGENT=$(val NEXUS_AGENT_SUBNET || true); POOL=$(val NEXUS_SUBNET_POOL || true)
EXIST=$( { docker network ls -q | xargs docker network inspect --format '{{if not (index .Labels "com.nexus.managed")}}{{if not (index .Labels "com.nexus.core")}}{{range .IPAM.Config}}{{.Subnet}} {{end}}{{end}}{{end}}'; ip -4 route show 2>/dev/null | awk '$1 ~ /\// && $0 !~ / dev (br-|docker)/ {print $1}'; } | tr ' ' '\n' | grep '\.' | sort -u)
clash=$(printf '%s\n' "$EXIST" | awk -v L="${EDGE:-10.212.250.0/28} ${AGENT:-10.212.250.16/28} ${POOL:-10.213.0.0/16}" '
  function n(a, p) { split(a, p, "."); return ((p[1]*256+p[2])*256+p[3])*256+p[4] }
  function lo(c, q) { split(c, q, "/"); return int(n(q[1]) / 2^(32-q[2])) * 2^(32-q[2]) }
  function hi(c, q) { split(c, q, "/"); return lo(c) + 2^(32-q[2]) - 1 }
  BEGIN { k = split(L, W, " ") }
  NF { for (i = 1; i <= k; i++) if (lo($1) <= hi(W[i]) && lo(W[i]) <= hi($1)) print W[i] " et " $1 }')
[ -z "$clash" ] || die "sous-réseaux en conflit : $clash. Changez-les dans .env."

say "Contrôles réussis."
say "  Interface      : http://$IP:$PORT"
say "  Programme      : $ROOT"
say "  Applications   : $APPS"
say "  Propriétaire   : $U:$G"
say "  Espace libre   : $FREE Go"
say "  Autres conteneurs du serveur : $(( $(docker ps -q | wc -l) - $(docker ps -q --filter label=com.docker.compose.project=nexus-mega-store | wc -l) )) actifs, aucun ne sera modifié."
[ "$CHECK" = 0 ] || { say "Vérification seule : rien n'a été modifié."; exit 0; }
[ "$YES" = 1 ] || ask "Construire et démarrer NEXUS ?" || { say "Abandon, rien n'a été modifié."; exit 0; }

if [ ! -f .env ]; then umask 077; cp .env.example .env; fi
chmod 600 .env
put() { grep -q "^$1=." .env || { sed "/^$1=/d" .env > .env.tmp; printf '%s=%s\n' "$1" "$2" >> .env.tmp; cat .env.tmp > .env; rm -f .env.tmp; }; }
put NEXUS_BIND_IP "$IP"; put NEXUS_HOST_IP "$IP"; put NEXUS_APPS_ROOT "$APPS"; put NEXUS_UID "$U"; put NEXUS_GID "$G"
put NEXUS_AGENT_TOKEN "$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
umask 022
mkdir -p data/nexus data/agent data/gardien "$APPS"
[ "$(id -u)" != 0 ] || chown "$U:$G" data/nexus .env
chmod 700 data/nexus
copies || die "le dossier des copies n'a pas pu être créé."
if [ -n "$IMAGES" ]; then docker load -i "$IMAGES"; docker compose up -d --no-build; elif [ "$PULL" = 1 ]; then [ -n "$(val NEXUS_IMAGES)" ] || die "renseignez NEXUS_IMAGES dans .env."; docker compose pull; docker compose up -d --no-build
else docker compose build; docker compose up -d; fi
# Le code reste affiché même si un contrôle échoue, par exemple à cause du pare-feu UGREEN.
R=0; sh scripts/verify.sh || R=1
if [ -f data/nexus/setup-code ]; then
  say ""; say "Ouvrez http://$IP:$PORT et créez l'administrateur avec ce code :"; cat data/nexus/setup-code; say ""
fi
exit $R
