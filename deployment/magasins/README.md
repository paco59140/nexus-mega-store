# Entrées préparées pour les magasins

Fabriquées par `gen.py` à partir de `docker-compose.yml`. Aucun magasin n'a accepté NEXUS à ce jour. Règles relues le 29 décembre 2026 dans les dépôts officiels ; relisez-les avant d'envoyer.

| Magasin | Fichier | Situation |
|---|---|---|
| Docker Hub, GHCR | `dockerhub.md`, `scripts/publier.sh` | images publiées par le propriétaire du projet |
| CasaOS / ZimaOS | `casaos/` | à soumettre au dépôt officiel, ou dans votre propre magasin CasaOS ; l'accès au socket sera examiné |
| Cosmos | `cosmos/` | contrôle automatique du dépôt officiel, images AMD64 et ARM64 vérifiées |
| Unraid | aucun | un modèle Unraid installe un seul conteneur ; NEXUS en demande trois. Possible avec le module Compose Manager et `docker-compose.yml` |
| HomeDock OS | fichier CasaOS | HomeDock lit des magasins CasaOS et sait emballer un fichier Compose ; condition d'entrée au magasin officiel non trouvée |
| Runtipi | `runtipi/` | **le magasin officiel n'accepte plus de nouvelle application** : seulement un magasin personnel |
| Umbrel | aucun | **impossible dans le magasin officiel** : l'accès au socket Docker y est refusé. Un magasin communautaire reste possible, à vos risques |
| Awesome Selfhosted | `awesome-selfhosted.yml` | licence libre obligatoire et première version publiée depuis plus de quatre mois |

## Mode standard et mode avancé
- **Standard**, celui des fichiers ci-dessous : les trois conteneurs, sans gardien ni autorisation sensible. L'agent a besoin du socket Docker, NEXUS ne peut pas fonctionner sans.
- **Avancé** : installation par `scripts/install.sh`, avec le gardien du pare-feu (service du serveur, impossible depuis un magasin), HTTPS local et mises à jour avec retour arrière.

Depuis un magasin, les mises à jour de NEXUS passent par ce magasin : `maj.sh` ne s'y applique pas. Le modèle CasaOS a été installé avec Docker Compose dans un Docker vierge, sans rien remplir, mais pas depuis CasaOS lui-même. Le modèle Cosmos a passé le contrôle officiel de Cosmos ; il n'a pas été installé. Le modèle Runtipi n'a pas été essayé. Le contrôle officiel de CasaOS n'a pas été lancé.
