# Mettre NEXUS à jour, revenir en arrière, récupérer

Toutes les commandes se lancent dans le dossier de NEXUS (`/srv/docker/nexus-mega-store` sur le NAS), avec `sudo`. Seuls les trois conteneurs de NEXUS sont remplacés.

## Mettre à jour
`sh maj-1.2.1/maj.sh --controle` ne modifie rien. `sh maj-1.2.1/maj.sh` demande un accord, sauvegarde, met à jour, vérifie, et revient seul à la version précédente en cas d'échec. Fermer la fenêtre n'interrompt pas l'opération.

## États
Affichés par `sh maj-1.2.1/maj.sh --etat` et gardés dans `data/maj`.

| État | Sens |
|---|---|
| PRECHECK, BACKUP_STARTED, BACKUP_VERIFIED | rien n'est encore modifié |
| UPDATE_STARTED, MIGRATION_STARTED, HEALTHCHECK | mise à jour en cours |
| UPDATE_SUCCESS | la nouvelle version répond et a passé les contrôles |
| CANCELLED | arrêt avant toute modification |
| ROLLBACK_STARTED, ROLLBACK_VERIFIED | retour en cours, puis vérifié : l'ancienne version répond |
| ROLLBACK_FAILED, RECOVERY_REQUIRED | le retour n'a pas pu être vérifié : suivre la récupération manuelle |

Après une coupure de courant : `sh maj-1.2.1/maj.sh --reprendre`.

## Revenir volontairement à la version précédente
`sh maj-1.2.1/maj.sh --retour=DOSSIER`, où DOSSIER est la sauvegarde affichée à la fin de la mise à jour, dans `sauvegardes-nexus`. Le programme, les images et la base de cette sauvegarde sont remis. Ce qui a été fait dans NEXUS depuis est perdu ; la base remplacée reste dans `data/nexus` sous le nom `nexus-avant-restauration-…`. Les données des applications ne changent pas.

## Récupération manuelle
À suivre seulement après « RETOUR ARRIÈRE ÉCHOUÉ ». Vos applications continuent de tourner.
1. `sh maj-1.2.1/maj.sh --etat` donne le dossier de sauvegarde et la dernière erreur.
2. `cd DOSSIER && sha256sum -c SHA256SUMS`. Si une ligne échoue, prenez une sauvegarde plus ancienne de `sauvegardes-nexus`.
3. Si le message dit qu'une image n'est plus sur le serveur : `docker load -i` avec l'archive d'images de l'ancienne version.
4. `sh maj-1.2.1/maj.sh --retour=DOSSIER`.
5. `sh maj-1.2.1/maj.sh --reprendre` clôt l'état inachevé.
6. En dernier recours, à la main : `docker compose stop backend`, copier `DOSSIER/nexus.db` sur `data/nexus/nexus.db` (retirer `nexus.db-wal` et `nexus.db-shm`), `tar -xzf DOSSIER/programme.tar.gz`, `docker compose up -d --no-build`, puis `sh scripts/verify.sh`.

`data/nexus/secret.key` n'est dans aucune sauvegarde : sans elle ou sans la phrase de récupération, les secrets de la base sont illisibles. Gardez-en une copie à part.
