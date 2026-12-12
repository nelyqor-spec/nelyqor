# NELYQOR TRADING — PATCH 30 : rapport final

| | |
|---|---|
| Patch | **30** (le précédent était le 29) |
| Branche | `claude/funny-thompson-mfle0t` (dépôt `nelyqor-spec/nelyqor`, dossier `nelyqor-trading/`) |
| Commit | `a71699b` (code ; le rapport est dans le commit suivant) |
| Déploiement | **aucun** : rien n'a été déployé sur le VPS, rien n'a été fusionné, aucune PR créée |
| Trading réel | **non activé**, aucun ordre réel transmis (le moteur ne touche qu'à la simulation) |
| NELYSPORT | **non modifié** (absent de ce dépôt : aucun fichier, service, conteneur ni base NELYSPORT n'a été touché) |

---

## 1. Audit : ce qui n'allait pas, et pourquoi

### 1.1 Les bénéfices étaient rendus (cause réelle)
- Le moteur (`backend/runner.py`) plaçait un stop **à l'achat** (≈ 2,5 ATR sous l'entrée) et **ne le relevait jamais** quand la position gagnait.
- Le module `sortie_dynamique.py` (PATCH 14) existait, mais en **observation seulement** : il ne changeait aucune sortie.
- Conséquence : une position à +11 % pouvait redescendre jusqu'au stop initial ou finir à la durée maximale. Sur données réelles (voir § 4), la politique actuelle rend en moyenne plus que le gain maximal atteint.

### 1.2 Cas PORTAL-EUR (+11,28 %, stop et objectif sous l'entrée, « Position protégée »)
- **« Position protégée »** voulait seulement dire : *un ordre stop existe chez l'échange*. C'est une protection **contre les pertes**, pas une sécurisation des gains. Le stop restant sous l'entrée, la position pouvait perdre tout son gain.
- **Stop sous l'entrée** : normal pour un stop de perte. Le défaut, c'est qu'il n'était jamais relevé (§ 1.1).
- **Objectif sous l'entrée** : `objectifs_prix()` appliquait le 75e centile des gains passés **à la dernière clôture connue au moment de la décision**, pas au prix d'exécution réel. Après une hausse rapide entre la décision et l'achat, l'objectif tombait sous le prix d'entrée. Le 75e centile peut aussi être ≤ 0 pour un achat d'exploration ou expérimental.

### 1.3 Graphique 24 h en ligne droite (cause réelle, confirmée sur données réelles)
- En 24 h, le graphique utilise des bougies 5 min. Celles-ci n'existaient que pour les marchés consultés (20 au plus), et seulement après un rattrapage REST **réussi**. Un rattrapage échoué n'était **jamais retenté**.
- Sans rattrapage, il ne restait que quelques bougies « en direct » plus le point du ticker, d'où la ligne droite.
- Diagnostic rejoué avec les vraies bougies publiques Bitvavo (workflow `nelyqor-etude-patch30`) :

| Marché | Sans rattrapage (avant) | Repli 15 min (nouveau) | Rattrapage réussi |
|---|---|---|---|
| PORTAL-EUR | **5 points**, couverture incomplète | 96 points, couverture complète | 261 points |
| MOODENG-EUR | **5 points** | 77 points | 123 points |
| BTC-EUR | **4 points** | 100 points | 289 points |

- Bitvavo ne renvoie aucune bougie pour les intervalles **sans transaction** (PORTAL : 24 trous de 5 min sur 24 h ; MOODENG : 153). Ces trous sont réels : on ne les comble pas et on n'interpole rien.

---

## 2. Corrections et nouveautés

### 2.1 Sécurisation dynamique des gains — `backend/execution/securisation.py` (nouveau)
- **L'objectif ne force plus la vente** : il devient le **seuil d'activation** d'un stop suiveur.
- Une fois activé, le seuil suit le **plus haut atteint** et **n'est jamais abaissé**.
- Le seuil couvre toujours **les frais et le glissement** : il n'est jamais sous l'équilibre net.
- Sa distance au prix s'adapte à la **volatilité** (σ des bougies 5 min) et au **spread** : jamais plus serrée que spread + glissement, et bornée entre 0,6 % et 5 %.
- Il reste sous le prix courant avec une marge, et ne se relève que par pas d'au moins 0,1 % (pas de micro-relèvements qui feraient vendre au moindre creux).
- Cinq méthodes comparées : **fixe, proportionnelle, volatilité, paliers, hybride** (§ 4).
- **Les protections contre les pertes sont inchangées.** Le stop effectif vaut `max(stop initial, seuil de sécurisation)`, donc il n'est jamais plus bas qu'avant.
- Le seuil est **un niveau de déclenchement, pas un prix d'exécution garanti** (glissement, gaps, suspension). C'est écrit partout où il apparaît.
- Réglage `NELYQOR_SECURISATION_GAINS` : `simulation` (par défaut, appliqué aux positions **simulées** uniquement), `observation` (calculé et affiché, sans effet) ou `arret`. **Les positions réelles ne sont jamais concernées.**
- Surveillance : le seuil est recalculé à chaque évaluation (réactive, à la seconde, sur prix frais de moins de 60 s). Un renforcement de position garde le seuil acquis s'il reste sous le prix.

### 2.2 Objectif affiché corrigé
L'objectif statistique est maintenant appliqué au **prix moyen d'achat réel** : `coût × (1 + q75) / (1 − frais)`. Si le 75e centile n'est pas positif, la fiche dit clairement *« aucun objectif positif (achat d'exploration ou expérimental) »*, au lieu d'afficher un objectif sous l'entrée.

### 2.3 Graphique 24 h
- `courbe.py` : quand les bougies 5 min ne couvrent pas le début de la période, il complète avec de **vraies** bougies 15 min (ou 1 h) du magasin. Le repli est **étiqueté** (« début de période en bougies 15 min… aucun point interpolé »).
- `direct.py` : le rattrapage est **retenté** toutes les 2 min tant que les 24 h ne sont pas couvertes. Un échec sur les transactions ne bloque plus les bougies.

### 2.4 Fiche position
Nouvelles lignes : prix moyen d'entrée, prix actuel, objectif initial, stop loss initial, stop actif, seuil dynamique, prix au sommet, profit maximal, profit actuel, profit théoriquement protégé et gain rendu depuis le sommet.

La **limitation des pertes** et la **sécurisation des gains** sont clairement séparées :
- en-tête « Gains sécurisés (+x % au déclenchement) », ou « Protégée contre les pertes · gains pas encore sécurisés » ;
- ligne « Seuil sécurisé » sur le graphique ;
- carte « Gain net au seuil de sécurisation » au lieu de « Perte estimée au stop » quand le seuil est au-dessus de l'équilibre.

### 2.5 Ré-entrée
Aucune condition d'achat n'a été modifiée. Le banc mesure l'effet d'un délai de ré-entrée (0, 30 ou 120 min, 3 ré-entrées au plus par 24 h et par marché). Les garde-fous existants du moteur restent en place : pas de double ordre, plafond de capital, cooldown. Résultats au § 4.

### 2.6 Bilan quotidien — `backend/bilan/quotidien.py` (nouveau)
- **Journée Europe/Paris**. Bilan **provisoire** recalculé toutes les 5 min, bilan **final** figé après minuit dans la table `bilans_quotidiens` (migration v5). Les bilans ne sont **jamais supprimés** : la table est conservée lors d'un nouveau départ.
- **Finances** : capital début/fin, performance du jour et cumulée depuis le dernier départ, réalisé et latent (et sa variation), frais, drawdown du jour, positions ouvertes, écart de rapprochement.
  - Les cycles sont dédupliqués par identifiant d'exécution : **aucun double comptage**.
  - Les **réinitialisations sont détectées** et signalées.
- **Activité** : signaux détectés, acceptés et refusés (avec motifs), achats, ventes, taux de réussite, durées, délai détection → achat, résultats par stratégie.
- **Historique détaillé** des opérations : heures, prix, montant, objectif, sommet, rendu, motif de vente, protections. Chacune a un **graphique de la transaction**, dessiné uniquement si la courbe réelle couvre l'opération et contient ses prix ; sinon c'est dit, et aucune courbe n'est inventée.
- Pas de bilan reconstitué pour une journée jamais enregistrée : l'API répond 404.

### 2.7 Analyse automatique des décisions
Bonnes décisions : meilleurs achats, bénéfice correctement sécurisé, perte limitée par la protection, signaux refusés à raison.

Mauvaises décisions : bénéfice insuffisamment sécurisé (rendu depuis un sommet ≥ +1 %), mauvais signal, frais disproportionnés.

**Réalisé, théorique** (sommet observé après coup) **et contrefactuel sont séparés**, avec un avertissement : un sommet n'est jamais garanti vendable.

### 2.8 Contenu TikTok — `backend/bilan/video.py` (nouveau)
- Bouton **« Préparer ma vidéo »** : dossier de ~60 s, 9:16, 1080×1920, découpé en 0–5 / 5–15 / 15–30 / 30–42 / 42–55 / 55–60 s. Il contient la voix off en français naturel, le texte à l'écran, les visuels, les chiffres clés, les instructions de montage, la description et les hashtags.
- Uniquement des données enregistrées, et **mention de simulation obligatoire** (« capital fictif, aucun argent réel investi ni gagné »).
- **« Copier pour Claude »** : une seule pression copie toute la consigne. Le geste utilisateur est conservé pour iPhone, avec un repli textarea.
- **« Exporter le dossier vidéo »** : archive zip contenant `rapport.md`, `donnees.json`, `operations.csv`, `script_voix_off.txt`, `montage.txt`, `description_tiktok.txt`, `consigne_claude.txt` et les graphiques PNG (`capital_jour.png`, `operation_<marché>.png`).
  - Partage natif sur iPhone (`navigator.share` avec fichiers), sinon téléchargement.
  - Aucune connexion à Claude dans Nelyqor.
- **Nettoyage anti-fuite** de tout le dossier et de l'export : jetons longs, e-mails, adresses IP et `clé=valeur` sensibles sont masqués.

### 2.9 Historique des bilans
On choisit une journée passée et on régénère le contenu vidéo, la copie ou l'export à partir du bilan **enregistré**.

### 2.10 Style et navigation
Style Nelyqor conservé (sombre, cyan, gains verts, pertes rouges, iPhone). **Aucun onglet ajouté** : le bilan s'ouvre depuis une carte de l'accueil.

---

## 3. Fichiers modifiés

Nouveaux :
- `backend/execution/securisation.py`
- `backend/bilan/quotidien.py`, `backend/bilan/video.py`
- `backend/research/sorties_patch30.py`
- `scripts/etude_patch30_sorties.py`, `scripts/diagnostic_patch30_portal.py`, `scripts/generer_demo_bilan.py`
- `frontend/bilan.js`, `frontend/demo_bilan.json`
- `tests/test_patch30_securisation.py` (22), `tests/test_patch30_bilan.py` (11), `tests/test_patch30_api.py` (4)
- `.github/workflows/nelyqor-etude-patch30.yml`
- `reports/patch30/exemple_export/*`, `reports/patch30/captures/*`

Modifiés :
- `backend/runner.py` (sécurisation, bilan, archivage des suivis)
- `backend/api/app.py` (`/api/bilans`, `/api/bilans/{jour}`, champs `securisation` de la fiche)
- `backend/graphiques/courbe.py`, `backend/graphiques/direct.py`
- `backend/storage/db.py` (migration v5), `backend/storage/channels.py`
- `backend/core/config.py`, `backend/core/depart.py`
- `frontend/app.js`, `app.css`, `demo.js`, `index.html`, `sw.js`, `passkey.js` (version `20261212-30`)
- `tests/test_patch14_persistance.py` (nombre de migrations : 4 → 5)

---

## 4. Expérience financière sur données réelles

**Protocole** (pré-enregistré avant de voir la validation ; workflow GitHub Actions `nelyqor-etude-patch30`, script `scripts/etude_patch30_sorties.py`) :
- Bougies **1 min réelles** Bitvavo, **24 marchés** (dont PORTAL-EUR), **60 jours** (13 oct. → 12 déc. 2026).
- **Calibration** sur les 60 premiers % de la période (jusqu'au 18 nov.), **validation** sur les 40 % suivants. La politique est choisie en calibration seulement.
- **Mêmes entrées pour toutes les politiques** :
  - 433 entrées « cassure 5 min » pré-enregistrées, exécutées à l'ouverture de la minute suivante ;
  - 3 600 entrées aléatoires (témoin).
- Coûts **normaux** (frais 0,25 %, glissement 0,10 %, demi-spread 0,05 % par ordre) et **dégradés** (glissement 0,30 %, demi-spread 0,20 %).
- **Causalité** : le seuil de la minute i n'utilise que l'information jusqu'à i−1. Dans une bougie, le stop est supposé touché en premier. Un gap s'exécute à l'ouverture.
- 20 politiques au total : l'actuelle, un objectif fixe +2 %, et 5 méthodes × 2 réglages × 2 seuils d'activation.

**Politique retenue (critère pré-enregistré)** : *volatilité 3σ, activation à +1 %*. C'est désormais la méthode par défaut du moteur.

**Validation (hors échantillon), entrées de cassure, mise de 20 € par opération** :

| Coûts | Politique | Opérations | Rendement net moyen | Part gagnante | Résultat | Drawdown max | Rendu depuis le sommet (moy.) | Durée moy. |
|---|---|---|---|---|---|---|---|---|
| normaux | actuelle (stop fixe) | 258 | −1,72 % | 38,0 % | −88,90 € | 112,73 € | 5,44 pts | 32 h |
| normaux | objectif fixe +2 % | 259 | −1,15 % | 61,4 % | −59,64 € | 60,25 € | 2,12 pts | 11 h |
| normaux | **volatilité 3σ · act 1 %** | 263 | **−1,08 %** | 31,9 % | **−56,87 €** | **56,95 €** | **2,03 pts** | 7 h |
| dégradés | actuelle (stop fixe) | 258 | −2,37 % | 33,3 % | −122,32 € | 129,66 € | 5,45 pts | 30 h |
| dégradés | objectif fixe +2 % | 258 | −1,90 % | 54,3 % | −97,99 € | 97,99 € | 2,61 pts | 11 h |
| dégradés | **volatilité 3σ · act 1 %** | 260 | **−1,76 %** | 15,4 % | **−91,45 €** | **91,45 €** | **2,35 pts** | 8 h |

Avec des mises de 100 € ou de 500 €, les rendements en pourcentage sont identiques et les montants sont proportionnels (5× ou 25×).

**Ce que ça montre, et ce que ça ne montre pas** :
- ✅ Sur les entrées de cassure, **toutes** les méthodes de sécurisation font mieux que le stop fixe actuel, en calibration **et** en validation, avec les deux niveaux de coûts.
  - La politique retenue réduit la perte moyenne d'environ 0,6 point et divise le drawdown par deux.
  - Le gain rendu depuis le sommet passe de 5,4 à 2,0 points.
  - Les ventes « prématurées » (suivies d'une remontée de 3 % en 4 h) restent stables : 19 contre 17.
- ❌ **Aucune politique de sortie n'est rentable** sur ces entrées : toutes les lignes sont négatives. Une meilleure sortie limite les dégâts, elle ne rend pas rentable une entrée sans avantage. Ce ne sont **pas** les vrais achats du robot (inaccessibles ici).
- ⚠️ **Témoin aléatoire, résultat mitigé** :
  - en calibration, la sécurisation fait nettement mieux (−1,57 % contre −2,76 %) ;
  - en validation, l'ancien stop fait mieux en moyenne (−0,62 % contre −0,90 % en coûts normaux), avec une forte dispersion (t = −1,6) et un drawdown presque double (219,52 € contre 115,66 €).
  - Sur une période de rebond, garder longtemps une position au hasard a payé. La sécurisation **n'est donc pas une amélioration universelle**.
- Décision : la sécurisation reste **active en simulation seulement** (le réglage par défaut, ce qui ne change que l'argent fictif). On peut la couper (`arret`) ou la regarder sans effet (`observation`). **Rien n'est activé pour le réel.**

**Ré-entrée** (validation, politique retenue, entrées de cassure, coûts normaux) :

| Attente après une vente | Opérations | Rendement net moyen | Résultat | Frais |
|---|---|---|---|---|
| 0 min | 134 | −0,82 % | −21,99 € | 13,35 € |
| **30 min** | 125 | **−0,70 %** | **−17,39 €** | 12,46 € |
| 120 min | 114 | −0,78 % | −17,72 € | 11,36 € |

Sorties plus courtes = plus de ré-entrées, donc plus de frais. 30 min est le meilleur des trois délais testés, mais l'écart est faible et l'échantillon petit. **Les conditions d'achat du robot ne sont pas modifiées** (aucun chiffre ne justifie de les toucher). Les garde-fous existants contre les doubles ordres et le dépassement de capital restent en place.

**Exemples réels de bénéfices rendus avec l'ancien stop** (validation) :
- NEAR-EUR : sommet +12,9 % net, sortie −15,3 % (stop initial) ;
- HYPE-EUR : sommet +13,2 %, sortie −6,2 % (durée maximale) ;
- SUI-EUR : sommet +7,6 %, sortie −17,2 %.

---

## 5. Résultats des tests

| Vérification | Où | Résultat |
|---|---|---|
| Suite Python complète (`pytest tests`) | local | **1774 réussis, 1 ignoré, 1 échec attendu (xfail)**, 0 échec |
| Nouveaux tests PATCH 30 (37 : sécurisation 22, bilan 11, API 4) | local | 37 réussis |
| `ruff check backend tests` | local | réussi |
| `mypy` (172 fichiers) | local | réussi |
| Frontend : `node --check`, import des modules, version unique du service worker | local | réussi |
| Frontend : écrans en démo (Playwright, iPhone 13), aucune erreur console | local | réussi |
| CI `nelyqor-trading` (ruff + mypy + pytest + laboratoire) | GitHub Actions | **réussi** sur `c0ecee1` (le premier passage sur `426b550` avait échoué sur ruff : corrigé) |
| Docker `nelyqor-deploy-check` | GitHub Actions | **réussi** |
| Étude `nelyqor-etude-patch30` (données réelles Bitvavo) | GitHub Actions | **réussi** (run 48947757888, 187 s de calcul) |
| `nelyqor-diag-donnees`, `nelyqor-export-donnees` | GitHub Actions | **échoués, sans lien avec le patch** : étape « cache exact » d'un run précédent (`46129551977`, `46121817643`) introuvable ; ils réussissent sur leur branche d'origine |
| Tests sur le VPS (données de production) | — | **non exécutés** : aucun accès au VPS depuis cette session, et pas de déploiement automatique |
| Appels Bitvavo directs depuis la session | — | **impossibles** (hôte bloqué) : données réelles via GitHub Actions |

Couverture des scénarios exigés : déclenchement, stop jamais abaissé, frais couverts, prix invalides, renforcement, gap, seuil sous le prix, causalité (le stop de la minute i n'utilise que l'information jusqu'à i−1), 100 € et 500 € en coûts normaux et dégradés, bilan sans double comptage, réinitialisation, journée non enregistrée → 404, absence de fuite de secret dans l'export.

---

## 6. Limites restantes (honnêtement)
- **Les entrées de l'étude ne sont pas les vrais achats du robot.** Ce sont une règle de cassure 5 min pré-enregistrée et des entrées aléatoires, identiques pour toutes les politiques. Les vrais achats du VPS ne sont pas accessibles ici. Le résultat compare des **sorties**, pas la rentabilité du robot.
- Les sorties sur **invalidation de thèse** ne sont pas modélisées dans le banc (seulement stop, seuil et durée maximale).
- Bougies 1 min : exécution simulée sur l'ouverture ou le seuil, avec le stop supposé touché en premier dans la bougie (hypothèse prudente). Le carnet d'ordres réel n'est pas rejoué.
- La sécurisation s'applique **en simulation uniquement**. Pour le réel, il faudrait relever l'ordre stop natif chez l'échange : non activé, comme demandé.
- Les **captures** et l'**exemple d'export** viennent d'un **journal fictif** (mode démo), passé par le vrai code du bilan, et sont étiquetés comme tels. Aucune donnée réelle du VPS n'a été utilisée.
- Les bilans finaux ne commencent qu'à partir de l'installation du patch : **l'historique antérieur n'est pas reconstitué**.

---

## 7. Mise à jour (manuelle, après validation)
1. Relire la branche `claude/funny-thompson-mfle0t`, puis la fusionner **vous-même** si elle convient.
2. Sur le VPS : `git pull`, puis reconstruire et redémarrer les conteneurs Nelyqor Trading comme d'habitude. La migration v5 de la base s'applique toute seule : elle ajoute une table et ne supprime rien.
3. Réglage facultatif dans l'environnement : `NELYQOR_SECURISATION_GAINS=simulation` (défaut), `observation` ou `arret`.
4. Sur l'iPhone : rouvrir l'application. La version `20261212-30` remplace l'ancienne via le service worker.
5. Le premier bilan final apparaît le lendemain de la mise à jour, après minuit (heure de Paris).

## 8. Exemple complet d'export vidéo (démo fictive)
Voir `reports/patch30/exemple_export/` : `consigne_claude.txt`, `rapport.md`, `donnees.json`, `operations.csv`, `script_voix_off.txt`, `montage.txt`, `description_tiktok.txt`.

## 9. Captures (iPhone 13, mode démo)
`reports/patch30/captures/` : `1_accueil.jpg`, `2_bilan.jpg`, `3_dossier_video.jpg`, `4_bilan_operation.jpg`, `5_position.jpg`.
