#!/bin/sh
# Relève les règles de pare-feu en lecture seule, au format attendu par NEXUS (page Réseaux).
# À lancer avec sudo : iptables n'est lisible que par root. Aucune règle n'est modifiée.
set -eu
[ "$(id -u)" = 0 ] || { echo "Lancez ce script avec sudo." >&2; exit 1; }
command -v iptables >/dev/null 2>&1 || { echo "iptables est introuvable." >&2; exit 1; }
json() { awk 'BEGIN { printf "[" } { gsub(/\\/, "\\\\"); gsub(/"/, "\\\""); gsub(/\t/, " "); printf "%s\"%s\"", (NR > 1 ? "," : ""), $0 } END { printf "]" }'; }
U=$(iptables -w -S UG_FORWARD 2>/dev/null) && P=true || P=false
F=$(iptables -w -S FORWARD)
# Noms des services et minuteries systemd, pour l'inventaire. Ni leur contenu ni leurs journaux ne sont lus.
units() { command -v systemctl >/dev/null 2>&1 && systemctl list-units --type="$1" --state="$2" --no-legend --plain --no-pager 2>/dev/null | awk '{ print $1 }' || true; }
printf '{"format":"nexus-ugreen-diagnostic-1","date":"%s","ug_forward_present":%s,"forward_policy":"%s","forward":%s,"ug_forward":%s,"services":%s,"timers":%s}\n' \
  "$(date -Iseconds)" "$P" "$(printf '%s\n' "$F" | sed -n 's/^-P FORWARD //p')" \
  "$(printf '%s\n' "$F" | grep '^-A' | json)" "$(printf '%s\n' "$U" | grep '^-A' | json)" "$(units service running | json)" "$(units timer active | json)"
