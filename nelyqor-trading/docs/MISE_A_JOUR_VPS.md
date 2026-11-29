# Mettre à jour le VPS, étape par étape

Procédure manuelle et complète, avec :
- une sauvegarde préalable du capital, de l'historique, des positions et de la configuration ;
- des vérifications avant et après la mise à jour ;
- un retour arrière en cas de problème.

Le trading réel reste désactivé du début à la fin.

**Où taper les commandes.** Toutes les commandes se tapent sur le VPS, en SSH, dans le dossier de l'application
(ici `/opt/nelyqor/nelyqor-trading` ; adaptez le chemin si votre installation est ailleurs).

**Comment avancer.** Déroulez les étapes dans l'ordre. Vérifiez le résultat attendu avant de passer à la suivante. Au
moindre écart, arrêtez-vous : rien n'est modifié tant que l'étape 5 n'est pas lancée.

Voir aussi : `docs/SAUVEGARDES.md` (sauvegardes, externalisation, mises à jour) et `docs/RUNBOOKS.md`.

## Étape 0 — Connexion et état de départ

```bash
cd /opt/nelyqor/nelyqor-trading
sudo git -C /opt/nelyqor status --short       # AUCUNE ligne attendue
sudo git -C /opt/nelyqor log -1 --oneline     # version en service : la noter
sudo docker compose ps                        # engine, api, caddy : « Up (healthy) »
df -h /                                       # au moins 2 Go libres
```

Arrêtez-vous et demandez de l'aide si `git status` affiche des lignes (modifications locales) ou si un service n'est
pas « healthy ».

## Étape 1 — Le trading réel est désactivé (avant)

```bash
grep -n "REAL_TRADING" .env 2>/dev/null || echo "aucune ligne dans .env : valeur par défaut false"
grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml       # attendu : 2
sudo docker compose exec -T engine env | grep REAL_TRADING       # attendu : NELYQOR_REAL_TRADING_ALLOWED=false
```

Si `.env` contient `NELYQOR_REAL_TRADING_ALLOWED=true`, arrêtez-vous et ne modifiez rien seul.

## Étape 2 — Photographier le capital, l'historique et les positions (avant)

```bash
sudo docker compose exec -T engine python -c "
import sqlite3,json
c=sqlite3.connect('file:/engine/engine.db?mode=ro',uri=True)
n={t:c.execute(f'select count(*) from {t}').fetchone()[0] for t in ('fills','intents','decisions','equity_snapshots','external_flows')}
e=c.execute(\"select ts,equity_eur,cash_eur from equity_snapshots where mode='simulation' order by ts desc limit 1\").fetchone()
f=c.execute(\"select market,side,amount,price from fills order by ts desc limit 3\").fetchall()
print(json.dumps({'compteurs':n,'dernier_capital':e,'3_dernieres_transactions':f},default=str))" | sudo tee /root/etat_avant_maj.json
```

- Le fichier `/root/etat_avant_maj.json` garde les compteurs, le dernier capital et les 3 dernières transactions.
- Notez aussi, dans l'application de l'iPhone, le capital fictif et les positions ouvertes.

## Étape 3 — Sauvegarde préalable des données

Elle couvre le capital, l'historique, les positions, les décisions et les comptes.

```bash
sudo scripts/sauvegarde_auto.sh
```

**Attendu** : une ligne `VÉRIFIÉE /var/backups/nelyqor/engine-<date>.db.enc (authentification + déchiffrement +
intégrité ok)`. Notez la date.

La sauvegarde contient :
- la base du moteur ;
- le magasin d'état signé ;
- l'audit de l'API (comptes, double authentification, appareils) ;
- le certificat interne.

Elle est chiffrée et authentifiée.

« Sauvegardes NON externalisées » n'est qu'un rappel : la sauvegarde locale reste valable. Si une copie externe est
configurée, la ligne `EXTERNALISÉE` doit apparaître.

Si la ligne `VÉRIFIÉE` manque, arrêtez-vous.

## Étape 4 — Sauvegarde préalable de la configuration (`secrets/` et `.env`)

Ces fichiers ne font pas partie de la sauvegarde automatique. On les archive, chiffrés avec la même phrase de passe
que les sauvegardes :

```bash
TS=$(date -u +%Y%m%dT%H%M%SZ)
sudo tar -C /opt/nelyqor/nelyqor-trading -cf - $(cd /opt/nelyqor/nelyqor-trading && ls -d .env secrets 2>/dev/null) \
 | sudo openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -out /var/backups/nelyqor/config-$TS.tar.enc \
     -pass file:/opt/nelyqor/nelyqor-trading/secrets/backup_passphrase
sudo openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in /var/backups/nelyqor/config-$TS.tar.enc \
     -pass file:/opt/nelyqor/nelyqor-trading/secrets/backup_passphrase | tar -tf - | head
echo "archive de configuration : /var/backups/nelyqor/config-$TS.tar.enc"
```

**Attendu** : la liste des fichiers (`secrets/…`, et `.env` s'il existe). Notez le nom de l'archive.

Rien ne s'affiche en clair. Sans la phrase des sauvegardes, qui doit être dans votre gestionnaire de mots de passe,
l'archive est illisible.

## Étape 5 — Mise à jour

```bash
sudo scripts/mise_a_jour.sh --verifier        # annonce la nouvelle version disponible
sudo scripts/mise_a_jour.sh --appliquer
```

Comptez 5 à 15 minutes. Le script enchaîne :
1. une nouvelle sauvegarde vérifiée ;
2. la conservation de la version en service ;
3. la construction de la nouvelle version à part ;
4. le redémarrage de la pile, qui crée les nouveaux services, réseaux et volumes éventuels sans jamais supprimer les
   volumes existants ;
5. le contrôle de santé du moteur et de l'API ;
6. **le retour automatique** à la version précédente en cas d'échec.

Il refuse aussi toute version qui activerait le trading réel par défaut.

Résultats possibles :
- **Attendu** : `MISE À JOUR RÉUSSIE : <version> en service`.
- `… retour automatique …` : la version précédente est rétablie et saine ; conservez la sortie.
- `ARRÊT : …` pour une autre raison : rien n'a été changé ; conservez les 10 dernières lignes.

## Étape 6 — Vérifications (après)

**Services**

```bash
sudo docker compose ps        # engine, api, caddy « healthy » ; news et laboratoire « Up »
```

**Trading réel toujours désactivé**

```bash
grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml       # 2
sudo docker compose exec -T engine env | grep REAL_TRADING       # NELYQOR_REAL_TRADING_ALLOWED=false
```

**Capital, historique et positions conservés**

Relancez la commande de l'étape 2 en remplaçant `/root/etat_avant_maj.json` par `/root/etat_apres_maj.json`, puis
comparez :

```bash
sudo cat /root/etat_avant_maj.json /root/etat_apres_maj.json
```

Vous devez constater :
- `fills`, `decisions` et `external_flows` identiques, ou supérieurs si le robot a fait une transaction entre-temps ;
- les mêmes 3 dernières transactions ;
- un dernier capital cohérent : il peut bouger légèrement avec les prix si une position est ouverte.

**Actualités et isolation**

```bash
sudo docker compose logs --tail 20 news
sudo docker compose exec -T news python -c "import socket; socket.create_connection(('api',8000),3)"
```

- Les journaux doivent montrer « collecte des actualités » après quelques minutes.
- La seconde commande doit **échouer** : le service des actualités ne peut pas joindre l'API (isolation voulue).

**Traduction française des actualités (à partir de la mise à jour « Actualités en français »)**

```bash
sudo docker compose logs --tail 50 news | grep -E "modèle de traduction|actualités publiées"
```

- Au premier passage, le service télécharge une seule fois le modèle de traduction libre (≈ 65 Mo, depuis
  `argos-net.com`) et vérifie son empreinte : « modèle de traduction installé ».
- Ensuite, « actualités publiées » indique `"disponible": true` dans la partie traduction.
- Si le téléchargement échoue (réseau, pare-feu), les actualités restent affichées en langue originale, marquées
  « VO ». Un nouvel essai a lieu 6 h plus tard, et le reste de l'application n'est pas affecté.

**Laboratoire (à partir de la mise à jour « Stratégies »)**

```bash
sudo docker compose logs --tail 20 laboratoire
sudo docker compose exec -T laboratoire python -c "import socket; socket.create_connection(('api',8000),3)"
```

- Le premier passage télécharge les bougies publiques puis écrit « laboratoire : évaluation terminée » (de quelques
  minutes à une demi-heure).
- La seconde commande doit **échouer** : le laboratoire ne peut joindre ni l'API ni le moteur.
- Le profil de stratégie reste « Équilibré » (réglages d'origine) tant que vous n'en choisissez pas un autre.

**Notifications**

```bash
sudo bash scripts/alerte.sh "Test" "Mise à jour terminée"
```

La notification doit arriver sur l'iPhone.

**Sur l'iPhone**

- Fermez complètement l'application, puis rouvrez-la. Recommencez une fois si l'ancienne interface apparaît encore.
- Vérifiez :
  - le bandeau **SIMULATION** bleu ;
  - le même capital fictif et les mêmes positions ;
  - l'historique (Accueil › « Détail financier, protections et historique ») ;
  - Réglages › « Réel autorisé côté serveur : non ».
- L'onglet Actus peut rester vide jusqu'à la fin de la première collecte, quelques minutes à un quart d'heure.

## Étape 7 — Retour arrière en cas de problème

### A. Retour simple (cas normal)

Version précédente, avec les données actuelles conservées :

```bash
sudo scripts/mise_a_jour.sh --revenir
```

**Attendu** : `RETOUR RÉUSSI`. Les services absents de la version précédente sont retirés. Leurs volumes restent sur le
disque, sans effet.

### B. Retour avec les données d'avant la mise à jour

À n'utiliser que si des données ont été abîmées :

```bash
sudo scripts/mise_a_jour.sh --historique                  # versions installées et sauvegardes associées
sudo scripts/mise_a_jour.sh --revenir --avec-donnees
```

Les transactions simulées faites depuis la mise à jour sont alors perdues.

### C. Restauration manuelle

Seulement si le script de retour lui-même échoue. On utilise la sauvegarde de l'étape 3 :

```bash
sudo docker compose stop engine api
sudo bash scripts/restore.sh /var/backups/nelyqor/engine-<date de l'étape 3>.db.enc
sudo git -C /opt/nelyqor checkout --detach <version notée à l'étape 0>
sudo docker compose up -d --build --remove-orphans
```

### D. Restaurer la configuration

Seulement si des secrets ou `.env` ont été altérés :

```bash
sudo openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in /var/backups/nelyqor/config-<date>.tar.enc \
     -pass file:/opt/nelyqor/nelyqor-trading/secrets/backup_passphrase | sudo tar -C /opt/nelyqor/nelyqor-trading -xf -
sudo docker compose up -d --force-recreate
```

### Après tout retour arrière

Refaites l'étape 1 (trading réel désactivé) et la comparaison de l'étape 6.
