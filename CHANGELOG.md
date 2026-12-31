# Journal des versions
## 1.2.3 « UNIVERSAL DOCKER EDITOR », 31 décembre 2026, version candidate
### Modifier la configuration d'une application installée
- Bouton « Modifier la configuration » sur chaque application installée, et sur un conteneur externe après adoption explicite. Dix rubriques : général, ports et accès web, réseaux, stockage, variables, démarrage, ressources, sécurité, Docker Compose, historique.
- Interfaces web trouvées même sans port déclaré : NEXUS lit les ports réellement écoutés, l'image, la commande et les journaux, puis envoie une vraie requête. Rien n'est publié sans validation.
- Éditeur Docker Compose avec couleurs, numéros de ligne et erreurs situées. Les onglets et le texte montrent la même configuration. Les propriétés inconnues sont gardées et signalées.
- Avant d'appliquer : conflits, conséquences, différences ligne à ligne, accords demandés un par un. NEXUS choisit entre changement à chaud, reconnexion réseau et recréation, limitée aux services concernés.
- En cas d'échec ou de coupure, l'ancien conteneur revient et son fonctionnement est contrôlé. Un retour impossible est annoncé comme tel.
- La configuration personnalisée est gardée lors des mises à jour, sauvegardes et restaurations. Un changement fait hors de NEXUS est détecté, puis adopté ou annulé au choix.
### Protection
- Les secrets restent masqués dans les réponses, le texte Compose, l'historique et les journaux. En afficher un laisse une trace dans le journal.
- Les règles de l'agent sont inchangées pour les dossiers protégés, le socket Docker, le réseau Host et les conteneurs qui ne sont pas à NEXUS.
### Base
- Schéma 7 : table de l'historique des configurations. Une copie contrôlée est faite avant la conversion.

## 1.2.2 « UNIVERSAL EXPRESS EDITION », 31 décembre 2026, version candidate
### Dossiers des données
- À l'étape « Stockage » de l'installation, un administrateur choisit librement le dossier du serveur pour chaque donnée, avec un bouton « Parcourir ». Un sous-dossier absent est créé avec les droits de l'application.
- Carte « Données » d'une application installée : bouton « Changer ». NEXUS copie et relit chaque fichier, redémarre l'application et remet l'ancien dossier si elle ne répond plus. L'ancien dossier n'est jamais effacé.
- Un dossier déjà rempli peut être utilisé tel quel. Il reste alors hors des sauvegardes de NEXUS.
- Une restauration dans un dossier choisi met d'abord son contenu actuel de côté.
### Protection
- Restent refusés : dossiers du système, volumes entiers, dossiers cachés, dossiers de Docker, de NEXUS et des données d'autres services Docker, liens symboliques, dossiers imbriqués.
- **Changement** : `NEXUS_AGENT_BIND_ROOTS` vide signifie désormais « choix libre de l'administrateur ». Une liste limite toujours le choix, et `aucun` l'interdit.

## 1.2.1 « UNIVERSAL EXPRESS EDITION », 29 décembre 2026, version candidate
### Installation depuis un magasin
- Aucune valeur à remplir : l'agent crée la clé partagée, lisible par le backend seulement, rend au backend les dossiers créés par le magasin et trouve l'adresse du serveur.
- Le code du premier compte est écrit dans le journal du conteneur, seulement si `NEXUS_SETUP_LOG=true`.
- `NEXUS_ALLOWED_HOSTS=*.local` admet les noms du réseau de la maison ; tout autre nom reste refusé.
- Modèles CasaOS, Cosmos et Runtipi refaits. Les fichiers Unraid sont retirés : Unraid installe un conteneur à la fois, NEXUS en demande trois.
### Sans effet sur les installations existantes
- Une clé et une adresse écrites dans `.env` restent prioritaires.

## 1.2.0 « UNIVERSAL EXPRESS EDITION », 29 décembre 2026, version candidate
### Nouveautés
- 50 sources actives, lecture seulement de ce qui a changé, indice de confiance expliqué pour chaque application.
- Centre Docker, recherche unique dans tout NEXUS, bouclier de sécurité, rapport de compatibilité du serveur.
- Copies chiffrées des sauvegardes vers un autre dossier, un serveur SFTP ou un stockage S3.
- HTTPS facultatif avec une autorité locale ou votre certificat, renouvelable et désactivable.
- Gardien : diagnostic en lecture seule, conflits et remises à zéro du pare-feu signalés, passage vers un seul serveur de copies choisi dans `.env`.
- Pages Populaires, Nouveautés, Récemment mises à jour et Aide.
### Installation et distribution
- Installation guidée, contrôle des versions de Docker et de Compose, images AMD64 et ARM64.
- Entrées préparées pour les magasins publics. Rien n'est publié.
- Revenir à une version sans HTTPS remet NEXUS en HTTP au lieu d'échouer.

## 1.1.1 « SENTINEL EXPRESS PREMIUM », 29 décembre 2026, version candidate
### Interface
- Interface entièrement redessinée : menu repliable, recherche universelle (`/` ou Ctrl+K), état du NAS, opérations et notifications dans la barre haute, six couleurs, deux densités, thème clair, sombre ou automatique.
- Accueil en rayons, catalogue en grille, liste ou vue compacte, échelle de confiance en six niveaux sur chaque application.
- Assistant d'installation en 13 étapes, simple ou expert, qui affiche les vraies étapes du serveur, sans pourcentage.
- Nouvelles pages : tableau de bord, catégories, applications certifiées, favoris, comparateur (quatre applications), centre d'activité avec filtres.
- Assistant IA : conversations chiffrées et conservées, choix du modèle parmi ceux d'Ollama.
### Sécurité et fiabilité
- Agent : dossiers imbriqués refusés (un lien symbolique pouvait détourner un sous-dossier au redémarrage), sous-réseau limité à la plage de NEXUS, disques bruts et capacités dangereuses refusés pour toujours, étiquettes d'autres outils refusées.
- Mise à jour de NEXUS : états enregistrés, sauvegarde relue, reprise après coupure, retour arrière vérifié, échec du retour annoncé comme un échec.
- Copie contrôlée de la base avant sa conversion ; archives relues en entier.
- Les nouvelles sources sont lues automatiquement après une mise à jour de NEXUS.
- « Vérification impossible » au lieu de « À jour » quand un registre ne répond pas.

## 1.1.0 « SENTINEL », 29 décembre 2026 (candidate)
### Sécurité
- **Faille critique corrigée** : le nom d'une image pouvait détourner une requête de l'agent vers une autre action Docker.
- Registre de propriété tenu par l'agent, par identifiant Docker. Étiquettes et noms ne suffisent plus.
- Secrets chiffrés dans la base et les sauvegardes, phrase de récupération.
- Chemins réels contrôlés, registres inconnus signalés, nombre de processus limité.

### Nouveautés
- Gardien du pare-feu UGREEN : règles par conteneur et par port, remises après un redémarrage.
- Besoins réseau calculés pour chaque application, sans commande SSH.
- 34 sources, 16 formats, badges, filtres combinables, comparateur, favoris, fusion et séparation de fiches.
- Laboratoire d'applications, niveaux L0 à L8.
- Assistant : réponses calculées, même sans modèle.
- Erreurs expliquées avec une correction proposée.
- Restauration en copie, des réglages seuls, ou sur un autre serveur.
- Inventaire et schéma réseau exportables, configurations pour les services voisins.
- `scripts/update.sh --images=…` : mise à jour sans construction sur le serveur.

### Corrections
- Une mise à jour de NEXUS qui échoue remet la base avant l'ancien programme.
- Un dossier déclaré par l'image, mais absent du modèle, est sauvegardé et gardé lors d'une mise à jour.
- Restauration au-delà de 64 Mio, boucle de redémarrage détectée, nettoyage incomplet repris au démarrage.
- Erreurs de disque et de droits expliquées par l'agent.
- Un dossier monté en lecture seule (musique, films) peut être restauré.
- L'analyse de vulnérabilités passe par le réseau autorisé sous le pare-feu UGREEN.
- Contrôles de santé allégés : 0,75 % d'un cœur au repos dans Debian, au lieu de 3,4 %.

## 1.0.0 « GENESIS », 29 décembre 2026 (candidate)
- Catalogue : 13 formats lus, 12 sources actives, déduplication avec preuve d'identité.
- Installation transactionnelle : simulation, plan signé, retour arrière limité aux ressources créées.
- Sauvegardes avec empreintes SHA-256, restauration sélective et simulée ; mises à jour avec retour arrière.
- Agent Docker isolé ; conteneurs externes en lecture seule, adoption volontaire.
- Interface de 17 pages, français et anglais, thèmes clair et sombre.
- Assistant facultatif avec Ollama.

### Corrections issues des essais sur le NAS UGREEN
- Droits explicites sur les dossiers des applications, malgré les droits hérités d'UGOS.
- Règles de pare-feu limitées à NEXUS ou à une application, ajoutées seulement après confirmation : `scripts/ugreen-regles.sh`.
- Test d'une application depuis l'intérieur quand le pare-feu coupe le trafic entre conteneurs.
- Les conteneurs temporaires ne laissent plus de volume vide.
- Installation possible avec des images déjà construites ; le code d'installation s'affiche même si un contrôle échoue.
- Modèles Cosmos : mots de passe réellement générés et fuseau horaire limité à la variable `TZ`.
- Le plan signale un mot de passe public laissé tel quel dans le modèle.
