# Patch 16 : rapport de finalisation du moteur d'essai

**Statut.** Simulation isolée uniquement. Le trading réel reste désactivé. Rien n'est fusionné dans `main` et rien n'est déployé.

Ce moteur ne présente aucune méthode comme rentable. Les portefeuilles d'essai ne touchent jamais le portefeuille principal, et le moteur principal ne lit jamais leurs résultats.

## 1. Ce qui fonctionne en direct

| Élément | Mise en œuvre | Preuve |
|---|---|---|
| Données réelles Bitvavo | API publique sans clé (`backend/essai/direct.py`) : bougies 1 min et 15 min, carnets à 25 niveaux, 13 marchés EUR (XLM exclu, comme dans l'étude) | Workflow `nelyqor-essai-direct` (§5) |
| 21 horizons | De 1 min à 24 h, calculés à chaque cycle. Source 15 min pour les multiples de 15, sinon 1 min ; uniquement des bougies closes et déjà reçues (`tableau_horizons`, numpy) | Tests horizons (9) ; 21/21 calculés en direct |
| Analyse permanente | Un cycle toutes les 60 s : lecture incrémentale, instantané daté après réception, décision par portefeuille | Mesures (§4) |
| Achats, ventes, rachats simulés | `ExecutionEngine` + `SimulatedExchange` par portefeuille, contre le vrai carnet (glissement réel). Rachat après une sortie, avec une carence configurable | Test bout en bout ; contrôle mécanique en CI |
| Positions et capital disponible | Registre rejoué à chaque cycle, poussière ignorée, places occupées comptées, valeur au bid | Bilans dans `etat.json` |
| Court et moyen terme | M1/M2 (1 h), MS_court (≤ 48 h), MS_pre (≤ 24 h), MS_moyen (≤ 7 j) | Catalogue |
| Protections indépendantes | Identiques pour toutes les méthodes : stop natif ≥ prix × (1 − 8 %), suivi à la hausse et jamais abaissé, reconstitution si la méthode n'en fournit pas, carnet périmé interdit à l'achat (> 15 s) et à la protection (> 120 s), Guardian | Tests + vérificateur |

## 2. Portefeuilles expérimentaux (14 en simultané)

Chaque méthode dispose de deux portefeuilles, de 100 € et de 500 €. Chaque portefeuille a sa propre base SQLite, son propre Guardian, son propre échange simulé et une copie profonde de sa méthode.

| Méthode | Statut | Remarque |
|---|---|---|
| M1, M2 | Références R16, négatives sur 420 jours | Paramètres inchangés |
| MS_court | Variante calibrée, avantage avant frais non démontré (p = 0,27) | Observation prospective |
| MS_pre | Hypothèse préenregistrée (p = 0,031 en validation), non retenue car choisie après coup | Jugée uniquement sur des données futures |
| MS_moyen | Moyen terme complémentaire, jamais étudié | Observation seulement |
| HASARD | Témoin à tirage déterministe, avec la même protection que les autres | Toute méthode doit le battre avant frais |
| CASH | Témoin euros | — |

Les variantes rejetées ne sont pas réintroduites : momentum mécanique 15 min sous d'autres paramètres, 15 stratégies historiques, rebond, volume soutenu.

## 3. Fiabilité et sécurité vérifiées

Le vérificateur indépendant (`scripts/verifier_essai.py`) relit les bases sans passer par le moteur.

| Point demandé | Contrôle |
|---|---|
| Isolation des capitaux et portefeuilles | Une base par portefeuille ; aucun identifiant d'intention présent dans deux portefeuilles ; un UNKNOWN reste confiné à son portefeuille (test) |
| Réception et fraîcheur | Bougie en cours exclue ; première réception conservée ; révisions comptées ; carnet croisé ou vide refusé ; carnet périmé refusé (tests) |
| Chronologie | Une exécution ne précède jamais son intention ; les décisions sont dans l'ordre ; le contexte ne contient que des données reçues à t (test causal) |
| Exécutions et frais | Rejeu du registre : trésorerie jamais négative ; jamais de vente supérieure à la position ; frais = 0,25 % du notionnel (taker) ; chaque achat ou vente accepté est relié à son intention |
| Ventes partielles | Seule la quantité exécutée est comptée ; le reliquat garde son suivi et un stop sur la quantité restante (test) |
| Ordres UNKNOWN | Jamais resoumis ; entrées suspendues dans le portefeuille concerné ; achat retrouvé une seule fois à la résolution, puis protection reconstituée (test) |
| Protections et minimums Bitvavo | Stop jamais abaissé (vérificateur) ; minimum protégeable vérifié avant l'achat ; minimums de quantité et de montant respectés par le Guardian |
| Restauration après redémarrage | Arrêt normal et `kill -9` : aucun rechargement complet, aucun doublon, une seule protection reposée (test + CI) |
| Absence de doublons | `client_order_id` unique ; au plus un achat par marché et par instant (vérificateur) |
| Isolation Docker | Service `essai` : réseau propre, aucun secret, aucun volume du moteur ; API, moteur et Caddy injoignables (deploy_check) |

## 4. Performances

**Mesure locale** (`scripts/mesure_essai.py`) : 13 marchés, 14 portefeuilles, 240 cycles enchaînés sans pause, source simulée.

| Mesure | Valeur |
|---|---|
| Durée d'un cycle (médiane / p95 / max) | 163 / 200 / 411 ms |
| Délai de décision (médiane / p95 / max) | 70 / 91 / 134 ms |
| Mémoire maximale | 135 Mo |
| CPU | 46,7 s pour 240 cycles, soit ≈ 0,2 s par cycle, ≈ 0,3 % d'un cœur au rythme réel d'un cycle par minute |
| Anomalies | 0 |

La réécriture numpy des horizons fait passer un cycle de ≈ 3,2 s à ≈ 0,16 s.

**En direct sur le vrai Bitvavo** (CI, 14 portefeuilles, 13 marchés, un cycle par minute) :

| Mesure | 1er passage (collecte séquentielle) | Après correction (collecte parallèle, carnets en dernier) |
|---|---|---|
| Collecte des données, médiane / p95 | ≈ 10,6 s / 16 s | **2,0 s / 2,5 s** |
| Âge maximal des carnets à la décision, p95 | jusqu'à 9,5 s | **0,6 à 0,9 s** |
| Carnets périmés (> 15 s) | 2 | **0** |
| Décision des 14 portefeuilles, médiane / p95 / max | 55 / 93 / 111 ms | 83 / 104 / 126 ms |
| Mémoire maximale | 193 Mo | 196 Mo |
| CPU | 6,1 s pour 19 min, ≈ 0,5 % d'un cœur | 7,3 s pour 19 min, ≈ 0,6 % d'un cœur |
| Erreurs de source | 0 | 0 |

## 5. Résultats sur le vrai Bitvavo (CI `nelyqor-essai-direct`, commit e565a96)

Déroulé : 20 min d'essai, arrêt normal, puis 7 min de reprise sur le même dossier. En parallèle, le contrôle mécanique tourne 14 min, est tué brutalement (`kill -9`), puis reprend 15 min.

- **Fonctionnement continu.** 28 cycles d'essai et 30 cycles de contrôle après reprise. 0 erreur de source, 0 carnet périmé, 0 erreur de portefeuille, aucun portefeuille en pause.
- **Analyse permanente.** 21/21 horizons calculés en direct (ETH-EUR). Les méthodes MS, HASARD et CASH ont été évaluées à chaque cycle (8 évaluations sur les 8 cycles de la reprise).
- **Achats réels simulés par les méthodes.** M1 et M2 ont chacune acheté (100 € et 500 €) sur leur propre décision, à la clôture d'une barre 15 min. Chaque achat a reçu un stop natif, relevé 5 fois pendant la hausse et jamais abaissé. La position a été conservée après l'arrêt et la reprise, sans doublon et avec une seule protection active.
- **Aucune transaction des autres méthodes.** MS_court, MS_pre, MS_moyen et HASARD n'ont émis aucun signal (seuils non atteints ; probabilité de 10 % par barre pour HASARD). Aucune transaction n'a été forcée.
- **Contrôle mécanique** (dossier séparé, hors catalogue). Achat sur le vrai carnet, protection relevée 4 fois, vente après 5 min, puis réentrée après la reprise suivant le `kill -9`. Frais de 0,25 % comptés : −0,03 € et −0,15 € sur ce cycle, ce qui n'est pas un résultat de méthode. Aucun stop ni UNKNOWN resté actif à la fin.
- **Vérification indépendante.** 0 anomalie sur les 14 portefeuilles d'essai et sur le contrôle : avant la reprise, après la reprise et à la fin.

**Docker (`nelyqor-deploy-check`, 126/126).** Service `essai` isolé, sans secret ni volume du moteur. API, moteur et Caddy injoignables. Cycles publiés, 14 portefeuilles, aucune erreur de source, vérification sans anomalie. Le premier passage a révélé que le volume `/essai` appartenait à root et faisait redémarrer le service en boucle ; c'est corrigé dans le Dockerfile.

## 6. Limites restantes

> **Version 2026.12** : trois de ces limites sont levées. Les compteurs sont conservés après redémarrage, la surveillance s'exécute chaque seconde via le ticker WebSocket, et les résultats sont affichés dans IA › Portefeuilles expérimentaux. Voir `docs/VERSION_2026_12.md`.

- **Pas de preuve de rentabilité.** Une demi-heure en direct prouve que le moteur fonctionne, pas que les méthodes sont bonnes. Le jugement demande des semaines de données futures comparées à HASARD avant frais. Aucune méthode ne doit être activée dans le portefeuille principal sur cette base.
- **Exécution simulée.** Elle se fait contre un instantané du carnet : pas de file d'attente, pas d'impact sur les cycles suivants, pas de latence d'ordre. Les stops ne sont vérifiés qu'une fois par cycle (60 s), alors qu'en réel ils se déclenchent à la milliseconde. Le glissement des stops est donc sous-estimé lors des chutes brutales.
- **Données en REST, pas en WebSocket.** Un carnet peut avoir jusqu'à ≈ 60 s d'âge entre deux cycles. Le seuil d'achat de 15 s est vérifié au moment de la lecture.
- **Compteurs du bilan remis à zéro au redémarrage.** Les achats, ventes et abstentions affichés sont comptés depuis le démarrage. Les bases conservent tout l'historique, qui fait foi pour le vérificateur.
- **Exécution différente de l'étude pour M1/M2.** En direct, l'exécution a lieu dans la minute qui suit la clôture, alors que l'étude retardait d'une barre.
- **Rien n'est encore affiché dans l'application.** Le service écrit `etat.json` dans son volume ; ni l'API ni la PWA ne le lisent encore.
- **Le service n'est pas démarré sur le serveur.** Il le sera seulement après votre validation et le déploiement.

## 7. Commit et contrôles

| Contrôle | Résultat |
|---|---|
| Suite complète locale | 1388 réussis, 1 ignoré, 1 échec attendu (xfail) |
| ruff / mypy (`backend`) | Aucun problème |
| `nelyqor-trading` (CI) | Réussi |
| `nelyqor-deploy-check` (Docker, 126 contrôles) | Réussi |
| `nelyqor-incident-check` | Réussi |
| `nelyqor-essai-direct` (vrai Bitvavo) | Réussi |

Branche `claude/new-session-cv44ga`. Rien n'est fusionné dans `main` et rien n'est déployé.
