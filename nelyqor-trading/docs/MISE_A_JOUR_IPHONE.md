# Mise à jour depuis l'iPhone (PATCH 8)

Réglages → **Mises à jour** affiche :
- la version installée et la dernière version approuvée, avec sa date de publication et la liste des modifications ;
- le bouton « Installer la mise à jour » ;
- la progression (étape n/4) ;
- le résultat de la dernière demande et l'historique.

## Chaîne de confiance

| Étape | Qui | Contrôles |
|---|---|---|
| Demande | iPhone | **Face ID** (clé d'accès inscrite avec la phrase de signature, PATCH 14.2) — ou, en secours, mot de passe + code à 6 chiffres + **phrase de signature** (jamais envoyée) + « INSTALLER » |
| Relais | API | session, jeton CSRF, **ré-authentification** ; commit = 40 hexadécimaux. Aucun accès à Docker, au terminal ni au système |
| Validation | moteur | signature HMAC du propriétaire OU autorisation Face ID (clé inscrite par la phrase, action + commit exacts), anti-rejeu, **une seule demande** à la fois (15 min) ; la demande est gardée dans sa base |
| Exécution | agent de l'hôte (`nelyqor-maj.timer`, chaque minute) | voir ci-dessous |

L'agent revérifie tout lui-même avant d'installer :
1. la signature (ou l'autorisation Face ID : inscription signée par la phrase, origine, domaine, Face ID, action et
   commit exacts), sa fraîcheur (5 min) et le rejeu — voir docs/RAPPORT_PATCH_14_2.md ;
2. que la version est **un commit de `origin/main`** (récupéré de GitHub en HTTPS) ;
3. que **les tests GitHub Actions de ce commit exact** ont réussi :
   - `nelyqor-trading` est obligatoire ;
   - `nelyqor-deploy-check` et `nelyqor-incident-check`, s'ils ont été lancés, doivent avoir réussi ;
   - un commit de documentation seule hérite des tests de son dernier ancêtre testé.

Il lance ensuite le script existant `scripts/mise_a_jour.sh --appliquer <commit>`, qui :
- fait une sauvegarde vérifiée ;
- conserve l'image en service ;
- construit la nouvelle version dans une copie séparée ;
- redémarre les services ;
- contrôle leur santé (4 succès consécutifs, battement du nouveau moteur) ;
- revient **automatiquement** à l'ancienne version en cas d'échec ;
- refuse toute version qui changerait la valeur par défaut du drapeau du réel.

Le propriétaire est notifié (ntfy / journal système) dans tous les cas : réussite, échec restauré, refus.

Une seule installation à la fois (verrou), et une demande déjà traitée n'est jamais rejouée. Aucune commande arbitraire n'est
possible : seul un identifiant de commit vérifié est repris de la demande, passé en argument, jamais à un shell.

**Données et protections.**
- Les volumes (base du moteur, état, audit) ne sont jamais supprimés : capital, positions et historique sont conservés.
- Pendant le redémarrage (quelques minutes), la simulation est suspendue. Les stops de simulation sont reconstruits au
  redémarrage, comme après toute mise à jour.
- Le trading réel reste désactivé : `.env` et `secrets/` ne sont jamais touchés, et le contrôle du drapeau est fait avant
  l'installation.

## Installation initiale (une seule fois, au terminal du VPS)

Prérequis : ce patch fusionné dans `main` (sur GitHub, avec votre autorisation).

```
cd /opt/nelyqor/nelyqor-trading
sudo scripts/mise_a_jour.sh --verifier
sudo scripts/mise_a_jour.sh --appliquer          # installe cette version (comme d'habitude)
sudo scripts/installer_maj_iphone.sh            # agent + minuterie systemd, dossier /var/lib/nelyqor/maj
sudo docker compose up -d api                   # l'API monte l'état des mises à jour (lecture seule)
systemctl list-timers nelyqor-maj.timer         # vérification : prochaine exécution dans moins d'une minute
```

La signature exige `secrets/owner_command_key`, déjà présent si la phrase de signature a été configurée. Sans ce fichier,
toute demande est refusée avec ce motif.

Ensuite : iPhone → Réglages → Mises à jour.

- Suivi au terminal, si besoin : `journalctl -u nelyqor-maj.service -n 50`.
- Désinstallation : `sudo scripts/installer_maj_iphone.sh --retirer`.
- Retour manuel à la version précédente, inchangé : `sudo scripts/mise_a_jour.sh --revenir`.

## Limites

- Une nouvelle version sur `main` n'est installable qu'une fois ses tests GitHub terminés et réussis (environ 10 minutes).
- Un commit non testé, par exemple fusionné pendant une panne de GitHub Actions, est refusé.
- L'agent tourne en root : c'est nécessaire pour Docker et la sauvegarde. Il est borné par systemd (`NoNewPrivileges`,
  `ProtectSystem=full`, `ProtectHome=read-only`, `PrivateTmp`), n'ouvre aucun port et ne lit qu'une demande signée.
- Une migration de schéma n'est pas défaite par le retour automatique : voir `mise_a_jour.sh --revenir --avec-donnees`.
