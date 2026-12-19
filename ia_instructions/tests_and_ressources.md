# Ressources attribuées

Mémoire des ressources mises à disposition de l'agent, ici et maintenant. Ajouter une
ligne à chaque attribution, la retirer quand la ressource est reprise.

## Machines de test

| Alias SSH | Nom d'hôte réel | Usage | Notes |
|---|---|---|---|
| `test1` | `host-test-37` (mesh 100.74.9.236) | déploiement de la stack `dropshipping` via `dev-deploy.sh` | Machine **partagée** (miles, tutor, photoreader, ossie…) : port publié 8110 (8000 déjà pris). Clone dans `/root/dropshipping` (recloné le 2026-12-19 : machine remise à zéro, seules ossie-studio et l'outillage y restaient). `browserless-chromium` sur le port 3000, sans jeton, joint l'atelier par `http://172.17.0.1:8110`. |
