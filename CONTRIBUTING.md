# Contribuer / Contributing

1. Ouvrez un ticket avant un changement important.
2. Une nouvelle capacité Docker passe par `docker-agent/nexus_agent/policy.py`, avec un test de refus.
3. Le texte français d'un `t("…")` est sa clé : ajoutez sa traduction dans `frontend/src/en.json`. Une nouvelle langue s'ajoute dans `frontend/src/prefs.ts`.
4. Lancez `pytest tests`, puis `npm test` et `npm run e2e` dans `frontend/`.
5. Un test avec Docker simulé ne prouve pas le fonctionnement réel : dites lequel vous avez fait.
6. N'ajoutez ni statistique inventée, ni source sans licence ou sans origine claire.

Open an issue before large changes, keep every Docker capability behind the agent policy with a refusal test, add English texts to `en.json`, and state whether you tested with a real Docker.

NEXUS est diffusé sous AGPL-3.0-only : une contribution est acceptée sous la même licence. Contributions are accepted under AGPL-3.0-only.
