# PATCH 22 — Nouveau départ unique de la simulation à 500 € fictifs

Statut : **préparé, testé, NON appliqué**. Rien n'a été déployé sur le VPS. L'opération n'aura lieu qu'au prochain
déploiement autorisé par le propriétaire, avec l'option explicite `--nouveau-depart`. Le trading réel reste désactivé.

## Commande du prochain déploiement (après autorisation)

```
cd /opt/nelyqor/nelyqor-trading
sudo scripts/mise_a_jour.sh --verifier
sudo scripts/mise_a_jour.sh --appliquer --nouveau-depart
```

Sans `--nouveau-depart`, une mise à jour est **ordinaire** : aucune donnée n'est réinitialisée, même si la version contient
`config/nouveau_depart.json`. C'est le cas de toutes les mises à jour suivantes.

## Déroulement de `--appliquer --nouveau-depart`

| Étape | Action | En cas d'échec |
|---|---|---|
| 1 | Contrôles habituels : code local intact, version cible issue de `main`, drapeau du réel à « false » | rien n'est modifié |
| 2 | Lecture de `config/nouveau_depart.json` de la version cible (`depart-500-2026-12`, 500 €). Refus si ce départ figure déjà dans `/var/lib/nelyqor/nouveau_depart.json` | rien n'est modifié |
| 3 | Sauvegarde complète chiffrée et **vérifiée** (déchiffrée, authentifiée, intégrité contrôlée) | rien n'est modifié |
| 4 | Construction de la nouvelle image dans une copie séparée | rien n'est arrêté |
| 5 | Arrêt du moteur et de l'API, puis conteneur ponctuel du moteur : `scripts/nouveau_depart.py appliquer` | refus : version précédente relancée, **données inchangées** |
| 6 | Redémarrage de la pile et contrôle de santé (4 succès consécutifs) | retour automatique **et restauration de la sauvegarde de l'étape 3** |
| 7 | Marqueur `/var/lib/nelyqor/nouveau_depart.json` (identifiant, date, version, sauvegarde), journal `ok-nouveau-depart` | — |

## Ce que fait `scripts/nouveau_depart.py appliquer` (`backend/core/depart.py`)

1. **Refus sans modification** dans chacun de ces cas :
   - l'identifiant figure déjà dans l'historique de la base ;
   - le moteur n'est pas en simulation ;
   - le battement du moteur date de moins de 15 s (moteur peut-être encore en marche) ;
   - un ordre réel est ouvert.
2. **Archive intégrale séparée** : `/engine/archives/avant-depart-500-2026-12-<horodatage>.db` (volume du moteur).
   - Copie cohérente par l'API de sauvegarde SQLite.
   - Contrôles : intégrité « ok » et mêmes comptes de lignes que la source.
   - Accompagnée d'un manifeste (empreinte SHA-256, comptes par table).
   - Elle s'ajoute à la sauvegarde chiffrée de l'étape 3.
3. **Une seule transaction exclusive** (tout ou rien) :
   - suppression des lignes `mode='simulation'` de : transactions (`fills`), ordres (`intents`), soldes (`balances`), apports fictifs (`external_flows`), courbe du capital (`equity_snapshots`) et décisions de la simulation (`decisions`) ;
   - suppression des clés de l'ancien portefeuille : méta et stops des positions, protections, thèses, derniers achats, réallocation, estimation de liquidation, bilan, retour d'expérience calculé ;
   - suppression des entrées de simulation dans l'archive des ouvertures ;
   - enregistrement du nouveau départ : identifiant, **date**, **capital 500 €**, **version du moteur** (commit construit), archive et empreinte, lignes supprimées ; ajout à l'historique et ligne d'audit.
4. **Copie d'affichage vidée** : la base lue par l'API est dérivée. Le moteur la reconstruit entièrement au démarrage, donc aucune ancienne ligne ne peut y survivre.

Le capital initial de la simulation est désormais lu dans le nouveau départ enregistré, par le moteur et par l'API. Le moteur repart donc avec exactement **500 € en euros**, sans position ni ordre. Les gains, pertes, frais, statistiques et la courbe repartent de zéro.

## Ce qui est conservé

| Conservé | Détail |
|---|---|
| Mode réel | Aucune ligne `real` / `preopening` n'est touchée. Le magasin d'état signé du moteur (`/state`) n'est pas touché. |
| Connaissances | Apprentissage persistant, prédictions, expériences, registre des modèles |
| Recherches et laboratoire | Stratégies et rapports du laboratoire, portefeuilles expérimentaux du moteur d'essai (onglet IA), journal des opportunités |
| Données de marché | Bougies, carnets, marchés, surveillance des baleines |
| Identifiants | Mot de passe, double authentification, clés d'accès (Face ID), sessions |
| Réglages | Profil de stratégie, filtres, modes (radar, baleines), phrase de confirmation |
| Notifications et audit | Inchangés ; une ligne d'audit « nouveau départ de la simulation » est ajoutée |

Un seul portefeuille principal reste affiché. Les portefeuilles du moteur d'essai sont des expériences du laboratoire : ils sont conservés et restent dans l'onglet IA.

## Garanties « une seule fois » et « jamais automatiquement »

- Aucun code du moteur, de l'API, de la sauvegarde ou de l'installation n'appelle la remise à zéro. Les tests le vérifient.
- La remise à zéro n'a lieu qu'avec l'option explicite `--nouveau-depart` de `mise_a_jour.sh`.
- Double verrou contre un second départ portant le même identifiant :
  - le marqueur sur le serveur ;
  - l'historique dans la base, qui voyage avec les sauvegardes.
- Un autre départ exigerait un **nouvel identifiant** dans le code, donc une nouvelle modification relue.
- Revenir à une version antérieure au départ (`--revenir`) exige `--avec-donnees`. Sinon, l'ancienne version afficherait un capital de 100 € sur un journal vidé.

## Annulation

Les données d'avant restent récupérables de deux façons :

- `sudo scripts/mise_a_jour.sh --revenir <version> --avec-donnees` restaure la sauvegarde chiffrée de l'étape 3 ;
- l'archive SQLite de `/engine/archives/` reste disponible.

## Tests (`tests/test_patch22_nouveau_depart.py`, 20 tests)

- Remise à zéro complète : réel, connaissances, marché, identifiants, réglages et notifications sont intacts.
- Archive : comptes identiques, empreinte vérifiée, manifeste.
- Copie d'affichage vidée.
- Refus d'un second départ, sans aucune modification, même si de nouvelles transactions existent.
- Refus si le battement est récent, si le mode réel est actif ou si un ordre réel est ouvert.
- Configurations invalides refusées ; configuration du dépôt = 500 €.
- Moteur réel de test : un achat simulé, nouveau départ, puis **deux redémarrages successifs**. À chaque fois : 500 € en euros, aucune position, aucune protection, courbe à 500 €.
- API : capital 500 €, apports 0, frais 0, aucune position ; date et version affichées, sans chemin d'archive.
- Interface en ligne de commande : `verifier` ne modifie rien ; un refus renvoie le code 2.
- Aucun appel automatique.
- `mise_a_jour.sh` avec un vrai dépôt git et Docker simulé :
  - une mise à jour ordinaire ne fait jamais de départ ;
  - avec l'option, le départ est fait une fois, puis refusé ;
  - si le script refuse, l'ancienne version est rétablie et les données sont inchangées ;
  - si la version est défaillante, les données sont restaurées ;
  - sans configuration, la mise à jour est refusée.

## Limites

- L'archive est stockée sur le même disque que la base du moteur, dans le volume `engine_data`, et prend autant de place qu'elle. La sauvegarde chiffrée de l'étape 3 est, elle, externalisée comme d'habitude.
- Le contrôle de santé échoué après le départ restaure **toute** la sauvegarde de l'étape 3 : les quelques minutes écoulées entre cette sauvegarde et l'échec sont perdues (simulation seulement, moteur à l'arrêt pendant ce temps).
- Le journal des opportunités (radar, stratégie événementielle) est conservé comme journal du laboratoire. Il n'entre pas dans le portefeuille ni dans ses statistiques.
