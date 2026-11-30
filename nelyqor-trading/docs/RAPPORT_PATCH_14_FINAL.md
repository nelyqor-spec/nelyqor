# PATCH 14 final — trading adaptatif à court terme

Priorité : un robot adaptatif qui recherche des bénéfices nets réguliers sur des cryptomonnaies **établies** (cycle
investir → sécuriser → attendre en euros → réinvestir), et non un détecteur de nouvelles cotations. Ce document
complète `RAPPORT_PATCH_14.md`, qui couvre les sections 1 à 12 du PATCH 14.

## 1. Présence des patchs 10 à 14 dans la branche finale

`claude/new-session-cv44ga` part de `main` (1b1dd00, fusion de la demande n° 9). Elle contient donc tous les patchs
antérieurs, plus les commits suivants :

| Patch | Commits |
|---|---|
| 10 | d6de755, 8402943 (déjà dans `main`) |
| 11 | 297af26 (déjà dans `main`) |
| 12 | fac009d |
| 13 | 6cd9f85 |
| 14 et corrections | de 28d1397 jusqu'au dernier commit de la branche |

Leurs tests (`tests/test_patch10*` à `tests/test_patch14*`) passent tous dans la suite complète.

## 2. Audit et réorganisation des stratégies (aucune suppression aveugle)

| Module | Rôle | Décision | Justification |
|---|---|---|---|
| `strategies/base.py` : momentum, cassure, retour à la moyenne, tendance, swing, rebond | Stratégies actives du moteur (bougies 1 h), filtrées par la validation statistique du moteur | **Conservées, inchangées** | Fichier figé ; seules les stratégies validées par le moteur passent des ordres fictifs ; comparées dans l'étude (« robot actuel ») |
| `base.py` : EventTrading, Hybrid, ModelStrategy, Filtered | Laboratoire et recherche (`run_lab`, `research_phase3`, `prospective`) | **Conservées (laboratoire)** | Utilisées par les études figées ; non câblées au moteur |
| `strategies/court_terme.py` (rebond confirmé, repli haussier, fausse cassure, cassure avec volume) | Laboratoire (`etude_court_terme`) | **Conservées (laboratoire)** | Résultats des études précédentes conservés ; leurs idées sont reprises dans les configurations adaptatives |
| `strategies/evenementiel.py` (nouvelles cotations) | Opportunity Radar | **Isolée, secondaire, observation** | Études : non rentable (−1,4 % à −2,8 % par opération) ; budget et comptabilité séparés |
| `strategies/anticipation.py` (3 entrées à la seconde) | Radar, nouvelles cotations | **Isolée, observation** | Études : non rentable ; conservée pour l'apprentissage prospectif |
| `execution/sortie_dynamique.py` | Sorties dynamiques, rachat, exposition, fiches d'apprentissage | **Conservé, mutualisé** | Seule amélioration mesurée (+0,1 point par opération, IC positif) ; désormais utilisé aussi par l'approche adaptative |
| `strategies/adaptative.py` + `adaptatif_direct.py` | **Nouvelle approche adaptative** | **Expérimentale (observation)** | Voir les sections 3 à 6 |

Mutualisation des données :
- un seul flux WebSocket et une seule analyse à la seconde (`AnalyseurHF`) alimentent tous les observateurs ;
- les bougies 1 min servent au régime et aux configurations, la photo à la seconde aux sorties ;
- l'observateur d'anticipation garde ses propres agrégats, mais uniquement pour les marchés sous surveillance du Radar.

Aucun fichier n'est supprimé : les modules non rentables sont **isolés** (observation, sans ordre) et leurs résultats
d'étude restent dans `reports/` et dans les rapports.

## 3. Ce qui a été construit

- **Coûts** (`adaptative.couts`) : frais applicables (taker 0,25 %), spread compté une seule fois par aller-retour et
  glissement selon la taille de l'ordre rapportée au volume par minute.
  - En direct, le prix d'achat est l'ask et le prix de vente le bid : le demi-spread y est déjà compris, il n'est donc
    pas ajouté une seconde fois.
  - Le maker (0,15 %) est seulement comparé dans l'étude, comme une hypothèse optimiste : l'exécution d'un ordre limite
    n'est pas garantie.
- **Classification du marché** : haussier, baissier, latéral, fortement volatil, faiblement liquide, retournement
  potentiel. Le robot n'achète jamais en marché volatil, peu liquide ou indéterminé.
- **Configurations d'achat** : début de tendance, reprise après baisse, rebond sur support, cassure de résistance avec
  volume, retour à la moyenne en marché latéral. Toutes refusent un mouvement déjà trop étendu.
- **Apprentissage sans anticipation** : chaque signal est suivi virtuellement jusqu'à sa sortie. Un achat n'est
  autorisé que si, pour la même configuration dans le même régime, au moins 30 résultats passés montrent une espérance
  nette positive (borne basse > 0). Sinon, le robot **reste en euros**.
  - Le rachat suit la même règle : il compare l'espérance d'un rachat à celle de rester en euros, sans exiger un prix
    plus bas.
  - Il n'y a aucune durée minimale de détention ou d'attente.
- **Sorties** :
  - stop selon la volatilité, jamais abaissé ;
  - sortie dynamique sur retournement confirmé ;
  - « potentiel insuffisant » après 2 h de stagnation ;
  - durée maximale de 4 h.
- **Sélection des marchés** : un score combine la liquidité, le spread, le mouvement exploitable face aux coûts et la
  longueur de l'historique.
  - Le flux WebSocket donne la priorité aux positions détenues, puis aux marchés sous surveillance, puis aux marchés
    établis les mieux notés.
  - Les marchés sans données suffisantes sont signalés explicitement.
- **Observation en direct** : décisions chaque minute et sorties chaque seconde, sur deux portefeuilles virtuels de
  100 € et 500 € (minimum Bitvavo de 5 €, au plus 5 positions, aucun doublon, aucune décision sur des données de plus
  de 10 s).
  - Chaque achat, vente et rachat est journalisé dans `opportunites` (origine `adaptatif/100` ou `adaptatif/500`).
- **Interface** : onglet IA → « Trading adaptatif et Radar ». Pour chaque marché, l'écran montre :
  - le régime détecté et la décision (acheter, attendre en euros, vendre, racheter) avec ses raisons ;
  - la rentabilité nette estimée et le coût d'un aller-retour ;
  - le badge **expérimental**.
- **Correctif de sécurité** : un échec de réauthentification renvoie maintenant 403 (« session conservée ») au lieu de
  401. L'application affichait à tort « session expirée » et déconnectait l'utilisateur. La sécurité est inchangée :
  l'action reste refusée et la tentative est auditée.

## 4. Fonctionnalités réellement actives et expérimentales

**Actives (inchangées)** :
- stratégies validées du moteur sur le portefeuille fictif, avec leurs protections ;
- Guardian, minimums Bitvavo, protections des petites positions (PATCH 13) ;
- analyse à la seconde ;
- interface et mises à jour.

**Expérimentales (observation, aucun ordre)** :
- trading adaptatif (portefeuilles virtuels) ;
- sorties dynamiques et vente préventive ;
- réinvestissement ;
- recommandation d'exposition globale ;
- les 3 méthodes d'anticipation ;
- stratégie événementielle et Opportunity Radar.

**Trading réel** : désactivé. Aucune activation automatique.

## 5. Résultats financiers (étude `nelyqor-etude-adaptative`, 30/11/2026)

**Données** :
- 15 cryptomonnaies établies et liquides : BTC, ETH, XRP, SOL, ADA, HYPE, NEAR, PEPE, SUI, WLD, TAO, TRUMP, ICNT, LINK,
  QNT ;
- critères : plus d'1 M€ échangés sur 24 h, spread ≤ 0,25 %, plus d'un an d'historique, stablecoins exclus ;
- 120 jours de bougies 1 min réelles : 30 jours d'apprentissage seul, puis **étude** (49 jours) et **inédites**
  (41 jours) ;
- conditions rencontrées : 36 jours haussiers, 26 baissiers, 58 latéraux.

**Méthode** :
- coût par ordre mesuré de 0,33 % (BTC) à 0,84 % (ICNT), moyenne 0,51 % (taker, demi-spread actuel, glissement) ;
- capital et risque identiques pour toutes les configurations (25 % et 1 % de risque par position, au plus 5 positions,
  minimum 5 €) ;
- aucune anticipation : apprentissage uniquement sur les résultats déjà sortis.

Résultats en % du capital, « étude → inédites ». Les pourcentages sont identiques à 100 € et à 500 € ; en euros :

| Configuration | Rentabilité nette | 100 € | 500 € | Transactions | Taux de réussite | Perte max. | Durée moy. |
|---|---|---|---|---|---|---|---|
| Robot actuel (stratégies 1 h) | −7,4 % → −13,2 % | −7,44 € → −12,35 € | −37,21 € → −61,74 € | 35 → 13 | 17 % → 15 % | −13 % → −13 % | 38 h → 28 h |
| Achat-conservation | **+47,8 % → −26,4 %** | +47,16 € → −38,92 € | +235,81 € → −194,59 € | 15 positions | — | −13 % → −28 % | toute la période |
| Sorties dynamiques | −3,4 % → −3,3 % | −3,40 € → −3,16 € | −16,99 € → −15,82 € | 16 → 18 | 31 % → 39 % | −5 % → −4 % | 3,6 h → 3,0 h |
| Dynamiques + rachat | −3,3 % → −4,0 % | −3,29 € → −3,90 € | −16,45 € → −19,49 € | 16 → 18 (3 cycles) | 31 % → 39 % | −5 % → −5 % | 3,8 h → 3,6 h |
| **Adaptative complète** | **0 % → 0 %** | 0 € → 0 € | 0 € → 0 € | **0** (reste en euros) | — | 0 % | — |
| Adaptative, hypothèse maker | 0 % → 0 % | 0 € | 0 € | 0 | — | 0 % | — |

Aucun résultat n'est significativement positif : l'IC à 95 % du rendement quotidien contient 0 ou est négatif pour
toutes les configurations qui négocient.

**Apprentissage de l'approche adaptative** : 15 000 signaux suivis virtuellement sur toute la fenêtre.

| Configuration d'achat | Régime | Signaux | Net moyen | Gagnants |
|---|---|---|---|---|
| Retour à la moyenne | latéral | 6 664 | −0,94 % | 14 % |
| Rebond sur support | latéral | 4 264 | −0,89 % | 12 % |
| Cassure de résistance | latéral | 2 191 | −0,79 % | 20 % |
| Cassure de résistance | haussier | 1 054 | −0,88 % | 20 % |
| Début de tendance | haussier | 2 120 | −0,92 % | 16 % |
| Reprise après baisse | baissier | 1 293 | −0,89 % | 15 % |
| Reprise après baisse | latéral / retournement | 125 | −0,70 % / −1,15 % | 17 % / 8 % |

**Lecture honnête.**
1. **Aucune configuration n'est rentable.** Sur des cryptomonnaies établies, les mouvements de quelques minutes à
   quelques heures sont en moyenne **plus petits que le coût d'un aller-retour** (0,7 à 1,7 %). Chaque configuration
   adaptative perd entre 0,7 % et 1,2 % par signal, avec seulement 8 à 20 % de gagnants.
2. **L'approche adaptative a fait ce qu'elle doit faire : elle est restée en euros.** L'apprentissage n'a jamais trouvé
   d'espérance nette positive, donc elle n'a rien acheté. Son 0 % vient de l'**absence de transactions**, pas d'une
   rentabilité.
   - C'est mieux que le robot actuel (−13 % sur les données inédites) et que l'achat-conservation (−26 % sur les données
     inédites).
   - **Ce n'est pas une stratégie rentable.**
3. Les **sorties dynamiques** réduisent nettement les pertes du robot actuel : −3,3 % au lieu de −13,2 % sur les données
   inédites, perte maximale −4 % au lieu de −13 %. C'est cohérent avec les études précédentes, mais cela reste
   **perdant**.
4. Le **rachat** n'apporte rien de mesurable : seulement 3 cycles, résultat identique ou un peu moins bon.
5. L'**achat-conservation** dépend entièrement de la tendance du marché : +48 % en phase haussière, −26 % en phase
   baissière.
6. L'hypothèse **maker** (frais 0,15 %) ne suffit pas non plus : aucun achat autorisé.

**Conséquence** : l'approche adaptative reste **expérimentale, en observation**. Elle apprend en direct sur les
portefeuilles virtuels. Elle n'achètera, et seulement de manière virtuelle, que lorsqu'une configuration aura montré
une espérance nette positive sur au moins 30 résultats passés. Aucune activation sans votre validation.

## 6. Tests techniques

- 994 tests passent, dont les nouveaux tests du trading adaptatif :
  - coûts sans double comptage ;
  - absence d'anticipation ;
  - régimes ;
  - apprentissage qui reste en euros ;
  - portefeuille : minimum 5 €, aucun achat ni vente dupliqués ;
  - marchés aux données insuffisantes signalés.
- Nouveau test : un échec de réauthentification ne déconnecte plus.
- ruff et mypy (112 fichiers) sont propres.
- Les contrôles automatiques `nelyqor-trading` et `nelyqor-deploy-check` passent.

## 7. Limites restantes

- **Biais du survivant** : les marchés sont choisis selon leur liquidité actuelle.
- **Fenêtre courte** : 120 jours, un seul cycle haussier puis baissier.
- **Glissement modélisé, non mesuré** : le carnet historique est indisponible. Le spread vient d'un relevé instantané.
- **Données à la seconde non testables sur l'historique** pour les marchés établis (pression, carnet). Elles ne servent
  qu'aux sorties en direct.
- **Ordres maker** : comparés seulement de façon optimiste ; leur exécution n'est pas simulée.
- **Rachat du robot actuel** : la règle de rachat exige un prix plus bas. L'approche adaptative, elle, rachète selon
  l'espérance, comme demandé.
- **Vue globale** : l'exposition et les corrélations ne sont utilisées que comme recommandations.
- **Apprentissage en direct** : il repart de zéro à chaque redémarrage du moteur, car il n'est pas encore persistant.
  Le robot reste donc en euros au moins le temps d'accumuler 30 résultats par configuration.

## 8. Dernière correction avant déploiement : apprentissage persistant

**Modifications**
- **Migration v4** de `engine.db` : nouvelle table `apprentissage`, une ligne par résultat, avec un identifiant unique.
  - Sources enregistrées : signaux de l'approche adaptative, comparaisons des sorties dynamiques, fiches de vente, et
    méthodes d'anticipation.
  - Chaque ligne conserve la configuration testée, le marché, le résultat net, la réussite ou l'échec, et les détails.
  - `INSERT OR IGNORE` et un contrôle en mémoire garantissent qu'**aucune observation n'est comptée deux fois**, même après
    plusieurs reprises.
- **État courant** (portefeuilles expérimentaux de 100 € et 500 €, positions virtuelles, suivis, surveillance après vente,
  exposition) : instantané écrit dans `kv` (`observateurs_etat`) à chaque cycle du moteur, puis relu au démarrage.
- **Restauration automatique** au démarrage du moteur, après un redémarrage, une panne ou une mise à jour. Elle n'est
  jamais bloquante : une donnée illisible est ignorée et signalée dans le journal.
- **Signaux virtuels en cours** au moment de l'arrêt : **non restaurés**. Leur trajectoire est interrompue, et les
  compléter inventerait des résultats (règle : ne jamais reconstituer ce qui a été manqué).
- **Sauvegardes** : ces données sont dans `engine.db`, déjà sauvegardée et chiffrée par `scripts/sauvegarde_auto.sh`.
  Elles sont donc incluses automatiquement.
- **Seuils de validation inchangés** : au moins 30 résultats et une borne basse positive. Un test le vérifie.
- **Statistiques conservées** par source et par configuration : `persistance.statistiques()` (nombre, moyenne,
  réussites, échecs, période).
- **Études financières** : les workflows passent en lancement **manuel uniquement**. Aucune nouvelle étude n'est lancée
  automatiquement.

**Tests ajoutés** (`tests/test_patch14_persistance.py`) :
- restauration complète après redémarrage : apprentissage, portefeuilles, positions suivies, surveillance après vente,
  fiches d'anticipation ;
- aucun doublon après trois reprises successives ;
- seuils inchangés ;
- migration d'une base au schéma actuellement déployé (v3, avec des données) vers v4, sans perte ;
- copie de sauvegarde contenant l'apprentissage ;
- signaux en cours non reconstitués ;
- moteur réel : sauvegarde pendant un cycle, restauration dans un nouveau moteur, doublon refusé, trading réel désactivé.

**Vérification globale** : 1 001 tests, couvrant les patchs 1 à 14 et la non-régression, plus ruff et mypy (113 fichiers).

**Compatibilité avec le serveur** : la migration v4 ne fait qu'ajouter une table. Les tables existantes (positions,
transactions, capital fictif, historiques, opportunités) ne sont pas touchées. Le retour à la version précédente reste
possible : l'ancienne version ignore simplement la nouvelle table.
