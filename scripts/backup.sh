#!/bin/sh
# Sauvegarde NEXUS lui-même : base, réglages, registre des applications, programme et images.
# Les données des applications se sauvegardent dans l'interface. Usage : backup.sh [dossier de destination]
# La dernière ligne affichée est le dossier créé. Un code d'erreur signifie qu'aucune sauvegarde valable n'existe.
# data/nexus/secret.key n'est PAS copié : sans cette clé, les secrets de la base sont illisibles. Gardez-la à part.
. "$(dirname "$0")/lib.sh"
need_docker; umask 077
DEST=${1:-$ROOT/sauvegardes-nexus}; mkdir -p "$DEST"
D=$(mktemp -d "$DEST/nexus-$(date +%Y%m%d-%H%M%S)-XXXX") || die "impossible de créer le dossier de sauvegarde."
X=export-$(basename "$D").db; DONE=0
trap 'rm -f "data/nexus/$X"; [ $DONE = 1 ] || mv "$D" "$D.incomplete" 2>/dev/null || true' EXIT
SIZE=$(du -k data/nexus/nexus.db | awk '{print $1}')
[ "$(free_kb "$DEST")" -gt $((SIZE * 3 + 300000)) ] || die "espace disque insuffisant pour la sauvegarde."
docker exec nexus-backend python -c "
import sqlite3
s=sqlite3.connect('/data/nexus.db'); d=sqlite3.connect('/data/$X'); s.backup(d); d.close()
c=sqlite3.connect('/data/$X'); assert c.execute('pragma integrity_check').fetchone()[0]=='ok'" || die "la base n'a pas pu être copiée ou contrôlée."
cp "data/nexus/$X" "$D/nexus.db"; cp .env "$D/env"
for f in registre.json adopted.json; do [ ! -f "data/agent/$f" ] || cp "data/agent/$f" "$D/"; done
P=; for f in backend docker-agent frontend scripts deployment docker-compose.yml .env.example README.md CHANGELOG.md LICENSE; do [ ! -e "$f" ] || P="$P $f"; done
tar -czf "$D/programme.tar.gz" --exclude=node_modules --exclude=__pycache__ $P
tar -tzf "$D/programme.tar.gz" >/dev/null || die "la copie du programme est illisible."
: > "$D/images"
for s in frontend backend docker-agent; do
  printf '%s %s %s\n' "$s" "$(docker inspect -f '{{.Image}}' "nexus-$s")" "$(docker inspect -f '{{.Config.Image}}' "nexus-$s")" >> "$D/images"
done
( cd "$D" && sum * > SHA256SUMS && sum -c --quiet SHA256SUMS ) || die "la sauvegarde relue ne correspond pas."
DONE=1
say "$D"
