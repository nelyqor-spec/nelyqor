# Rapport — mise à jour « Stratégies »

Branche `claude/strategies-profils`, partie de `main` = `9dcde1b`. **Rien n'est fusionné ni déployé.** Le trading réel
reste verrouillé (`NELYQOR_REAL_TRADING_ALLOWED:-false`, 2 occurrences inchangées dans `compose.yaml`).

## 1. Audit du code avant développement

| Constat | Gravité | Suite donnée |
|---|---|---|
| A1. `learning/bilan.py` : le rendement de la simulation se calculait par `dernier capital / 100 € − 1`. Un apport de capital fictif serait apparu comme un **gain**, et aurait masqué la baisse maximale. | Bloquant pour le point 4 | Corrigé : avec des apports, le rendement se rapporte au capital apporté et la baisse maximale se mesure sur un indice neutre aux apports (méthode TWR). Sans apport, le calcul reste identique (vérifié par test). |
| A2. Le simulateur papier ne connaît que le capital de départ ; il est seulement reconstruit depuis le journal au redémarrage. | Bloquant pour le point 4 | L'apport crédite aussi le simulateur (`external_deposit`), puis la reconstruction au redémarrage le reprend (test). |
| A3. L'objectif J(f) (log-croissance − CVaR − incertitude) refuse la plupart des signaux : une espérance de +5 % par trade ne suffit pas sur les données de test. | Constat, pas un défaut | C'est le comportement d'origine, et il explique une bonne part de l'inactivité du robot. Il est conservé tel quel pour Équilibré ; les profils font varier ces pénalités. L'onglet affiche désormais ce motif. |
| A4. Les raisons de refus n'existaient qu'en texte libre, par marché ; aucune vue d'ensemble « pourquoi le robot ne fait rien ». | Manque | Explication par cycle, avec refus regroupés par motif (§ 3). |
| A5. L'API calculait déjà les apports nets et le TWR de `/api/portfolio` en tenant compte des flux externes. | — | Réutilisé sans modification. |
| A6. Le moteur ne lit pas les actualités (isolation testée). | Contrainte | Conservée. Le filtre actualités est évalué par le laboratoire seulement (§ 4). |

Aucun fichier figé n'est modifié (`backend/research`, `backend/events`, `strategies/base.py`, `data/store.py`,
`data/resample.py`, `features/indicators.py`, `models/regime.py`, scripts et rapports prospectifs) : vérifié par
`git diff --name-only` et par `tests/test_gel_dependances.py`. Ces modules sont seulement **importés**.

## 2. Profils de stratégie (onglet Stratégies)

Fichier `backend/portfolio/profils.py`. Un profil ne règle **que** la sélectivité et la taille des NOUVELLES entrées
de la **simulation**.

| Paramètre | Prudent | Équilibré (= origine) | Dynamique | Agressif |
|---|---|---|---|---|
| Exigence k (borne basse = moyenne − k·erreur type) | 2,5 | 2,0 | 1,5 | 1,0 |
| Plafond de position (base) | 0,30 | 0,5 | 0,6 | 0,7 |
| Pénalité CVaR λ / incertitude γ | 0,2 / 0,75 | 0,1 / 0,5 | 0,07 / 0,35 | 0,05 / 0,25 |
| Part de Kelly | 0,15 | 0,25 | 0,35 | 0,5 |
| Perte de stress max par position | 3 % | 5 % | 6,5 % | 8 % |
| Réserve d'euros / exposition max | 30 % / 60 % | 10 % / 90 % (bornes immuables) | idem | idem |
| Refus | risque > 60/100, régime baissier | — | — | — |

Ce qui ne change jamais, quel que soit le profil :
- les sorties, les stops déjà posés et les protections chez l'échange ;
- les bornes immuables (`hard_limits.json`), puis le contrôle du Guardian ;
- l'exigence d'une espérance nette **positive** après frais, écart de prix et incertitude : aucun profil ne force de
  transaction ;
- le mode réel, qui reste sur les paramètres d'origine.

Application immédiate : la commande `set_profile` est prise par le moteur au début du cycle. Elle remet le minuteur
de décision à zéro, et la décision a donc lieu dans le même cycle. Un test vérifie qu'un cycle commençant 1 s après
le précédent décide quand même. Chaque changement est inscrit dans l'audit et dans l'historique des profils.

## 3. Comprendre le fonctionnement du robot

Le module `backend/analyse/explication.py` est publié à chaque cycle (`robot_explication`, servi par `/api/robot`).
Il contient :
- les cryptos **surveillées**, **éligibles** et **analysées**, ainsi que les motifs de non-éligibilité ;
- les **opportunités** (signal émis par une stratégie) : statut achetée ou refusée, motif, risque, gain prudent ;
- **pourquoi** : achat, vente (raison exacte, stop, invalidation, durée), positions conservées, ou inactivité
  (« aucun signal… le robot reste inactif plutôt que de forcer une transaction ») ;
- les **refus par motif** : avantage insuffisant, risque l'emporte, historique insuffisant, profil, filtre, minimum
  Bitvavo, trésorerie, bornes, données, état du robot ;
- le **risque estimé** : exposition et son niveau, risque moyen des signaux (score expérimental, pas une probabilité) ;
- les **horaires** : dernière analyse, prochaine analyse (≈ 60 s, « suspendue » si le disque est plein) et prochaine
  bougie horaire.

## 4. Intelligence et apprentissage

**Trois piliers** (`backend/analyse/piliers.py`), recalculés une fois par bougie et par crypto, et visibles en
touchant une crypto :
1. **Technique** : moyennes 50/200, MACD, RSI, ADX, Bollinger, cassure 48 h, régime.
2. **Statistique** : volatilité et son rang dans l'historique propre, z-score, autocorrélation avec seuil de
   significativité, queues épaisses, CVaR 95 %, baisse depuis le plus haut.
3. **Historique propre** : signaux passés de chaque stratégie sur cette crypto (non chevauchants, après frais) et
   transactions de la simulation sur cette crypto.

Les piliers n'interviennent **pas** dans les décisions actives.

**Filtres dérivés** (`backend/analyse/filtres.py`) : technique, statistique, historique, trois piliers réunis, et
actualités (laboratoire seulement). Leurs seuils ont été fixés à l'avance. Ils sont **causaux** : un test vérifie que
le masque à la bougie t est identique, que l'on connaisse ou non les bougies suivantes. Ils ne peuvent que **retirer**
des entrées : un autre test vérifie qu'ils n'en ajoutent jamais et ne touchent jamais une sortie.

**Activation d'un filtre** : l'API la refuse (409) si le laboratoire n'a pas validé le filtre. Une activation ne
concerne que la simulation et doit être demandée par vous ; la retirer est toujours possible.

**Laboratoire isolé** : nouveau service `laboratoire`, sans secret ni accès au moteur, aux commandes ou à
l'affichage. Il a son propre réseau ; les actualités sont montées en lecture seule. Le moteur ne lit jamais son
rapport.

Chaque jour, il :
- télécharge les bougies 1 h publiques de Bitvavo (20 marchés EUR les plus liquides, 540 jours) ;
- rejoue chaque stratégie, avec ou sans chaque filtre, sur la **dernière moitié** de l'historique (période
  d'évaluation), avec le simulateur figé : frais 0,25 %, glissement 10 pb, latence d'une bougie, stops ATR.

Critère de validation, fixé à l'avance :
- borne basse de l'IC95 (bootstrap par blocs) de la différence journalière supérieure à 0 ;
- baisse maximale pas pire de plus de 5 points ;
- résultat net positif après frais ;
- au moins 30 transactions et 90 jours.

Le filtre **actualités** est évalué au moment exact de la réception de chaque actualité négative par le robot, sans
information future. Il compare l'issue nette des entrées qu'il aurait retirées à celle des entrées conservées. Il
exige au moins 30 entrées concernées.

**Retour d'expérience** (`backend/analyse/retour.py`) : chaque transaction terminée est comparée à ce que la stratégie
annonçait lors de l'achat, avec z = (résultat − espérance) / écart-type. Les catégories sont :
- réussite, ou réussite avec chance probable ;
- **perte normale** (z ≥ −2) : l'aléa prévu par la stratégie, *pas une erreur* ;
- perte anormale, avec sa cause probable : erreur d'exécution, glissement au stop, ou hypothèse invalidée.

Les leçons sont affichées. **Aucune stratégie active n'est modifiée automatiquement.** L'apprentissage existant (en
ombre) est conservé.

## 5. Capital de simulation

`add_sim_capital` inscrit un flux « dépôt » identifié, en simulation seulement, entre 1 € et 100 000 € par apport et
1 000 000 € au total. Il crédite aussi le simulateur et force un instantané pour couper la sous-période du TWR.

Tests à l'appui :
- rien n'est effacé : exécutions, instantanés et historique restent ;
- le bénéfice de trading est inchangé par l'apport ;
- les apports nets augmentent du montant ajouté ;
- l'apport est conservé après un redémarrage.

L'API exige une confirmation explicite et un jeton CSRF.

## 6. Sécurité

- Le réel n'est pas touché : pas de profil, pas de filtre, pas d'apport côté réel (tests sur le code et en Docker).
- Les notifications sont inchangées : `notify/` n'est pas modifié et la suite existante passe.
- Les données existantes sont préservées : aucune migration de schéma, seulement de nouvelles clés `kv`, des lignes
  `external_flows` (simulation) et un nouveau volume `laboratoire_data`.
- Les nouvelles commandes passent par le canal existant : session, CSRF, prise unique par le moteur, expiration à
  10 min, audit.
- Le laboratoire est isolé par son réseau et ses montages, ce que vérifie `deploy_check.sh`.
- Le VPS n'est pas modifié.

## 7. Tests

| Suite | Résultat |
|---|---|
| pytest (local) | **849 réussis** : 820 existants et 29 nouveaux (`tests/test_maj_strategies.py`) |
| ruff, mypy (100 fichiers) | aucune erreur |
| Rendus iPhone 13 et iPhone SE, thèmes sombre et clair (mode démo) | aucun débordement, aucune erreur JavaScript |
| CI GitHub (pytest, Docker, incidents, e2e PWA) | voir le message de remise (liens) |

Ajouts aux vérifications Docker (`deploy_check.sh`) :
- laboratoire en marche, sans secret ni base du moteur ; actualités en lecture seule ; réseau isolé ;
- rapport lu par l'API ;
- explication publiée, profil Équilibré par défaut ; profil Prudent appliqué par le moteur ; profil inconnu refusé
  (422) ;
- apport de +50 € compté comme apport ; apport sans confirmation refusé (422) ;
- filtre non validé refusé (409) ;
- réel toujours verrouillé.

Le parcours iPhone (`e2e_pwa.cjs`) ajoute l'onglet Stratégies : sections présentes, changement de profil traité par
le moteur, montant invalide refusé, bouton STOP présent sur chaque onglet.

## 8. Limites et anomalies connues

1. **Aucun profil ni filtre n'est validé statistiquement.** Un profil plus offensif peut perdre davantage ; c'est
   affiché dans l'application.
2. **Les profils ne sont pas rejoués par le laboratoire** : le simulateur figé ne reproduit pas le dimensionnement du
   moteur. Leur effet se mesurera en simulation dans la durée.
3. **Le hors-échantillon est partiel** : les stratégies d'origine ont été conçues (phases 3-4) sur un historique qui
   recouvre la période d'évaluation. Seul l'effet des filtres, nouveaux et à seuils fixés a priori, y est hors
   échantillon. Les transactions postérieures à la version des paramètres (25/11/2026) sont isolées sous l'intitulé
   « prospectif ».
4. **Le filtre actualités ne peut pas être validé avant plusieurs mois** : le journal ne couvre que la période de
   collecte du service `news`, et l'application l'indique (« données insuffisantes »).
5. **Les motifs de refus sont classés à partir du texte des raisons.** Si une raison est reformulée, elle peut tomber
   en « autre motif » ; le texte exact reste affiché.
6. **Le retour d'expérience dépend des décisions conservées 90 jours.** Au-delà, la transaction est classée « référence
   indisponible ».
7. **Le premier passage du laboratoire sur le VPS** télécharge environ 200 fenêtres de bougies publiques (quelques
   minutes) et occupe jusqu'à 0,5 CPU et 900 Mo de mémoire en priorité basse, une fois par jour.
8. **Même dans le profil Agressif, le robot peut rester longtemps inactif** : l'exigence d'un gain net positif après
   frais est maintenue, et aucune transaction n'est forcée.

---

# Complément — Actualités intégralement en français (finalisation)

## 9. Traduction française, sans abonnement

- **Moteur** : modèle libre Argos Translate anglais → français (paquet `translate-en_fr` 1.9, format CTranslate2,
  segmentation SentencePiece). Il est exécuté **localement** par le service `news` avec les bibliothèques libres
  `ctranslate2` 4.7.1 et `sentencepiece` 0.2.3. Aucun texte n'est envoyé à un service tiers, et il n'y a ni clé ni
  abonnement.
- **Dépendance externe unique** : le fichier du modèle (65 472 327 octets), téléchargé **une fois** depuis
  `https://argos-net.com/v1/translate-en_fr-1_9.argosmodel` et conservé sur le volume `news_data`.
  - Son empreinte sha256 `3a65ed83…797b4` est épinglée dans le code et vérifiée avant tout usage ; un fichier
    différent est refusé.
  - En cas d'indisponibilité, les actualités restent en version originale (« VO »), avec un nouvel essai 6 h plus
    tard.
  - Un miroir est possible avec `NELYQOR_MODELE_TRADUCTION_URL` (la même empreinte reste exigée). La désactivation
    se fait avec `NELYQOR_TRADUCTION=0`.
- **Cache persistant** (`/news/traductions.db`, SQLite, 50 000 entrées au plus) : un texte n'est jamais traduit deux
  fois, même après un redémarrage.
- **Rien n'est inventé** : chaque traduction passe un contrôle de fidélité. Elle est **rejetée**, et l'original
  affiché, si :
  - un nombre ou un montant de la source est absent ;
  - la longueur est incohérente ;
  - une répétition tourne en boucle ;
  - le texte est vide.

  Sans traduction valide, aucun résumé n'est produit. Une panne du moteur ne bloque jamais la publication.
- **Ce qui est traduit** : titres et extraits. Les articles français (Cryptoast, Journal du Coin, Google
  Actualités FR, AMF) restent tels quels. Les autres langues sont affichées en original, marquées comme telles.
- **Résumé en français (2 à 4 lignes)**, construit uniquement à partir de l'extrait traduit et des constats calculés :
  cryptos concernées, impact potentiel avec sa raison, fiabilité.
- **Dates** : la date de publication déclarée par la source et la date de récupération par le robot sont affichées
  séparément. Si la date de publication est inconnue, l'application l'indique.
- **Lien** : le lien vers l'article original est conservé, en HTTPS seulement.

## 10. Pertinence

| Règle | Effet |
|---|---|
| Rapport aux cryptos | Gardé si une crypto ou un terme propre aux cryptos est cité, avec une recherche par mot entier (« whether » ne déclenche pas « ether ») ; les communiqués officiels macroéconomiques sont gardés en « contexte » ; le reste est écarté. |
| Doublons | Titres semblables à 60 % ou plus regroupés ; le plus ancien est gardé et les éditeurs sont cumulés. |
| Obsolescence | Écarté si la date de publication a plus de 72 h. |
| Impact | Haussier, baissier, neutre ou indéterminé, déduit de mots-clés d'événements (en anglais et en français). En cas de signaux contradictoires, le résultat est « indéterminé », jamais un choix arbitraire. |
| Confiance | Aucun niveau de confiance ni aucun score n'est attribué. |
| Fiabilité | « Source officielle » et « corroborée par N éditeurs indépendants » sont deux constats distincts ; une source unique est signalée. |
| Classement | Par importance (élevée, moyenne, faible), puis du plus récent au plus ancien. |

Les actualités restent **sans effet sur les décisions de trading** : un test vérifie que le moteur ne les importe
pas, et le service reste isolé sur son propre réseau, sans secret.

## 11. Affichage

- Les cartes sont compactes : 81 px chacune une fois repliées (mesuré sur iPhone 13 et
  iPhone SE).
- Chaque carte affiche :
  - le titre en français (deux lignes au plus) ;
  - l'impact ;
  - un point indiquant l'importance ;
  - la source, l'âge et les cryptos ;
  - le marqueur « VO » si le texte n'est pas traduit.
- Toucher une carte la déplie sur place et affiche :
  - le résumé, l'impact et sa raison, la fiabilité et les constats ;
  - les deux dates ;
  - l'état de la traduction et le titre original ;
  - le lien vers l'article.
- Filtres : Toutes, Importantes, Baissières, Haussières, Mes cryptos.
- **Cache du navigateur** :
  - CSS et JS sont versionnés (`?v=` identique dans `index.html`, dans les imports de `app.js` et dans le service
    worker, vérifié par test) ;
  - Caddy envoie `Cache-Control: no-cache` pour le HTML, le JS, le CSS, le service worker et le manifeste ;
  - le service worker change de nom de cache à chaque version.

  Il n'y a donc plus de mélange entre anciennes et nouvelles versions des fichiers.

## 12. Limites restantes (actualités)

1. **Qualité de traduction** : celle d'un modèle compact hors ligne. Les termes financiers sont parfois mal rendus :
   le workflow a traduit « spot Ether ETF » par « emplacement Ether ETF ». Le contrôle de fidélité protège des
   chiffres faux ou des inventions, pas d'une tournure maladroite. L'application signale toujours « traduction
   automatique » et donne accès au titre original.
2. **Règles d'impact par mots-clés** : utiles et transparentes, mais limitées (ironie, négation, contexte). Un impact
   reste « potentiel ».
3. **Détection de langue** : elle repose sur des mots-outils. Un titre très court peut être classé « inconnue » ; il
   est alors soumis au traducteur anglais, puis au contrôle de fidélité.
4. **Premier démarrage** : il faut l'accès sortant du VPS vers `argos-net.com`, une seule fois, puis environ 150 à
   300 Mo de mémoire pour le service `news` (limite portée à 700 Mo, 0,5 CPU).

---

# Complément — trois patchs du moteur

Le détail chiffré et la commande de diagnostic en lecture seule pour le VPS sont dans `docs/DIAGNOSTIC_MOTEUR.md`.

**PATCH 1 — moteur (commit distinct)**
- Historique de décision : 500 → 3000 bougies, relues depuis la base du moteur et complétées une fois par marché.
- Ordres limités papier : remplissage pessimiste quand le carnet atteint le prix limite, borné par la taille
  affichée (avant : jamais remplis).
- Test de bout en bout isolé :
  - opportunité, puis achat limité, puis remplissage ;
  - stop confirmé, puis vente au stop ;
  - trésorerie, frais et résultat réalisé exacts ;
  - notifications.

**PATCH 2 — prudence (commit distinct)**
- Krachs pondérés par leur probabilité mesurée : 2 fois la fréquence pour −35 %, la fréquence mesurée pour −10 %.
  Seule la part absente de l'historique est ajoutée.
- Pénalité d'incertitude exprimée en rendement (γ × erreur type × f).
- Profils comparés sur les mêmes données : test, et rejeu sur données réelles.
- Inchangés : l'exigence d'un gain net prudent positif, les bornes immuables, les stops, le Guardian et le mode
  réel.

**PATCH 3 — intelligence**
- Lecture sur trois horizons : heures, environ 4 h, jours.
- Objectifs de prix et potentiel après frais (pessimiste, médian, favorable), tirés des issues passées de la stratégie
  sur la crypto. Ils servent à l'affichage et au journal seulement.
- Deux nouvelles hypothèses de laboratoire, causales et évaluées sur données inédites :
  - « régime favorable », issue des pertes « hypothèse invalidée » ;
  - « tendance longue », qui combine plusieurs horizons.
- Aucune activation sans validation par le laboratoire et sans votre choix ; jamais dans le mode réel.

**Limites restantes**
- Sur les 30 derniers jours réels, aucun profil n'aurait acheté : les stratégies actives n'y montrent pas d'avantage
  net suffisant. C'est un constat, et il ne doit pas être contourné.
- Le rejeu exécute au marché à l'ouverture suivante. Il ne modélise ni le choix entre ordre limité et ordre au marché,
  ni la profondeur réelle du carnet.
- Au premier démarrage, l'historique long se constitue par lots de 20 marchés par cycle (quelques minutes).
