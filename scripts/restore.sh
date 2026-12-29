#!/bin/sh
# Restaure une sauvegarde créée par backup.sh. Usage : restore.sh <dossier> [--oui] [--programme]
# --programme : remet aussi le programme et les images de cette sauvegarde (retour à une version précédente).
# En cas d'échec, la base présente avant la restauration est remise et le code de sortie est différent de zéro.
. "$(dirname "$0")/lib.sh"
D=; YES=0; PROG=0
for a in "$@"; do case "$a" in --oui) YES=1 ;; --programme) PROG=1 ;; -*) die "option inconnue : $a" ;; *) D=$a ;; esac; done
need_docker; [ -f "$D/SHA256SUMS" ] || die "usage : restore.sh <dossier de sauvegarde> [--oui] [--programme]"
( cd "$D" && sum -c --quiet SHA256SUMS ) || die "empreintes incorrectes : cette sauvegarde est altérée, rien n'a été modifié."
[ -s "$D/nexus.db" ] || die "base absente de la sauvegarde."
if [ $PROG = 1 ]; then
  [ -f "$D/programme.tar.gz" ] && [ -f "$D/images" ] || die "cette sauvegarde ne contient pas le programme, rien n'a été modifié."
  while read -r s id name; do docker image inspect "$id" >/dev/null 2>&1 || die "l'image $name de cette sauvegarde n'est plus sur le serveur. Chargez son archive (docker load), puis recommencez. Rien n'a été modifié."; done < "$D/images"
fi
[ "$(free_kb "$ROOT")" -gt $(( $(du -k "$D/nexus.db" | awk '{print $1}') + 50000 )) ] || die "espace disque insuffisant, rien n'a été modifié."
say "NEXUS sera arrêté quelques secondes. La base actuelle sera conservée. Vos applications continuent de tourner."
[ "$YES" = 1 ] || ask "Restaurer $D ?" || { say "Abandon, rien n'a été modifié."; exit 0; }
N=data/nexus/nexus.db; T=$N.a-restaurer; S=$(date +%Y%m%d-%H%M%S)-$$; OLD=data/nexus/nexus-avant-restauration-$S.db
# La copie est faite et comparée avant de toucher à la base en service.
cp "$D/nexus.db" "$T" && cmp -s "$D/nexus.db" "$T" || { rm -f "$T"; die "la copie de la base a échoué, rien n'a été modifié."; }
[ "$(id -u)" != 0 ] || chown "$(val NEXUS_UID):$(val NEXUS_GID)" "$T"
chmod 600 "$T"
STEP=0
undo() {
  R=$?; trap - EXIT; rm -f "$T"
  [ $STEP != 0 ] || exit $R
  if [ $STEP = 2 ]; then say "RESTAURATION ÉCHOUÉE après le remplacement du programme. Base précédente : $OLD. Sauvegarde intacte : $D"; exit 1; fi
  say "Échec : la base présente avant la restauration est remise."
  docker compose stop backend || true
  if [ -f "$OLD" ]; then
    rm -f "$N-wal" "$N-shm"; mv "$N" "data/nexus/nexus-restauration-ratee-$S.db" 2>/dev/null || true
    mv "$OLD" "$N"; for x in -wal -shm; do [ ! -f "$OLD$x" ] || mv "$OLD$x" "$N$x"; done
  fi
  docker compose up -d --no-build || true
  say "RESTAURATION ÉCHOUÉE. Sauvegarde intacte : $D"; exit 1
}
trap undo EXIT
docker compose stop backend
STEP=1
[ ! -f "$N" ] || mv "$N" "$OLD"
for x in -wal -shm; do [ ! -f "$N$x" ] || mv "$N$x" "$OLD$x"; done
mv "$T" "$N"
if [ $PROG = 1 ]; then
  STEP=2
  tar -xzf "$D/programme.tar.gz" -C "$ROOT"
  # HTTPS n'existait pas avant la V1.2.0 : sans son fichier, ni la restauration ni Docker Compose ne fonctionneraient.
  if val COMPOSE_FILE | grep -q deployment/https && ! grep -q nexus.inc "$ROOT/frontend/nginx.conf"; then
    grep -v '^COMPOSE_FILE=' .env > .env.tmp; cat .env.tmp > .env; rm -f .env.tmp
    say "HTTPS est désactivé : cette version ne le propose pas. NEXUS répond en HTTP."
  fi
  while read -r s id name; do docker tag "$id" "$name"; done < "$D/images"
  docker compose up -d --no-build --force-recreate
else
  docker compose up -d --no-build
fi
sh scripts/verify.sh
if [ $PROG = 1 ]; then while read -r s id name; do [ "$(docker inspect -f '{{.Image}}' "nexus-$s")" = "$id" ] || die "nexus-$s n'utilise pas l'image de la sauvegarde."; done < "$D/images"; fi
trap - EXIT
say "Restauration vérifiée. L'ancien .env est dans $D/env ; il n'a pas été remplacé."
