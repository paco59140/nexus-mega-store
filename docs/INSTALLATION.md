# Installer NEXUS MEGA STORE V1.2.1
Version candidate, essayée avec un vrai Docker sous Debian 13 AMD64.

### Ce qu'il faut
Linux en AMD64 ou ARM64, Docker 24 et Compose 2.17 au minimum, 5 Go libres, un compte qui peut utiliser `sudo`.

| Système | Ce que je peux affirmer |
|---|---|
| Debian 13, AMD64 | Essayé avec un vrai Docker |
| UGOS Pro, AMD64 | V1.1.1 en service sur votre NAS ; V1.2.0 non essayée |
| ARM64 | Images construites et démarrées sous émulation, jamais sur un vrai appareil |
| Ubuntu, Raspberry Pi OS, OpenMediaVault, Unraid, TrueNAS SCALE, CasaOS | Prévu, **non essayé** |
| Synology DSM, QNAP | Non essayé. La version de Docker fournie peut être trop ancienne : le contrôle le dira |
| Docker sans privilèges (rootless), Podman | Non pris en charge |

### Installer
1. Téléchargez le code : `git clone https://github.com/paco59140/nexus-mega-store.git`.
2. Dans le dossier `nexus-mega-store` :

        sudo sh scripts/install.sh --verifier
        sudo sh scripts/install.sh --guide --images=../NEXUS_MEGA_STORE_V1.2.0_IMAGES_AMD64.tar.gz

Le mode guidé demande le port, le dossier des applications et celui des copies de sauvegarde. Ouvrez ensuite l'adresse affichée avec le code d'installation. La page **Aide** explique la suite, et la page **Compatibilité** dit ce que NEXUS a reconnu sur votre serveur.

### Retirer
    sudo sh scripts/uninstall.sh

Vos applications et toutes les données restent.

## HTTPS, facultatif
    sudo sh scripts/https.sh --activer --noms=nas.local,192.168.1.10

NEXUS répond alors aussi en HTTPS sur le port 13443. Installez l'autorité locale (page **Aide**) sur vos appareils pour éviter l'avertissement du navigateur. Avec votre propre certificat : `--activer --cert=fichier.pem --cle=fichier.pem`. Pour revenir en HTTP seul : `--desactiver`. En cas d'échec, le script remet les réglages d'avant.

HTTPS protège la connexion chez vous. **Il ne suffit pas pour exposer NEXUS sur Internet** : utilisez plutôt un VPN comme Tailscale.

## Copies de sauvegarde ailleurs
Dans la page **Sauvegardes**, ajoutez un dossier, un serveur SFTP ou un stockage S3. Les copies sont chiffrées avant l'envoi. Définissez d'abord la phrase de récupération : sans elle, une copie est illisible sur un autre serveur.

**Sur UGREEN, le pare-feu bloque l'envoi vers un serveur SFTP** et vers un stockage S3 qui n'utilise pas le port 443. Pour l'autoriser, ajoutez dans `.env` l'adresse et le port du serveur, par exemple `NEXUS_COPIES_TARGET=192.168.1.20:22`, puis relancez `sudo sh scripts/gardien.sh`. Une copie vers un dossier n'est pas concernée.
