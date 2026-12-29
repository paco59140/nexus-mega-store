#!/bin/sh
# NEXUS FIREWALL GUARD : installe ou retire le gardien des règles de pare-feu (UGREEN). À lancer avec sudo.
#   (sans option)   montre ce qui sera installé et les règles prévues, demande confirmation, puis installe
#   --simuler       montre les règles qui seraient ajoutées ou retirées, sans rien changer
#   --etat          affiche le dernier contrôle
#   --desinstaller  arrête le gardien, retire ses règles et ses fichiers
# Le gardien ne modifie que les règles marquées NEXUS-MEGA-STORE.
. "$(dirname "$0")/lib.sh"
BIN=/usr/local/sbin/nexus-mega-store-gardien; CONF=/etc/nexus-mega-store/gardien.json; N=nexus-mega-store-gardien
MODE=install
for a in "$@"; do case "$a" in --simuler) MODE=dry ;; --etat) MODE=state ;; --desinstaller) MODE=del ;; *) die "option inconnue : $a" ;; esac; done
[ "$(id -u)" = 0 ] || die "lancez ce script avec sudo."
command -v python3 >/dev/null 2>&1 || die "python3 est introuvable sur ce serveur."
command -v systemctl >/dev/null 2>&1 || die "systemd est introuvable sur ce serveur."
STATE="$ROOT/data/gardien"
if [ $MODE = state ]; then [ -x "$BIN" ] || die "le gardien n'est pas installé."; exec "$BIN" --etat; fi
if [ $MODE = del ]; then
  systemctl disable --now $N.timer $N.path 2>/dev/null || true
  systemctl stop $N.service 2>/dev/null || true
  [ ! -x "$BIN" ] || "$BIN" --retirer
  rm -f /usr/local/sbin/nexus-mega-store-gardien /etc/nexus-mega-store/gardien.json
  rm -f /etc/systemd/system/nexus-mega-store-gardien.service /etc/systemd/system/nexus-mega-store-gardien.path /etc/systemd/system/nexus-mega-store-gardien.timer
  systemctl daemon-reload
  say "Gardien désinstallé. Le journal et les sauvegardes restent dans $STATE."; exit 0
fi
NEW=0; [ -f "$CONF" ] || NEW=1
undo() { [ $NEW = 0 ] || rm -f /etc/nexus-mega-store/gardien.json; }
E=$(val NEXUS_EDGE_SUBNET || true); A=$(val NEXUS_AGENT_SUBNET || true); P=$(val NEXUS_SUBNET_POOL || true); T=$(val NEXUS_COPIES_TARGET || true)
case "$T" in *[!0-9.:]*) die "NEXUS_COPIES_TARGET : attendu ADRESSE_IPV4:PORT." ;; esac
[ ! -L "$ROOT/data" ] && [ ! -L "$STATE" ] || die "$STATE est un lien symbolique."
mkdir -p "$STATE" /etc/nexus-mega-store; chown 0:0 "$STATE"; chmod 755 "$STATE" /etc/nexus-mega-store
printf '{"pool":"%s","edge":"%s","agent":"%s","plan":"%s","state":"%s","copies":"%s"}\n' "${P:-10.213.0.0/16}" "${E:-10.212.250.0/28}" "${A:-10.212.250.16/28}" "$ROOT/data/agent/pare-feu/plan.json" "$STATE" "$T" > "$CONF"
say "Règles prévues (simulation, rien n'est modifié) :"
PLAN=$(python3 -I "$ROOT/deployment/gardien/nexus_gardien.py" --simuler 2>&1) || { undo; say "$PLAN"; die "la simulation a échoué : rien n'a été installé."; }
say "$PLAN" | sed 's/^/  /'
if [ $MODE = dry ]; then undo; exit 0; fi
say ""; say "Fichiers à installer :"; for f in "$BIN" "$CONF" "/etc/systemd/system/$N.service" "/etc/systemd/system/$N.path" "/etc/systemd/system/$N.timer"; do say "  $f"; done
say "Le gardien contrôlera ses règles au démarrage, toutes les minutes et à chaque installation d'application."
ask "Installer le gardien ?" || { undo; say "Abandon : aucune règle ni aucun service n'a été modifié."; exit 0; }
# Copié hors du dossier de l'utilisateur : un programme lancé par root ne doit pas pouvoir être modifié par un autre compte.
install -o 0 -g 0 -m 0755 "$ROOT/deployment/gardien/nexus_gardien.py" "$BIN"
for u in service path timer; do sed -e "s|@ROOT@|$ROOT|g" "$ROOT/deployment/gardien/$N.$u" > "/etc/systemd/system/$N.$u"; chmod 644 "/etc/systemd/system/$N.$u"; done
systemctl daemon-reload
systemctl enable --now $N.path $N.timer >/dev/null 2>&1
if ! systemctl start $N.service; then
  say "$(journalctl -u $N.service -n 15 --no-pager 2>/dev/null)"
  die "le gardien est installé, mais son premier contrôle a ÉCHOUÉ : vos applications ne sont pas couvertes. Pour le retirer : sudo sh scripts/gardien.sh --desinstaller"
fi
"$BIN" --etat | sed -n '/"rules"/,/\]/p'
systemctl is-active --quiet $N.timer || die "la minuterie du gardien n'est pas active."
say "Gardien installé. État : sudo sh scripts/gardien.sh --etat"
