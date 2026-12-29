#!/bin/sh
# Règles de pare-feu propres à NEXUS sur UGREEN (chaîne UG_FORWARD). À lancer avec sudo.
#   (sans option)              montre les règles du programme NEXUS, demande confirmation, puis les ajoute
#   --app=10.213.N.0/24:PORT   même chose pour les échanges internes d'une seule application, sur un seul port TCP
#   --retirer                  retire toutes les règles ajoutées par ce script, et aucune autre
#   --retirer=10.213.N.0/24    retire seulement les règles de cette application
#   --voir                     affiche les règles de NEXUS présentes
# Les autres règles et la politique FORWARD ne sont jamais modifiées. Ces règles disparaissent au redémarrage du serveur.
. "$(dirname "$0")/lib.sh"
TAG=NEXUS-MEGA-STORE; MODE=core; APP=; ONLY=
for a in "$@"; do case "$a" in --app=*) MODE=app; APP=${a#--app=} ;; --retirer) MODE=del ;; --retirer=*) MODE=del; ONLY=${a#--retirer=} ;; --voir) MODE=show ;; *) die "option inconnue : $a" ;; esac; done
[ "$(id -u)" = 0 ] || die "lancez ce script avec sudo."
iptables -w -S UG_FORWARD >/dev/null 2>&1 || die "la chaîne UG_FORWARD est absente : aucune règle n'est nécessaire."
ours() { iptables -w -S UG_FORWARD | grep -- "--comment \"\{0,1\}$TAG:" || true; }
if [ $MODE = show ]; then ours; exit 0; fi
if [ $MODE = del ]; then
  [ -z "$ONLY" ] || printf '%s' "$ONLY" | grep -Eq '^10\.213\.[0-9]{1,3}\.0/24$' || die "format attendu : --retirer=10.213.N.0/24"
  sel() { ours | { [ -z "$ONLY" ] && cat || grep -F -- "-s $ONLY " || true; }; }
  sel | sed 's/^-A //; s/"//g' | while read -r r; do iptables -w -D $r; done
  [ -z "$(sel)" ] || die "des règles de NEXUS sont encore présentes."
  say "Règles de NEXUS retirées."; exit 0
fi
E=$(val NEXUS_EDGE_SUBNET); E=${E:-10.212.250.0/28}; A=$(val NEXUS_AGENT_SUBNET); A=${A:-10.212.250.16/28}
ST="-m conntrack --ctstate NEW,ESTABLISHED"
if [ $MODE = core ]; then
  O=$(ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1); [ -n "$O" ] || die "carte réseau principale introuvable."
  R="-s $E -d $E -p tcp -m tcp --dport 8000 $ST -m comment --comment $TAG:interface-backend -j ACCEPT
-s $A -d $A -p tcp -m tcp --dport 8900 $ST -m comment --comment $TAG:backend-agent -j ACCEPT
-s $E -o $O -p tcp -m tcp --dport 443 $ST -m comment --comment $TAG:catalogue-https -j RETURN"
else
  printf '%s' "$APP" | grep -Eq '^10\.213\.[0-9]{1,3}\.0/24:[0-9]{1,5}$' || die "format attendu : --app=10.213.N.0/24:PORT"
  S=${APP%:*}; P=${APP#*:}
  R="-s $S -d $S -p tcp -m tcp --dport $P $ST -m comment --comment $TAG:app-$P -j ACCEPT"
fi
say "Règles à ajouter en tête de UG_FORWARD :"; printf '%s\n' "$R" | sed 's/^/  /'
ask "Ajouter ces règles ?" || { say "Abandon, rien n'a été modifié."; exit 0; }
printf '%s\n' "$R" | while read -r r; do iptables -w -C UG_FORWARD $r 2>/dev/null || iptables -w -I UG_FORWARD 1 $r; done
say "Règles ajoutées. Pour les retirer : sudo sh scripts/ugreen-regles.sh --retirer"
