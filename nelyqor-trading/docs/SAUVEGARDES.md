# Sauvegardes, mises à jour et retour arrière

Guide pas à pas pour le propriétaire. Toutes les commandes se tapent **sur le serveur**, dans
`/opt/nelyqor/nelyqor-trading`, après `ssh moi@<IPv4>`.

Rien ici ne coûte d'argent si vous choisissez une destination gratuite. **Aucune commande ne crée de compte ni de
stockage payant à votre place.**

## 1. Ce qui est sauvegardé, et quand

Chaque nuit à 03:17 (`nelyqor-backup.timer`), le serveur fait une sauvegarde complète :
- la base du moteur (journal, simulation, décisions) ;
- son magasin d'état signé ;
- l'audit de l'API, qui contient aussi les appareils connectés et la double authentification ;
- l'autorité TLS interne, si vous l'utilisez.
- depuis la version 2026.12, les portefeuilles expérimentaux du moteur d'essai (facultatif : un échec ici n'invalide
  jamais la sauvegarde du moteur). Les historiques des graphiques, publics et retéléchargeables, ne sont pas sauvegardés.

Chaque fichier est :
1. **chiffré** (AES-256, phrase `secrets/backup_passphrase`) ;
2. **authentifié** (HMAC) : une sauvegarde modifiée est refusée à la restauration ;
3. **vérifié** juste après : déchiffrement, puis contrôle d'intégrité SQLite.

Les 30 dernières nuits sont gardées sur le serveur (`/var/backups/nelyqor`). En cas d'échec, vous recevez une alerte
« Sauvegarde ECHOUEE ».

> **Indispensable** : notez la phrase des sauvegardes dans votre gestionnaire de mots de passe
> (`sudo cat secrets/backup_passphrase`). Sans elle, aucune sauvegarde n'est lisible, ni par vous, ni par un tiers.

## 2. Externaliser automatiquement (hors du serveur)

Si l'envoi échoue, la sauvegarde locale reste valable et une alerte est envoyée ; une destination injoignable ne
bloque jamais les nuits suivantes (30 min au plus). Une copie distante incomplète est refaite la nuit suivante.

Une sauvegarde qui reste sur le serveur disparaît avec lui (panne de l'hébergeur, compte fermé). Le serveur peut
envoyer **chaque nuit** une copie des fichiers chiffrés ailleurs. Il la **relit** ensuite pour vérifier qu'elle est
identique et authentique. Tant qu'aucune destination n'est configurée, une alerte « Sauvegardes NON externalisées »
vous le rappelle une fois par semaine.

Choisissez **une** destination et écrivez-la sur une seule ligne dans `secrets/backup_remote` :

| Destination | Ligne à écrire | Ce qu'il faut |
|---|---|---|
| Stockage en ligne (Google Drive, OneDrive, pCloud, Backblaze B2…) | `rclone:mondrive:nelyqor` | `rclone` (gratuit) et un compte de stockage ; les offres gratuites suffisent (≈ 10 Mo par nuit, gardés 90 jours) |
| NAS ou autre ordinateur toujours allumé | `ssh:moi@mon-nas.example:/volume1/nelyqor` | accès SSH par clé depuis le serveur |
| Disque monté sur le serveur | `dossier:/mnt/sauvegardes/nelyqor` | un disque ou un partage monté en permanence |

### Exemple pas à pas : stockage en ligne avec rclone

1. Installez rclone : `sudo apt-get install -y rclone`.
2. Configurez votre stockage : `sudo rclone config`.
   - `n` (nouveau), nom `mondrive`, puis choisissez votre fournisseur dans la liste.
   - Le serveur n'a pas de navigateur : rclone affiche une commande `rclone authorize …`. Tapez-la **sur votre
     ordinateur** (où rclone est installé), connectez-vous, puis recollez le jeton affiché dans le terminal du serveur.
3. Écrivez la destination :
   ```bash
   echo 'rclone:mondrive:nelyqor' | sudo tee secrets/backup_remote
   sudo chmod 600 secrets/backup_remote
   ```
4. Testez tout de suite, sans attendre la nuit : `sudo scripts/sauvegarde_auto.sh`.
   - Attendu en fin de sortie : `EXTERNALISÉE rclone:… jeu <date> (… fichiers, relus et vérifiés : sha256 + HMAC)`.
   - Sinon, la dernière ligne indique la cause (rclone absent, destination refusée…).

La phrase des sauvegardes, les mots de passe et les clés **ne sont jamais envoyés**. Seuls les fichiers chiffrés
(`*.enc`) et leurs empreintes partent.

### Restaurer depuis la copie externe (serveur perdu)

1. Réinstallez un serveur (`docs/INSTALLATION.md`).
2. Remettez la phrase des sauvegardes : `secrets/backup_passphrase`.
3. Rapatriez le jeu voulu :
   ```bash
   sudo rclone copy mondrive:nelyqor /var/backups/nelyqor --include '*<date>*'
   ```
   Ou utilisez `scp` / `cp`, selon votre destination.
4. Restaurez :
   ```bash
   sudo docker compose stop engine api
   sudo scripts/restore.sh /var/backups/nelyqor/engine-<date>.db.enc
   sudo docker compose up -d
   ```

## 3. Mettre à jour sans réinstaller ni perdre de données

> Procédure complète, étape par étape, avec photographie du capital, de l'historique et des positions, sauvegarde
> chiffrée de la configuration, vérifications avant/après et retour arrière : **`docs/MISE_A_JOUR_VPS.md`**.

```bash
sudo scripts/mise_a_jour.sh --verifier    # ce qui est disponible (rien n'est modifié)
sudo scripts/mise_a_jour.sh --appliquer   # met à jour vers la dernière version validée (branche main)
```

`--appliquer` suit ces étapes, dans cet ordre :
1. **Sauvegarde vérifiée** d'abord. Si elle échoue, la mise à jour n'est pas faite.
2. Le programme **en service est conservé** (image `nelyqor-trading:version-<commit>`).
3. **Construction** de la nouvelle version dans une copie séparée du code. Si elle échoue, rien n'est modifié ni
   arrêté.
4. **Redémarrage**. Les données (volumes Docker), les secrets et le fichier `.env` ne sont jamais touchés.
5. **Contrôle de santé** pendant 7 minutes au plus. Il faut :
   - moteur et API sains ;
   - un battement de cœur écrit par le **nouveau** moteur ;
   - 4 succès **consécutifs**, à 15 s d'écart. Une version qui tombe après une minute est refusée.
6. **En cas d'échec : retour automatique** à la version précédente, puis alerte « Mise a jour ANNULEE ».

Refus systématiques :
- une version qui activerait le mode réel par défaut ;
- une version qui ne fait pas partie de la branche `main` ;
- un serveur dont le code a été modifié à la main (vos modifications seraient perdues).

## 4. Revenir à la version précédente

```bash
sudo scripts/mise_a_jour.sh --historique               # versions installées, avec leur sauvegarde
sudo scripts/mise_a_jour.sh --revenir                  # version d'avant la dernière mise à jour
sudo scripts/mise_a_jour.sh --revenir <commit>         # une version précise de l'historique
sudo scripts/mise_a_jour.sh --revenir --avec-donnees   # idem + données d'AVANT la mise à jour
```

Par défaut, le retour **garde les données actuelles** : la simulation continue sans perdre son historique.
`--avec-donnees` restaure en plus la sauvegarde faite en **quittant** la version demandée. N'utilisez cette option que si la
nouvelle version a abîmé des données : tout ce qui s'est passé depuis la mise à jour est alors perdu.

## 5. Double authentification et appareils

- **Activer** : application › Réglages › Sécurité du compte › « Activer la double authentification ».
  - Ajoutez le compte dans l'application d'authentification (sur l'iPhone : app « Mots de passe »), puis recopiez le
    code affiché.
  - **Notez les 10 codes de récupération** hors de l'iPhone. Chacun ne sert qu'une fois.
- **Autres appareils** : connectez-vous normalement (identifiant, mot de passe, code). La liste « Appareils
  connectés » montre chaque session et permet d'en déconnecter une, ou toutes les autres.
- **Téléphone perdu** : connectez-vous avec un code de récupération, puis générez-en de nouveaux.
- **Téléphone ET codes perdus** : `sudo scripts/revoquer_acces.sh --2fa` sur le serveur, puis réactivez la double
  authentification. C'est l'accès SSH par clé qui prouve votre identité.
- **« Second facteur BLOQUÉ »** (Réglages › Sécurité) : 10 codes faux en 24 h **avec le bon mot de passe**. Quelqu'un
  connaît sans doute votre mot de passe. Changez-le (`sudo scripts/revoquer_acces.sh --mot-de-passe`), puis
  débloquez : `sudo docker compose exec -T api python scripts/compte_admin.py --debloquer-2fa`. Sans action, le
  blocage se lève seul quand les échecs ont plus de 24 h.
- **Changer de mot de passe ou d'identifiant** : `sudo scripts/revoquer_acces.sh --mot-de-passe`. Toutes les
  sessions sont fermées.
