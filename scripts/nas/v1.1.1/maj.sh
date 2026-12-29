#!/bin/sh
# Passage de NEXUS V1.1.0 à V1.1.1 sur le NAS. À lancer avec sudo, depuis le dossier de NEXUS : sudo sh maj-1.1.1/maj.sh
#   (rien)               contrôle, demande un accord, sauvegarde, met à jour, vérifie ; revient seul à la V1.1.0 en cas d'échec
#   --controle           précontrôle seulement, sans rien modifier
#   --reprendre          après une coupure : annule proprement ce qui était inachevé
#   --etat               affiche l'état et le journal
#   --retour=DOSSIER     revient à la version contenue dans cette sauvegarde (programme, images et base)
# Seuls les trois conteneurs de NEXUS sont remplacés. Aucun autre conteneur, réseau, volume ni règle de pare-feu n'est touché.
set -eu
M=$(cd "$(dirname "$0")" && pwd); R=$(cd "$M/.." && pwd); A="${1:-}"
stop() { echo "ARRÊT : $* Rien n'a été modifié." >&2; exit 1; }
[ "$(id -u)" = 0 ] || stop "lancez cette commande avec sudo."
[ -f "$R/docker-compose.yml" ] && grep -q '^name: nexus-mega-store' "$R/docker-compose.yml" && [ -f "$R/.env" ] || stop "le dossier $R n'est pas celui de NEXUS."
echo "Contrôle des fichiers reçus"
( cd "$M" && sha256sum -c --quiet SHA256SUMS ) || stop "un fichier est abîmé ou manquant."
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
# Les scripts viennent du paquet vérifié : ceux de la V1.1.0 ne savent pas lire ce format.
python3 -I - "$M/programme.zip" "$T" <<'P' || stop "le programme du paquet est illisible."
import os, sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
for i in z.infolist():
    d, _, n = i.filename.rpartition("/")
    if d == "nexus-mega-store/scripts" and n and n not in (".", ".."):
        with open(os.path.join(sys.argv[2], n), "wb") as f:
            f.write(z.read(i))
P
export NEXUS_RACINE="$R"
version() { docker exec nexus-frontend wget -q -T 5 -O - http://127.0.0.1:8080/api/health 2>/dev/null | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p'; }
case "$A" in
  --etat|--reprendre) sh "$T/update.sh" "$A"; exit $? ;;
  --retour=*) sh "$T/restore.sh" "${A#--retour=}" --programme; exit $? ;;
  ""|--controle|--oui) ;;
  *) stop "option inconnue : $A." ;;
esac
echo "Précontrôle"
V=$(version); [ "$V" = 1.1.0 ] || stop "la V1.1.0 devrait répondre, réponse obtenue : « ${V:-aucune} »."
echo "  OK     la V1.1.0 répond"
G=$(df -Pk "$R" | awk 'NR==2 {print int($4/1048576)}'); [ "$G" -ge 5 ] || stop "moins de 5 Go libres."
echo "  OK     $G Go libres"
N=$(docker exec nexus-backend python -c "import sqlite3; print(sqlite3.connect('file:/data/nexus.db?mode=ro', uri=True).execute(\"SELECT COUNT(*) FROM tasks WHERE status IN('queued','running')\").fetchone()[0])") || stop "la base de NEXUS ne se lit pas."
[ "$N" = 0 ] || stop "$N opération(s) en cours dans NEXUS. Attendez leur fin."
echo "  OK     aucune opération en cours dans NEXUS"
O=$(docker ps --format '{{.Names}}' | grep -vxE 'nexus-(frontend|backend|docker-agent)' | sort); C=$(printf '%s\n' "$O" | grep -c . || true)
echo "  OK     $C autres conteneurs actifs, ils ne seront pas touchés"
[ "$A" != --controle ] || { echo "Précontrôle réussi. Rien n'a été modifié."; exit 0; }
K=0; sh "$T/update.sh" --paquet="$M" $A || K=$?
[ "$(docker ps --format '{{.Names}}' | grep -vxE 'nexus-(frontend|backend|docker-agent)' | sort)" = "$O" ] && echo "Les autres conteneurs actifs sont les mêmes qu'avant." || echo "ATTENTION : la liste des autres conteneurs actifs a changé pendant l'opération. NEXUS ne les modifie pas ; vérifiez-les dans UGOS."
exit $K
