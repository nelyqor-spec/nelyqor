# Installer la version 2026.12.0 sur le serveur

Procédure pour le propriétaire, à suivre **après** la fusion de la pull request dans `main`. Rien ne s'installe tout seul : chaque étape est lancée par vous.

- Le trading réel reste désactivé du début à la fin.
- Aucune donnée n'est supprimée.
- La procédure générale et ses explications détaillées se trouvent dans `docs/MISE_A_JOUR_VPS.md`. Ce document reprend ses étapes et ajoute les contrôles propres à cette version.

Toutes les commandes se tapent sur le serveur, en SSH, dans `/opt/nelyqor/nelyqor-trading` (adaptez si votre installation est ailleurs).

## Ce que la mise à jour change sur le serveur

| Élément | Changement |
|---|---|
| Services Docker | Deux nouveaux services isolés : `graphiques` (historiques et temps réel des graphiques) et `essai` (portefeuilles expérimentaux). Chacun a son réseau propre, aucun secret, et aucun accès au moteur. |
| Volumes Docker | Trois nouveaux volumes : `graphiques_data`, `graphiques_demandes` et `essai_data`. Les volumes existants sont conservés tels quels. |
| Base du moteur, magasin d'état, comptes | Aucune migration de schéma. Compatibilité vérifiée dans les deux sens (installation puis retour arrière) : transactions, positions, protections, connaissances et sessions conservées. |
| Caddy | La politique de sécurité (CSP) autorise le WebSocket vers votre domaine (`wss://<domaine>`). |
| Sauvegardes | Elles incluent désormais les portefeuilles expérimentaux (`essai-<date>.tar.enc`, chiffré et authentifié). Les données des graphiques sont publiques et retéléchargeables : elles ne sont pas sauvegardées. |
| Ressources | Plafonds : `graphiques` 0,3 CPU / 300 Mo, `essai` 0,5 CPU / 500 Mo. En direct, l'essai a mesuré environ 200 Mo et 0,6 % d'un cœur. Les graphiques occupent environ 1 à 2 Go de disque une fois tous les historiques chargés (quelques heures). |

## Avant de commencer : côté GitHub

1. **Vous** fusionnez la pull request de la version 2026.12.0 dans `main`.
2. Attendez que les tests GitHub du commit de fusion sur `main` soient **verts** : `nelyqor-trading` et `nelyqor-deploy-check`, visibles dans l'onglet « Actions ». L'agent de mise à jour du serveur refuse toute version dont ces tests n'ont pas réussi.

## Étape 0 — État de départ

```bash
cd /opt/nelyqor/nelyqor-trading
sudo git -C /opt/nelyqor status --short       # AUCUNE ligne attendue
sudo git -C /opt/nelyqor log -1 --oneline     # version en service : la noter
sudo docker compose ps                        # engine, api, caddy : « Up (healthy) »
df -h /                                       # au moins 5 Go libres (construction + historiques des graphiques)
free -m                                       # colonne « available » : au moins 1 500 Mo conseillés
grep -n "^NELYQOR_DOMAIN=" .env               # votre domaine doit être renseigné (Face ID et temps réel en dépendent)
```

Arrêtez-vous dans l'un de ces cas :
- `git status` affiche des lignes ;
- un service n'est pas « healthy » ;
- il reste moins de 5 Go libres ;
- `NELYQOR_DOMAIN` est vide.

## Étapes 1 à 4 — Réel désactivé, photographie, sauvegardes

Suivez les étapes 1 à 4 de `docs/MISE_A_JOUR_VPS.md`, sans rien changer :

1. vérifier que le trading réel est désactivé ;
2. photographier le capital, l'historique et les positions (`/root/etat_avant_maj.json`) ;
3. faire une sauvegarde vérifiée (`sudo scripts/sauvegarde_auto.sh`, ligne `VÉRIFIÉE` attendue) ;
4. archiver la configuration chiffrée (`secrets/` et `.env`).

Notez aussi, dans l'application, votre capital fictif et vos positions ouvertes.

## Étape 5 — Installation

```bash
sudo scripts/mise_a_jour.sh --verifier        # doit annoncer la fusion « Version 2026.12.0 »
sudo scripts/mise_a_jour.sh --appliquer
```

Comptez 10 à 25 minutes : de nouvelles dépendances sont construites, dont celles de Face ID. Le script enchaîne :
1. une sauvegarde vérifiée ;
2. la conservation de la version actuelle (retour instantané possible) ;
3. la construction à part de la nouvelle version ;
4. le redémarrage de toute la pile, qui crée les nouveaux services et volumes ;
5. le contrôle de santé ;
6. le **retour automatique** en cas d'échec.

**Attendu** : `MISE À JOUR RÉUSSIE : <version> en service`.

> **Depuis l'iPhone ?** Vous pouvez aussi lancer cette installation depuis Réglages › Mise à jour, avec la **phrase de signature** (méthode de la version actuelle). Face ID ne sera disponible qu'**après** cette installation (étape 7).

## Étape 6 — Vérifications après installation

**Services et version**

```bash
sudo docker compose ps
# engine, api, caddy « healthy » ; essai « healthy » après 3 à 5 min ; graphiques, news et laboratoire « Up »
curl -s https://$(grep ^NELYQOR_DOMAIN= .env | cut -d= -f2)/api/health
# attendu : "version":"2026.12.0" et "engine_alive":true
```

**Trading réel toujours désactivé**

```bash
grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml       # 2
sudo docker compose exec -T engine env | grep REAL_TRADING       # NELYQOR_REAL_TRADING_ALLOWED=false
```

**Capital, historique et positions conservés**

Relancez la commande de l'étape 2 de `docs/MISE_A_JOUR_VPS.md` vers `/root/etat_apres_maj.json`, puis comparez :

```bash
sudo cat /root/etat_avant_maj.json /root/etat_apres_maj.json
```

Vous devez constater :
- `fills`, `decisions` et `external_flows` identiques, ou supérieurs si le robot a fait une transaction entre-temps ;
- les mêmes 3 dernières transactions ;
- un dernier capital cohérent.

**Portefeuilles expérimentaux isolés**

```bash
sudo docker compose exec -T essai python -c "import socket; socket.create_connection(('api',8000),3)"
#   doit ÉCHOUER (isolation voulue)
sudo docker compose exec -T essai python scripts/verifier_essai.py /essai | tail -5
#   après ~5 min : aucune anomalie
sudo docker compose exec -T api sh -c 'touch /essai/x'
#   doit ÉCHOUER : l'API lit l'essai en lecture seule
```

**Graphiques en temps réel**

```bash
sudo docker compose logs --tail 20 graphiques
sudo docker compose exec -T api python -c "import json,time; d=json.load(open('/graphiques/BTC-EUR/direct.json')); print('âge du prix BTC :', round(time.time()-d['prix_ms']/1000,1), 's')"
#   attendu : quelques secondes au plus
```

**Mémoire**

```bash
sudo docker stats --no-stream
#   aucun service au plafond ; « essai » vers 200 Mo
free -m
#   « available » toujours positif et confortable
```

**Sauvegarde avec l'essai**

```bash
sudo scripts/sauvegarde_auto.sh | grep -E "VÉRIFIÉE|essai"
#   attendu : la ligne VÉRIFIÉE et « OK …/essai-<date>.tar.enc » (après le premier cycle de l'essai)
```

**Sur l'iPhone**

Fermez complètement l'application, puis rouvrez-la. Recommencez une fois si l'ancienne interface apparaît.

Vérifiez :
- le bandeau **SIMULATION** bleu ;
- l'accueil avec **un seul** portefeuille : le même capital fictif et les mêmes positions qu'avant ;
- un graphique (Marchés › une crypto) : la pastille passe à « ● En direct » en quelques secondes ;
- IA › **Portefeuilles expérimentaux** : 14 portefeuilles, marqués « isolés » ;
- IA › **Archives** : les portefeuilles adaptatifs archivés, comme avant ;
- Réglages › « Réel autorisé côté serveur : non ».

## Étape 7 — Activer Face ID (facultatif)

Réglages › **Sécurité et Face ID** › « Configurer Face ID… ». Il faut :
1. le mot de passe ;
2. le code à 6 chiffres ;
3. la phrase de signature (une seule fois par appareil) ;
4. puis Face ID.

Les mises à jour suivantes pourront être confirmées avec Face ID. Face ID n'est **jamais** accepté pour activer le trading réel ni pour liquider.

## Étape 8 — Retour arrière en cas de problème

**A. Retour simple, avec les données actuelles conservées (cas normal)**

```bash
sudo scripts/mise_a_jour.sh --revenir
```

- Compatibilité vérifiée : l'ancienne version relit la base laissée par la nouvelle.
- Les services `graphiques` et `essai` sont retirés. Leurs volumes restent sur le disque, sans effet, et seront repris tels quels si vous réinstallez la 2026.12.0.
- Une clé Face ID enregistrée n'est simplement plus utilisée par l'ancienne version.

**B. Retour avec les données d'avant l'installation** (seulement si des données ont été abîmées)

```bash
sudo scripts/mise_a_jour.sh --historique
sudo scripts/mise_a_jour.sh --revenir --avec-donnees
```

Les transactions simulées faites depuis l'installation sont alors perdues.

**C et D. Restauration manuelle et configuration**

Voir `docs/MISE_A_JOUR_VPS.md`, étape 7 C et D.

Après tout retour arrière, refaites l'étape 1 (réel désactivé) et la comparaison de l'étape 6.

## En cas de doute

Arrêtez-vous et conservez :
- les 20 dernières lignes affichées ;
- `sudo scripts/mise_a_jour.sh --historique` ;
- `/var/lib/nelyqor/derniere_construction.log`.

Rien n'est modifié tant que l'étape 5 n'est pas lancée. En cas d'échec de l'étape 5, la version précédente est rétablie automatiquement.
