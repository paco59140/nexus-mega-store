#!/bin/sh
# Passage de NEXUS V1.0.0 à V1.1.0. À lancer avec sudo. Aucun autre conteneur ni aucune règle de pare-feu n'est modifié.
set -eu
M=$(cd "$(dirname "$0")" && pwd); cd "$M/.."; R=$(pwd)
stop() { echo "ARRÊT : $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || stop "lancez cette commande avec sudo."
# La mise à jour tourne à part : fermer la fenêtre ou perdre la connexion ne l'interrompt pas.
if [ "${1:-}" != --suite ]; then
  J="$M/journal-$(date +%H%M%S).txt"; : > "$J"
  setsid sh "$M/maj.sh" --suite > "$J" 2>&1 < /dev/null &
  P=$!; tail -n +1 --pid=$P -f "$J" || true
  C=0; wait $P || C=$?; exit $C
fi
exec 9>"$M/.verrou"; flock -n 9 || stop "une mise à jour est déjà en cours."
version() { docker exec nexus-frontend wget -q -T 5 -O - http://127.0.0.1:8080/api/health 2>/dev/null | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p'; }
echo "1/6 Contrôle des fichiers reçus"
( cd "$M" && sha256sum -c --quiet SHA256SUMS ) || stop "un fichier est abîmé, rien n'a été modifié."
grep -q 'backend:1\.0\.0' docker-compose.yml || stop "le dossier ne contient pas la V1.0.0, rien n'a été modifié."
[ "$(version)" = 1.0.0 ] || stop "la V1.0.0 ne répond pas, rien n'a été modifié."
[ "$(df -Pk "$R" | awk 'NR==2 {print int($4/1048576)}')" -ge 5 ] || stop "moins de 5 Go libres, rien n'a été modifié."
echo "2/6 Sauvegarde de la V1.0.0"
sh scripts/backup.sh > "$M/sauvegarde.txt" || stop "la sauvegarde a échoué, rien n'a été modifié."
B=$(tail -n 1 "$M/sauvegarde.txt")
[ -s "$B/nexus.db" ] && [ -s "$B/env" ] && ( cd "$B" && sha256sum -c --quiet SHA256SUMS ) || stop "la sauvegarde est incomplète, rien n'a été modifié."
( umask 077; tar -czf "$B/programme-1.0.0.tar.gz" --exclude=node_modules backend docker-agent frontend scripts docker-compose.yml .env.example README.md CHANGELOG.md LICENSE ) && tar -tzf "$B/programme-1.0.0.tar.gz" >/dev/null || stop "la copie du programme a échoué, rien n'a été modifié."
[ ! -f data/nexus/secret.key ] || cp -p data/nexus/secret.key "$B/"
echo "    $B"
echo "3/6 Copie du programme V1.1.0"
back() {
  trap - EXIT INT TERM HUP
  echo "ÉCHEC : $1. Retour à la V1.0.0."
  tar -xzf "$B/programme-1.0.0.tar.gz" -C "$R" && sh scripts/restore.sh "$B" --oui || true
  if [ "$(version)" = 1.0.0 ]; then echo "RETOUR VÉRIFIÉ : la V1.0.0 répond de nouveau, avec sa base d'avant."
  else echo "RETOUR ÉCHOUÉ : NEXUS ne répond pas. Vos applications ne sont pas touchées et la sauvegarde est intacte : $B"; echo "Ne relancez rien et copiez tout ce texte à Claude."; exit 2; fi
  exit 1
}
trap 'back "opération interrompue"' EXIT INT TERM HUP
python3 -I - "$M/programme.zip" "$R" <<'P' || back "copie du programme impossible"
import os, sys, zipfile
z, root = zipfile.ZipFile(sys.argv[1]), os.path.realpath(sys.argv[2])
own = os.stat(root)
for i in z.infolist():
    if i.is_dir():
        continue
    rel = i.filename.split("/", 1)[1]
    p = os.path.join(root, rel)
    if not os.path.realpath(os.path.dirname(p)).startswith(root) or rel.split("/")[0] in ("data", "apps", ".env"):
        raise SystemExit("chemin refusé : " + rel)
    d = os.path.dirname(p)
    if not os.path.isdir(d):
        os.makedirs(d)
        while d != root:
            os.chown(d, own.st_uid, own.st_gid)
            d = os.path.dirname(d)
    with open(p + ".nouveau", "wb") as f:
        f.write(z.read(i))
    os.chmod(p + ".nouveau", 0o755 if rel.endswith(".sh") else 0o644)
    os.chown(p + ".nouveau", own.st_uid, own.st_gid)
    os.replace(p + ".nouveau", p)
P
echo "4/6 Mise à jour (deux à cinq minutes)"
sleep 2  # les deux sauvegardes portent l'heure à la seconde
sh scripts/update.sh --oui --images="$M/images.tar.gz" || back "la V1.1.0 n'a pas passé les contrôles"
echo "5/6 Contrôle de la version"
[ "$(version)" = 1.1.0 ] || back "la version attendue ne répond pas"
trap - EXIT INT TERM HUP
echo "6/6 Terminé"
echo "RÉUSSI : NEXUS V1.1.0 répond. Sauvegarde de la V1.0.0 : $B"
