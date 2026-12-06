# PATCH 18 — Refonte des graphiques (courbes) et correction de l'affichage mobile

Base : branche du patch 17 (PR #15, non fusionnée). Aucun déploiement sur le VPS, aucune fusion.
Le trading réel reste désactivé. Aucune stratégie, aucun des 21 horizons, aucune protection financière, aucun
portefeuille, aucun capital ni historique, aucune notification et aucun élément du moteur d'essai n'a été modifié.
Les bougies OHLC internes du moteur (`graphique_<marché>` en base, utilisées par le robot) sont inchangées : les
courbes sont un AFFICHAGE construit à part, en lecture seule, depuis le service isolé des graphiques.

## 1. Défauts d'affichage sur iPhone : causes exactes (prouvées)

| Constat | Cause mesurée | Preuve |
|---|---|---|
| L'application n'occupe qu'une partie de la largeur, grande zone vide à droite | Le canvas `#g-chart` n'avait **aucune taille CSS** : sa taille affichée était sa taille interne en pixels (`largeur × densité d'écran`). Sur iPhone 13 (densité 3) : 900 px → la page faisait 916 px au lieu de 390, iOS dézoomait toute la page. | Banc + Playwright iPhone 13 : `innerWidth 916, scrollWidth 916, canvas 900×450` |
| Boutons et indicateurs coupés | Même cause : la page dézoomée et élargie coupait les rangées de boutons (« Supports / rési… »). | Capture « avant » |
| Graphique parfois absent alors que le prix arrive | Chaque dessin relisait la largeur affichée (déjà ×3) et la multipliait encore par 3 : **900 → 8 100 → 72 900 → 656 100 → 5 904 900 px**. Chaque prix reçu en direct redessine : au-delà de la taille maximale d'un canvas sur iOS (~16,7 millions de pixels), le canvas devient vide. Le prix (texte) continue de s'afficher. | Banc : 4 redessins mesurés (`canvas.width` après chaque) |

Corrections :
- le canvas prend la taille de son **conteneur** (`getBoundingClientRect`), la hauteur vient du CSS ; la taille interne
  est calculée à partir de la taille affichée, jamais l'inverse (`frontend/courbe.js`) ; redessin sur
  `ResizeObserver` (rotation, plein écran) ;
- garde-fous globaux : `canvas, img, svg, video, table { max-width: 100% }`, `html, body { overflow-x: hidden }`,
  `.view { min-width: 0 }` ;
- état du flux : « Hors ligne · reconnexion automatique » affiché **aussitôt** à la perte du réseau (avant : « En direct »
  jusqu'à 35 s), reconnexion dès le retour du réseau ;
- marché jamais téléchargé : message clair, vérification automatique toutes les 2 s, message d'erreur après 3 min ;
  données en retard : avertissement explicite (« la dernière donnée n'est PAS le cours actuel »).

## 2. Courbes de prix (inspirées de CoinMarketCap)

- Ligne **verte au-dessus** du prix de début de période, **rouge en dessous**, dégradé léger sous la courbe.
- Ligne pointillée = prix au début de la période, avec son étiquette à gauche.
- Gros prix actuel + pastille de variation sur la période en **%** et en **€**.
- Échelle des prix à droite (grille légère), heures / dates en bas (format adapté à la période).
- Lecture au doigt : prix exact et heure du **point réel** le plus proche (jamais une valeur interpolée), avec la
  variation depuis le début de la période.
- Sélecteur segmenté des **11 périodes** : 1 min, 5 min, 15 min, 1 h, 4 h, 24 h, 7 j, 30 j, 90 j, 1 an, Tout.
- Plein écran conservé ; supports / résistances conservés (carte + option « Afficher sur la courbe »).
- Fiche d'une position : même courbe, avec les niveaux **Entrée / Stop / Objectif statistique** superposés
  (étiquettes jamais superposées).

Retirés de l'affichage (justification) : chandeliers, volumes et moyennes mobiles 20/50/200 superposés. La demande
est explicitement de remplacer les chandeliers par des courbes ; volumes et moyennes ne se lisent pas sur une courbe
de clôtures. Le RSI 14 et les supports / résistances restent affichés. Le bouton « Charger l'historique plus ancien »
est remplacé par la période « Tout » (historique depuis la première cotation).

## 3. Résolution adaptée à chaque période (côté serveur)

| Période | Données | Tracé |
|---|---|---|
| 1 min, 5 min, 15 min | **chaque transaction publique** (WebSocket `trades` + rattrapage REST des 1000 dernières) | escalier |
| 1 h, 4 h | bougies 1 min | ligne entre clôtures |
| 24 h | bougies 5 min | ligne |
| 7 j | bougies 15 min | ligne |
| 30 j | bougies 1 h | ligne |
| 90 j | bougies 4 h | ligne |
| 1 an, Tout | bougies 1 jour | ligne |

Aucun mouvement inventé :
- une bougie clôturée donne un point : sa clôture, à son heure de clôture ;
- une transaction donne un point : son prix, à son heure exacte ;
- entre deux transactions, le prix reste celui de la dernière (escalier) ;
- le prix au début de la période est le dernier point connu à cet instant ;
- la liste des transactions n'est utilisée qu'à partir de l'instant où elle est **complète** (`couverture_ms`) ;
  avant cet instant, ce sont les bougies 1 min réelles ;
- un trou reste un trou : la réponse indique la plage réellement couverte et l'application l'écrit
  (« Données disponibles depuis … seulement »).

## 4. Temps réel et charge du serveur

- **Service `graphiques`** :
  - abonnement au canal `trades` pour les seuls marchés **consultés** (20 au plus) ;
  - désabonnement 15 min après la dernière consultation ;
  - rattrapage REST après l'abonnement (recouvrement garanti, doublons écartés par identifiant) ;
  - transactions gardées 20 min (6 000 au plus) dans `transactions.json`, bougies 1 min / 5 min des 24 h dans
    `recentes.json` ;
  - écriture au plus 1 fois par seconde ;
  - après une coupure du WebSocket, les transactions sont rattrapées de nouveau : les trades manqués ne sont pas
    supposés.
- **API** :
  - `GET /api/courbe/{marché}?periode=` lit les fichiers en lecture seule ;
  - lecture JSON mémorisée tant que le fichier ne change pas ;
  - mémoire courte **partagée entre utilisateurs** (1 s pour les périodes courtes, 5 s au-delà) ;
  - demande de mise en direct au plus 1 fois par minute et par marché.
- **WebSocket `/api/direct`** :
  - pousse chaque nouvelle transaction (`transactions=1`), sans doublon ;
  - à chaque reconnexion, l'application envoie l'heure de la dernière transaction affichée (`depuis`) : celles
    survenues pendant la coupure sont renvoyées.
- **Application** : un seul flux WebSocket par écran, fermé quand l'écran change. La fenêtre glisse chaque seconde
  (périodes courtes) ou toutes les 10 s, sans ajouter de point. « Dernière donnée : HH:MM:SS » est affiché en
  permanence. Courbes gardées en mémoire par marché et période (affichage immédiat, puis relecture).

## 5. Résultats des contrôles

### 5.1 Banc local (API réelle, moteur en temps réel, faux flux Bitvavo au format exact) — iPhone émulés

`scripts/scenarios_courbes.cjs` (Playwright) avec `scripts/banc_vps.py` et `scripts/banc_flux_direct.py`.

| Contrôle | iPhone SE (320 px) | iPhone 13 (390 px) | iPhone 15 Pro Max (430 px) |
|---|---|---|---|
| Largeur de la page (scrollWidth) | 320 | 390 | 430 |
| Canvas affiché / interne à l'ouverture | 288 / 576 px | 358 / 1074 px | 398 / 1194 px |
| Canvas après 8 s de mises à jour en direct | **inchangé** | **inchangé** | **inchangé** |
| Prix mis à jour en direct | oui | oui | oui |
| Ouverture de la page graphique | 490 ms | 572 ms | 521 ms |
| Changement de période (toucher → nouvelle courbe dessinée), 11 périodes | 28–95 ms | 24–43 ms | 24–43 ms |
| 10 changements rapides en 1 s | dernière période affichée, 0 erreur | idem | idem |
| Lecture au doigt | prix, heure, variation | idem | idem |
| Pendant une coupure réseau | « Hors ligne · reconnexion automatique » | idem | idem |
| Après le retour du réseau | flux repris, prix de nouveau mis à jour | idem | idem |
| Débordement horizontal, 6 onglets | aucun | aucun | aucun |
| Erreurs JavaScript | 0 | 0 | 0 |

Avant la correction (même banc, iPhone 13) : `innerWidth 916 / scrollWidth 916`. Le canvas grossissait ×3 à
chaque dessin.

API (banc) : `/api/courbe` répond en 3 à 10 ms pour les 11 périodes. Première lecture de 7 j (fichiers 15 min,
180 jours) : 350 ms, puis lue en mémoire.

### 5.2 Vrai Bitvavo (CI GitHub : `nelyqor-courbes-bitvavo`)

`scripts/verifier_courbes_bitvavo.py` fait tourner la chaîne de production complète contre le vrai Bitvavo. Il
contrôle les points suivants :
- cryptomonnaies : BTC, ETH, les plus échangées et un marché peu liquide ;
- 11 périodes : courbe valide, période couverte, résolution attendue ;
- dernier prix de la courbe comparé au ticker Bitvavo (écart ≤ 0,5 %) ;
- transactions poussées en direct (ordre, sans doublon) ;
- changements rapides de période ;
- ressources consommées (CPU, mémoire, taille des fichiers).

Résultats : voir la section 7.

### 5.3 Tests automatiques

`tests/test_patch18_courbes.py` couvre les points suivants :
- les 11 périodes et leur résolution ;
- la cohérence des courbes par période ;
- le tracé en escalier exact ;
- le passage bougies → transactions à la couverture ;
- les marchés jamais téléchargés ;
- le retard signalé ;
- les doublons et bornes des transactions ;
- les abonnements limités aux marchés consultés ;
- la route API et le WebSocket des transactions ;
- la règle CSS anti-débordement ;
- la fusion en direct côté application (Node).

## 6. Fichiers

- `backend/graphiques/courbe.py` (nouveau) : construction des courbes.
- `backend/graphiques/direct.py` : transactions et bougies récentes.
- `backend/api/app.py` : `/api/courbe` et transactions dans `/api/direct`.
- `frontend/courbe.js` (nouveau) : rendu.
- `frontend/app.js` : pages graphique et position.
- `frontend/direct.js` : `depuis` et hors ligne.
- `frontend/app.css`, `frontend/demo.js`, `frontend/sw.js` : version d'application `20261206-19`.
- Banc et vérifications :
  - `scripts/banc_flux_direct.py`, `scripts/scenarios_courbes.cjs`, `scripts/verifier_courbes_bitvavo.py` ;
  - `.github/workflows/nelyqor-courbes-bitvavo.yml`.

## 7. Résultats contre le vrai Bitvavo (CI GitHub, 6 décembre 2026)

Exécution `nelyqor-courbes-bitvavo` sur le commit 6d57fa5 : **COURBES DEMONTREES, 0 anomalie**.
Marchés : BTC-EUR, ETH-EUR, SOL-EUR (très liquides) et SQD-EUR (peu liquide).

| Contrôle | Résultat |
|---|---|
| 11 périodes × 4 marchés (44 courbes) | toutes valides, toutes entièrement couvertes, aucune en retard |
| Résolution | transactions (1/5/15 min), 1 min (1 h, 4 h), 5 min (24 h), 15 min (7 j), 1 h (30 j), 4 h (90 j), 1 jour (1 an, tout) |
| Points BTC-EUR | 1 min : 63 · 5 min : 323 · 15 min : 1 137 · 24 h : 289 · tout : 2 830 |
| Marché peu liquide (SQD-EUR) | 2 points sur 1 min, 11 sur 1 h : Bitvavo ne publie pas de bougie sans transaction, aucun point n'est inventé |
| Dernier prix de la courbe vs ticker Bitvavo | BTC 0,007 % · ETH 0,008 % · SOL 0,023 % · SQD 0,000 % |
| Temps réel (WebSocket de l'API, 30 s, BTC-EUR) | 24 transactions poussées, 11 prix distincts, ordre croissant, 0 doublon |
| Lecture d'une courbe par l'API | 4 à 31 ms (première lecture), changements rapides : médiane 4,5 ms, p95 6,3 ms, max 9 ms |
| Ressources (service graphiques + API, même processus, 185 s) | CPU moyen 8,6 % (dont remplissage initial de l'historique), mémoire max 106 Mo, fichiers 3,1 Mo, `transactions.json` 0,5 à 39 Ko |

## 8. Mémoire de l'API

- Courbes : lecture des fichiers mémorisée dans une limite de **6 Mo** (les plus anciennes sont oubliées en premier ;
  un fichier de plus de 3 Mo n'est jamais gardé). Avant cette limite, les fichiers annuels 15 min / 1 h pesaient
  environ 11 Mo par marché, sans borne. Mesuré après la limite : environ 37 Mo pour 4 marchés × 11 périodes.
- Banc, 6 utilisateurs en direct : CPU de l'API 0,7 %.
- Constat **antérieur au patch 18, non corrigé** (hors périmètre, aucune modification sans votre accord) :
  l'appel `/api/laboratoire` augmente à lui seul la mémoire de l'API d'environ 76 Mo. Toutes les autres routes
  ajoutent 0 à 1 Mo.
