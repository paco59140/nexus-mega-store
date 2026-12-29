# Sécurité / Security

## Signaler une faille
Ne créez pas de ticket public. Utilisez le signalement privé du dépôt (« Report a vulnerability » dans l'onglet Security de GitHub), à activer par le propriétaire avant toute publication. Donnez la version, les étapes et l'effet constaté. Ne joignez ni `.env`, ni `data/`, ni mot de passe.

## Versions suivies
Seule la dernière version publiée reçoit des corrections.

## Ce que NEXUS protège, et ses limites
- Seul `docker-agent` voit le socket Docker. Il n'a aucun port publié et applique sa propre politique. **Un accès au socket équivaut à un accès administrateur du serveur** : une faille de l'agent serait donc grave.
- NEXUS est prévu pour un réseau privé. Ne l'exposez pas directement sur Internet.
- Les catalogues sont lus comme des données. Les applications qu'ils décrivent restent des logiciels tiers : NEXUS signale des risques, il ne garantit pas leur sûreté.
- La clé `data/nexus/secret.key` et le fichier `.env` ne doivent jamais être partagés.

## Reporting (English)
Do not open a public issue. Use GitHub private vulnerability reporting. Never attach `.env`, `data/` or passwords. Access to the Docker socket is equivalent to root on the host: only `docker-agent` has it, without any published port. NEXUS is meant for private networks.
