# PATCH 28 — Correction des incohérences et analyse approfondie des refus

Branche : `claude/patch28-refus` (créée depuis `main` d404b13). Rien n'est fusionné ni déployé.

Ce patch ne change ni les seuils, ni les stratégies, ni le portefeuille. Le trading réel reste désactivé. Tout
l'apprentissage est conservé : aucune entrée n'est supprimée, et les entrées reclassées gardent leur ancienne cause.

## 1. Compteur des opportunités manquées (65 affichées contre 71 dans le détail)

**Cause.** La carte mélangeait deux périmètres :
* le total « hausses réelles non achetées » était calculé sur les 300 dernières entrées conservées ;
* le détail « par cause » venait des compteurs cumulés depuis l'origine du journal.

Les deux chiffres divergeaient dès que plus de 300 mouvements avaient été classés.

**Correction.**
* Les chiffres principaux et le détail par cause viennent tous du même **cumul depuis l'origine**. Le total est
  désormais exactement égal à la somme des causes.
* Un bloc séparé, intitulé « 300 dernières entrées conservées », donne les chiffres de la fenêtre glissante (et la
  latence, qui n'existe que là).
* L'API publie `cumul` et `fenetre` séparément ; les chiffres de premier niveau sont ceux du cumul.

**Test de non-régression.** Avec une fenêtre réduite à 5 entrées pour 13 mouvements, le total doit être égal à la
somme du détail.

## 2. Prochaine analyse affichée alors que l'heure est dépassée

**Cause.**
* La prochaine analyse était annoncée à « début du cycle + 60 s ».
* Cette heure était publiée à la **fin** du cycle, qui dure plusieurs secondes, puis arrondie à la minute.
* Le cycle suivant ne démarre qu'après la relecture des bougies et la gestion des positions.

L'heure affichée était donc souvent déjà passée, sans que le moteur soit en retard.

**Correction.**
* **Mesure.** Le moteur mesure la cadence réelle des 60 derniers cycles : intervalle médian, maximum, cycles de plus
  de 2 min et durée du dernier cycle.
* **Annonce.** L'heure prévue est calculée avec l'intervalle médian mesuré, jamais à moins de 60 s.
* **Affichage.** L'iPhone affiche l'heure à la seconde :
  * heure non encore atteinte : « vers HH:MM:SS » ;
  * heure dépassée, dans la marge (3 intervalles) : « en cours (prévue vers …) » ;
  * au-delà de la marge : « **en retard : dernière analyse il y a N min** », en rouge. C'est un vrai retard du moteur.
* La ligne « Cadence réelle » montre l'intervalle médian et maximal, ainsi que le nombre de cycles en retard.

**Vérification du retard réel.**
* Sur le moteur de test, la cadence mesurée est conforme (≥ 60 s, aucun cycle en retard).
* Je n'ai pas accès au serveur. La cadence réelle du VPS s'affichera dans l'application dès l'installation de cette
  version.

## 3 à 5. Les refus de la garde statistique

### Pourquoi « 14 hausses réelles sur 26 » ne prouve pas que ces refus étaient de mauvaises décisions

* **Ce que mesure « hausse réelle ».** Une hausse est dite réelle si le prix a dépassé le coût aller-retour (0,8 %) à
  **l'un** des trois contrôles de 5, 15 ou 60 min.
* **Pourquoi c'est optimiste.** Cela suppose une vente au **meilleur** des trois moments, sans stop. Ce n'est pas un
  gain réalisable.
* **Ce que vaut 53,8 %.** C'est indiscernable du hasard : la probabilité d'obtenir 14 succès ou plus sur 26 avec une
  chance sur deux est d'environ 0,85 (test binomial exact, désormais calculé et affiché).

### Rentabilité contrefactuelle

Le module `backend/analyse/contrefactuel.py` est nouveau. Ses règles ont été fixées avant de regarder les résultats :

* **Achat.** Au prix exécutable du moment du refus (meilleure offre de vente, ou dernier prix + demi-écart), plus
  0,10 % de glissement. Frais preneur de 0,25 % à l'achat et à la vente.
* **Stop.** Celui du moteur : 2,5 ATR sous l'achat, calculés avec les bougies 1 h **connues au moment du refus**.
* **Chemin du prix.** Les vraies bougies 5 min de Bitvavo.
  * Une bougie qui touche le stop vend au stop, ou à l'ouverture si elle s'ouvre déjà en dessous.
  * Si une bougie touche le stop, il est réputé touché avant son plus haut (hypothèse prudente).
* **Trois sorties comparées.**
  * 60 min ;
  * **240 min, horizon de jugement unique** ;
  * stop suiveur (plus haute clôture − 2,5 ATR, jamais abaissé), borné à 240 min.
* **Données manquantes.** Bougies manquantes : « non évaluable ». Aucun prix n'est imputé.
* **Limite.** La sortie propre à chaque stratégie (invalidation de la thèse) n'est pas reproductible ici : elle n'est
  pas simulée.

**Synthèse publiée**, par motif et pour l'ensemble :
* nombre de signaux évalués ;
* nombre de gagnants après frais ;
* résultat moyen et médian, résultat pour 100 € par signal ;
* nombre de stops touchés ;
* statistique t et probabilité que la part de gagnants soit due au hasard.

**Règle de conclusion.** Aucune conclusion sous 30 signaux évalués. Au-delà, une occasion n'est déclarée « rentable en
moyenne » que si le résultat moyen est positif avec t > 2.

**Couverture des refus.** Le calcul s'applique aux deux journaux :
* le suivi des signaux refusés (les 28 signaux), avec un cumul par motif qui n'est jamais tronqué ;
* les opportunités manquées (les 26 refus de la garde).

**Refus antérieurs à ce patch.** Ils n'ont pas de stop enregistré et peuvent sortir du tampon 5 min (120 h). Le moteur
relit alors les bougies 5 min et 1 h **publiques** de Bitvavo pour la seule période utile :
* au plus 6 requêtes par cycle, sans clé ;
* un marché illisible après 3 tentatives est déclaré non évaluable.

**Résultat.** Les 28 signaux et les 26 refus existants seront donc évalués après installation. **Je ne peux pas donner
ici leur résultat** : ces journaux sont sur le serveur, auquel je n'ai pas accès. Je n'invente aucun chiffre.

### Trois refus distincts

Les opportunités manquées ne regroupent plus tout sous « garde statistique ». Elles distinguent :

| Cause | Refus du moteur |
|---|---|
| garde : historique insuffisant | moins de 250 bougies, ou moins de 20 cycles passés |
| garde : espérance négative | espérance nette du cycle complet ≤ 0 après frais |
| garde : seuil statistique non atteint | t sous le seuil corrigé des tests multiples |

**Défaut corrigé au passage.** « Historique insuffisant (<250 bougies) » contient le mot « insuffisant » et était
classé à tort dans « capital ou minimum ».

**Migration.**
* Les entrées conservées (300 dernières) sont reclassées. Leur ancienne cause est gardée dans `cause_avant_patch28`.
* Les compteurs cumulés sont corrigés exactement de chaque déplacement. Le total est inchangé : aucune entrée n'est
  perdue.
* Les entrées plus anciennes restent dans « garde statistique (détail non conservé, avant PATCH 28) ». Je ne les ai pas
  réparties au hasard.

Le suivi des signaux refusés distinguait déjà ces trois motifs ; il gagne la rentabilité contrefactuelle par motif.

## 6. Tests et contrôles

* 21 nouveaux tests dans `tests/test_patch28.py` :
  * cohérence total/détail ;
  * six classements de causes, dont le défaut « insuffisant » ;
  * migration sans perte ;
  * stop touché avant le plus haut ;
  * coûts exacts ;
  * non évaluable sans bougies ni stop ;
  * stop suiveur jamais abaissé ;
  * 14 sur 26 compatible avec le hasard ;
  * cumul contrefactuel conservé après bornage ;
  * relecture des bougies publiques et abandon après 3 échecs ;
  * prochaine analyse calculée et affichée dans les trois cas ;
  * cadence mesurée par le moteur.
* 3 assertions de tests existants mises à jour, car le sens a volontairement changé : « garde » devient
  « garde_seuil », et l'état passe en version 3.
* ruff et mypy : sans erreur. Suite complète, GitHub Actions et recette Docker : résultats dans le message de livraison.
* Version de la coquille iPhone : `20261208-28`.

## Ce qui n'a pas été fait

* Aucun seuil n'a été modifié. Le contrefactuel est une observation : il ne change aucune décision.
* Le résultat chiffré sur les 28 signaux et les 26 refus réels n'est pas disponible ici. Il sera calculé sur le serveur
  après installation de cette version, que vous seul pouvez valider.
