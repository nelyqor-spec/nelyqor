# Version officielle 2026.12.0 — notes de version

**Statut.** Préparée sur la branche `claude/new-session-cv44ga`. **Rien n'est fusionné dans `main` et rien n'est déployé.** Le trading réel reste désactivé (`NELYQOR_REAL_TRADING_ALLOWED=false`) ; son activation exige toujours une commande signée du propriétaire.

Cette version regroupe les patchs **14.2**, **15** (15a, 15b, 15c et contre-expertise) et **16**, ainsi que les dernières modifications demandées avant la mise à jour officielle. Aucune connaissance, aucun historique, aucune transaction, aucune position et aucune archive n'est supprimé.

## 1. Nouveautés de cette version

### 1.1 Un seul portefeuille principal sur l'accueil
L'accueil n'affiche plus plusieurs portefeuilles. Une seule carte, **Mon portefeuille**, regroupe :

| Élément | Source |
|---|---|
| Capital total, capital initial, variation | Instantanés du moteur (`/api/portefeuilles`, portefeuille principal) |
| Capital disponible | Trésorerie du dernier instantané |
| Investissements en cours | Valeur des positions du dernier instantané, et la liste des positions ouvertes avec leurs protections |
| Bénéfices et pertes | Résultat total, dont réalisé et latent ; frais cumulés ; rendement |
| Graphique de performance | Valeurs réellement enregistrées (1H, 24H, 7J, 1M, MAX) ; aucun point inventé |
| Historique des investissements | Achats en cours et vendus, filtres de période, fiche détaillée |

Les alertes, l'état du robot, le niveau de risque et l'arrêt d'urgence restent sur l'accueil.

### 1.2 Portefeuilles expérimentaux : isolés, consultables dans l'onglet IA uniquement
- Le moteur d'essai (Patch 16, 14 portefeuilles de 100 € et 500 €) tourne en arrière-plan dans son propre service Docker, sans secret ni accès au moteur.
- L'API lit ses résultats en **lecture seule** (`essai_data:/essai:ro`, endpoint `/api/essai`, liste blanche de champs). Le moteur principal ne les lit jamais.
- Ils sont affichés uniquement dans **IA › Portefeuilles expérimentaux**. Ils ne sont **jamais additionnés** au portefeuille principal : ni au capital, ni aux résultats, ni au graphique (test : `test_api_essai_isole_et_non_additionne`).
- Les archives des portefeuilles adaptatifs (Patch 15a) passent de la page de détail à **IA › Archives**. Elles sont conservées intégralement.

### 1.3 Coopération des stratégies dans le moteur principal, sans double comptage
Le moteur principal utilise **un seul registre** et **une seule trésorerie**. Toutes les propositions d'achat, quelle que soit la stratégie, sont classées ensemble (`rang_opportunite`). Après chaque engagement, la trésorerie est décrémentée et les propositions suivantes sont réévaluées sur ce qui **reste**. Deux stratégies ne peuvent donc jamais dépenser le même euro (test : `test_deux_strategies_partagent_le_meme_capital_sans_double_comptage`).

**Passage « après validation ».** Une méthode du moteur d'essai n'entre **jamais** automatiquement dans le moteur principal. Il faut des semaines de résultats prospectifs qui battent le témoin HASARD avant frais, une revue, puis une décision explicite du propriétaire. Aucune méthode n'est déclarée rentable dans cette version.

### 1.4 Graphiques de toutes les cryptomonnaies en temps réel (WebSocket)
- Le service `graphiques` s'abonne au WebSocket **public** de Bitvavo, sans clé :
  - le **ticker** de tous les marchés EUR ;
  - les **bougies en formation** (1 min à 1 j) des marchés consultés et des plus échangés.
- Il écrit au plus une fois par seconde et par marché (`direct.json`, écriture atomique). Une bougie incohérente ou un carnet croisé est rejeté, jamais corrigé.
- L'API pousse les changements à l'application par WebSocket (`/api/direct/{marché}`) : session obligatoire, origine vérifiée, session revérifiée toutes les 30 s.
- La PWA fusionne la bougie en formation sans jamais reculer dans le temps. Une pastille indique l'état : « En direct », « Différé », « Reconnexion… » ou « Session expirée ». La reconnexion est automatique au retour au premier plan sur iPhone.
- CSP de Caddy : `connect-src 'self' wss://<domaine>`.
- Vérification contre le vrai Bitvavo en CI : `scripts/verifier_graphiques_direct.py` (workflow `nelyqor-essai-direct`).

### 1.5 Surveillance des investissements chaque seconde
- **Moteur principal.** Le flux WebSocket est analysé chaque seconde (`hf_seconde`). Un stop franchi **réveille immédiatement** la boucle de décision au lieu d'attendre le cycle suivant. Une position nouvellement ouverte est suivie par le flux sans attendre la resélection de 10 min.
- **Moteur d'essai.** Une surveillance s'exécute chaque seconde à partir du ticker WebSocket. Le carnet REST n'est lu que lorsqu'un stop est proche ou qu'un relèvement est possible. Sans flux, un repli REST a lieu toutes les 5 s. Le stop n'est jamais abaissé.
- « Lorsque les données le permettent » : un prix plus ancien que 2 s n'est pas utilisé, et un carnet périmé est refusé.

### 1.6 Compteurs et connaissances conservés après redémarrage
- Moteur d'essai : les compteurs (achats, ventes, stops, évaluations, signaux, abstentions, baisse maximale) sont persistés à chaque cycle. Le nombre de démarrages et la date du premier démarrage sont conservés (test : `test_compteurs_conserves_apres_redemarrage`).
- Moteur principal : l'apprentissage est persisté (`backend/strategies/persistance.py`, table `apprentissage`, état des observateurs), comme avant.

### 1.7 Mises à jour depuis l'iPhone avec Face ID (Patch 14.2)
Les clés d'accès WebAuthn permettent d'installer une mise à jour ou de revenir à la version précédente avec Face ID. L'agent de l'hôte revérifie la signature. Face ID n'est **pas** accepté pour activer le réel ni pour liquider : la phrase de signature reste exigée. Tests : `tests/test_patch14_2_passkeys.py` (21 réussis).

## 2. Contenu regroupé des patchs

| Patch | Apports principaux |
|---|---|
| 14.2 | Face ID (clés d'accès), mises à jour et retour arrière depuis l'iPhone, corrections d'authentification |
| 15a | Audit exportable sans secret ; arrêt et archivage vérifié des portefeuilles adaptatifs (aucun transfert, apprentissage conservé) ; corrections graphiques |
| 15 / 15b / 15c | Plateforme graphique isolée (historique depuis la première cotation) ; thèses rattachées aux ordres ; positions par horizon ; étude sur données réelles ; une seule politique financière ; horizons en observation |
| 16 | Classement des opportunités ; coût aller-retour exact ; stop reconstitué jamais abaissé ; moteur d'essai isolé (14 portefeuilles, 21 horizons, protections indépendantes, vérificateur) ; essais en direct sur le vrai Bitvavo |
| 2026.12 | Points 1.1 à 1.6 ci-dessus |

## 3. Sécurité inchangée
- Aucun ordre réel, aucun emprunt, aucun dépôt ni retrait. Aucune clé, aucun mot de passe et aucun accès serveur n'est modifié.
- Aucun seuil de validation financière n'est modifié. Les minimums Bitvavo sont respectés. Une position perdante n'est jamais renforcée et un stop n'est jamais abaissé.
- La séparation des services Docker est maintenue : le service d'essai a son propre réseau ; l'API ne lit les graphiques et l'essai qu'en lecture seule ; le moteur ne lit ni l'un ni l'autre.
- Les actualités ne sont pas branchées aux décisions actives.
- Les fichiers figés (`backend/research/*`, `backend/events/*`, `strategies/base.py`, etc.) ne sont pas modifiés.

## 4. Compatibilité, données, sauvegardes et retour arrière (vérification finale)

| Point | Vérification | Résultat |
|---|---|---|
| Schéma de la base du moteur | Base créée par la version en service (`main`), ouverte par 2026.12.0, rouverte par `main` (retour arrière), puis de nouveau par 2026.12.0 | Aucune table ajoutée ni perdue ; transactions identiques ; position, stop actif unique et trésorerie conservés ; aucune clé d'état ni connaissance perdue |
| Comptes et sessions (`api.db`) | Même aller-retour | Session existante toujours valide dans les deux sens, aucune reconnexion nécessaire |
| Agent de mise à jour de l'hôte | Syntaxe Python 3.11 (Debian 12) et import en mode isolé | Compatible ; Face ID vérifiable sans bibliothèque supplémentaire (Python pur) |
| Dépendances | `requirements.lock` fige désormais aussi les dépendances de Face ID (`cbor2`, `cryptography`, `pyOpenSSL`, `pyasn1`…) | Construction reproductible sur le serveur |
| Sauvegardes | Les portefeuilles expérimentaux sont ajoutés (copie SQLite cohérente, chiffrée, authentifiée, restaurée seulement si le service `essai` est arrêté, copie de sécurité préalable) ; facultatif, jamais bloquant | Test de sauvegarde et de restauration |
| Retour arrière | `scripts/mise_a_jour.sh --revenir` : la version précédente relit les données de la nouvelle ; les nouveaux volumes restent sur le disque | Vérifié (aller-retour ci-dessus) |
| Drapeau du réel | `compose.yaml` : uniquement `${NELYQOR_REAL_TRADING_ALLOWED:-false}` (condition exigée par `mise_a_jour.sh`) | Conforme |

Procédure d'installation pas à pas : **`docs/INSTALLATION_2026_12.md`**.

## 5. Limites connues
- Une simulation n'est pas un résultat réel. Aucune méthode n'est démontrée rentable.
- Les graphiques en direct dépendent du WebSocket public de Bitvavo. Sans flux, l'application l'indique (« Différé ») et garde les bougies clôturées.
- L'iPhone suspend les WebSocket en arrière-plan ; la reconnexion a lieu au retour au premier plan.
- Le service `essai` n'est démarré sur le serveur qu'au déploiement, après votre accord.

## 6. Contrôles
Voir le rapport de livraison (suite complète, ruff, mypy, CI `nelyqor-trading`, `nelyqor-deploy-check`, `nelyqor-incident-check`, `nelyqor-essai-direct`).
