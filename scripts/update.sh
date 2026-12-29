#!/bin/sh
# Met NEXUS à jour depuis un paquet livré, ou revient à la version précédente. Aucun échec n'est présenté comme une réussite.
#   update.sh --paquet=DOSSIER   le dossier contient programme.zip, images.tar.gz et SHA256SUMS
#   update.sh --reprendre        après une coupure : annule proprement ce qui était inachevé
#   update.sh --etat             affiche l'état et le journal
# Lancé depuis le paquet (scripts/nas), avec NEXUS_RACINE : ce sont alors les scripts du paquet qui travaillent, pas ceux de la version en service.
# Option : --oui (sans question). États : voir docs/MISE_A_JOUR.md.
. "$(dirname "$0")/lib.sh"
YES=0; MODE=; PKG=; INNER=0
for a in "$@"; do case "$a" in --oui) YES=1 ;; --paquet=*) MODE=new; PKG=${a#--paquet=} ;; --reprendre) MODE=resume ;; --etat) MODE=show ;; --suite) INNER=1 ;; *) die "option inconnue : $a" ;; esac; done
[ -n "$MODE" ] || die "usage : update.sh --paquet=DOSSIER | --reprendre | --etat"
W="$ROOT/data/maj"; mkdir -p "$W"; chmod 700 "$W"
get() { [ ! -f "$W/etat" ] || sed -n "s/^$1=//p" "$W/etat"; }
if [ $MODE = show ]; then cat "$W/etat" 2>/dev/null || say "Aucune mise à jour enregistrée."; [ ! -f "$W/journal" ] || tail -n 30 "$W/journal"; exit 0; fi
if [ $INNER = 0 ]; then
  if [ $MODE = new ]; then
    [ -f "$PKG/SHA256SUMS" ] && [ -f "$PKG/programme.zip" ] && [ -f "$PKG/images.tar.gz" ] || die "paquet incomplet : $PKG"
    PKG=$(cd "$PKG" && pwd)
    [ "$YES" = 1 ] || ask "Sauvegarder puis mettre NEXUS à jour ?" || { say "Abandon, rien n'a été modifié."; exit 0; }
  fi
  # Le travail tourne à part, depuis une copie : ni la fermeture de la fenêtre ni le remplacement des scripts ne l'interrompent.
  C=$(mktemp -d "$W/scripts-XXXX"); mkdir "$C/scripts"; cp "$(dirname "$SCRIPT")"/*.sh "$(dirname "$SCRIPT")/paquet.py" "$C/scripts/"
  J="$W/sortie-$(date +%Y%m%d-%H%M%S)-$$.txt"; : > "$J"
  NEXUS_RACINE="$ROOT" setsid sh "$C/scripts/update.sh" --suite "$@" > "$J" 2>&1 < /dev/null &
  P=$!; tail -n +1 --pid=$P -f "$J" || true
  R=0; wait $P || R=$?; rm -r "$C"; exit $R
fi
SELF=$(dirname "$SCRIPT")
exec 9>"$W/verrou"; flock -n 9 || die "une mise à jour est déjà en cours."
STATE=; FROM=$(get DE); TO=$(get VERS); B=$(get SAUVEGARDE)
# Écriture d'un seul geste : après une coupure, l'état est l'ancien ou le nouveau, jamais un morceau.
state() {
  STATE=$1; printf 'ETAT=%s\nDE=%s\nVERS=%s\nSAUVEGARDE=%s\n' "$1" "$FROM" "$TO" "$B" > "$W/etat.tmp"; sync "$W/etat.tmp" 2>/dev/null || true; mv "$W/etat.tmp" "$W/etat"
  printf '%s %s %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$1" "${2:-}" >> "$W/journal"; say "[$1] ${2:-}"
}
rollback() {
  trap - EXIT INT TERM HUP
  set +e
  state ROLLBACK_STARTED "$1"
  if [ -n "$B" ] && sh "$SELF/restore.sh" "$B" --programme --oui && [ "$(version)" = "$FROM" ]; then
    state ROLLBACK_VERIFIED "la version $FROM répond de nouveau, avec sa base d'avant"
    say "MISE À JOUR ANNULÉE : retour à la version $FROM vérifié."; exit 1
  fi
  state ROLLBACK_FAILED "le retour à la version $FROM n'a pas pu être vérifié"
  state RECOVERY_REQUIRED "sauvegarde à utiliser : ${B:-aucune}"
  say "RETOUR ARRIÈRE ÉCHOUÉ : NEXUS peut être arrêté. Vos applications ne sont pas touchées."
  say "Suivez docs/MISE_A_JOUR.md, partie « Récupération manuelle ». Sauvegarde : ${B:-aucune}"; exit 2
}
OPEN=0; case "$(get ETAT)" in PRECHECK|BACKUP_STARTED|BACKUP_VERIFIED) OPEN=1 ;; UPDATE_STARTED|MIGRATION_STARTED|HEALTHCHECK|ROLLBACK_STARTED|ROLLBACK_FAILED|RECOVERY_REQUIRED) OPEN=2 ;; esac
if [ $MODE = resume ]; then
  case $OPEN in
    0) say "Rien à reprendre."; exit 0 ;;
    1) state CANCELLED "coupure avant toute modification"; say "Rien n'avait été modifié. Vous pouvez relancer la mise à jour."; exit 0 ;;
    2) rollback "reprise après une interruption" ;;
  esac
fi
[ $OPEN != 2 ] || die "une mise à jour précédente est inachevée ($(get ETAT)). Lancez d'abord : sh scripts/update.sh --reprendre"
FROM=; TO=; B=
state PRECHECK "contrôle du paquet, du disque et de la version en service"
no() { state CANCELLED "$1"; die "$1 Rien n'a été modifié."; }
need_docker; [ -f .env ] || no "NEXUS n'est pas installé ici."
( cd "$PKG" && sum -c --quiet SHA256SUMS ) && grep -q ' [ *]\{0,1\}programme.zip$' "$PKG/SHA256SUMS" && grep -q ' [ *]\{0,1\}images.tar.gz$' "$PKG/SHA256SUMS" || no "Le paquet est abîmé ou incomplet."
gzip -t "$PKG/images.tar.gz" 2>/dev/null || no "L'archive des images est illisible."
TO=$(python3 -I "$SELF/paquet.py" version "$PKG/programme.zip") || no "Le paquet ne contient pas un programme NEXUS valable."
FROM=$(version); [ -n "$FROM" ] || no "NEXUS ne répond pas : réparez-le ou restaurez une sauvegarde avant de le mettre à jour."
[ "$FROM" != "$TO" ] || no "La version $TO est déjà installée."
[ "$(free_kb "$ROOT")" -gt 3000000 ] || no "Moins de 3 Go libres sur ce volume."
state BACKUP_STARTED "version $FROM"
B=$(sh "$SELF/backup.sh") || { B=; no "La sauvegarde a échoué."; }
B=$(printf '%s\n' "$B" | tail -n 1); [ -s "$B/nexus.db" ] && [ -s "$B/programme.tar.gz" ] && ( cd "$B" && sum -c --quiet SHA256SUMS ) || { B=; no "La sauvegarde est incomplète."; }
state BACKUP_VERIFIED "$B"
trap 'rollback "opération interrompue"' EXIT INT TERM HUP
state UPDATE_STARTED "de $FROM vers $TO"
while read -r s id name; do docker tag "$id" "nexus-mega-store/$s:precedente"; done < "$B/images"
python3 -I "$SELF/paquet.py" installer "$PKG/programme.zip" "$ROOT" || rollback "la copie du programme a échoué"
docker load -i "$PKG/images.tar.gz" || rollback "le chargement des images a échoué"
for i in $(docker compose config --images); do docker image inspect "$i" >/dev/null 2>&1 || rollback "image absente du paquet : $i"; done
state MIGRATION_STARTED "démarrage de la version $TO et conversion de la base"
mkdir -p data/gardien
copies || rollback "le dossier des copies n'a pas pu être préparé"
docker compose up -d --no-build || rollback "la version $TO n'a pas démarré"
state HEALTHCHECK "contrôles de la version $TO"
sh scripts/verify.sh || rollback "la version $TO n'a pas passé les contrôles"
[ "$(version)" = "$TO" ] || rollback "la version qui répond n'est pas $TO"
trap - EXIT INT TERM HUP
state UPDATE_SUCCESS "version $TO vérifiée"
say "MISE À JOUR RÉUSSIE : NEXUS $TO. Sauvegarde de la version $FROM : $B"
