# Patch 24 — Nouveau départ à 500 € sur une version déjà installée

## Le défaut

`scripts/mise_a_jour.sh --appliquer --nouveau-depart` refusait quand la version demandée était **déjà en service**
(`TARGET == CUR`) : « déjà à jour : nouveau départ NON appliqué ». Le patch 23 (b49fd337a402) étant déjà installé
sur le VPS, le nouveau départ unique à 500 € fictifs ne pouvait plus être appliqué.

## Le correctif

Seul `scripts/mise_a_jour.sh` change : aucune stratégie, aucun seuil de décision, aucune logique financière
n'est modifiée. `backend/core/depart.py` et `scripts/nouveau_depart.py` (patch 22) sont inchangés.

Si la version cible est déjà en service **et** que `--nouveau-depart` est demandé, le script fait un départ
**SUR PLACE** : même code, même image, aucune construction. Toutes les autres étapes et garanties sont identiques à
un départ avec mise à jour :

| Garantie | Comment |
|---|---|
| Trading réel désactivé | refus si `compose.yaml` de la version n'impose pas `NELYQOR_REAL_TRADING_ALLOWED:-false` ; `depart.py` refuse en mode réel ou avec un ordre réel ouvert |
| Sauvegarde vérifiée AVANT | `sauvegarde_auto.sh` doit afficher `VÉRIFIÉE …`, sinon rien n'est arrêté ni modifié |
| Archivage intégral | `depart.py` écrit `/engine/archives/avant-depart-500-2026-12-<date>.db` (+ manifeste) avant toute suppression ; journaux des conteneurs conservés |
| Capital 500 € | `config/nouveau_depart.json` de la version en service |
| Suppression des anciennes positions et transactions simulées | `fills`, `intents`, `balances`, `external_flows`, `equity_snapshots`, décisions du mode simulation |
| Conservation | marchés, bougies, prédictions, expériences, apprentissage, opportunités manquées, laboratoire, identifiants, réglages, audit |
| Une seule fois | marqueur `/var/lib/nelyqor/nouveau_depart.json` **et** historique dans la base |
| Restauration automatique | refus de `depart.py` : version relancée, base intacte ; échec du contrôle de santé : moteur et API arrêtés, **sauvegarde d'avant restaurée**, version relancée |

Sans `--nouveau-depart`, une version déjà en service reste « déjà à jour » : rien n'est fait.

## Tests

`tests/test_patch24_depart_sur_place.py` (vrai dépôt git, Docker simulé) — 6 des 7 tests échouent avec l'ancien
script :
- sans option : « déjà à jour », rien arrêté ni sauvegardé ;
- départ sur place réussi une seule fois : aucune construction, image conservée, marqueur et historique écrits ;
  second départ refusé, sur place comme avec une nouvelle version ;
- sauvegarde en échec : moteur jamais arrêté, rien modifié ;
- départ refusé par `depart.py` : version relancée, aucune restauration nécessaire ;
- départ puis échec de santé : sauvegarde d'avant restaurée, aucun marqueur ;
- version sans configuration de départ, ou activant le réel par défaut : refus.

## Sur le VPS

Une fois ce correctif dans `main`, `main` est **plus récent** que la version installée (b49fd337a402). La commande
habituelle installe donc le patch 24 **et** applique le départ en une seule opération (la construction ne porte que
sur ce correctif). Le départ sur place servira pour toute situation future où la version est déjà à jour.

L'option s'écrit avec **deux tirets ASCII** : `--nouveau-depart` (un tiret long « – » copié depuis un traitement de
texte est lu comme un nom de version et refusé).
