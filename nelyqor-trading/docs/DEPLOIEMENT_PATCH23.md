# Installer le patch 23 sur le VPS, avec le nouveau départ unique à 500 € fictifs

Cette procédure reprend `docs/MISE_A_JOUR_VPS.md` (sauvegardes, vérifications, retour arrière) en y ajoutant le
**nouveau départ unique** préparé au patch 22 (`docs/PATCH22_NOUVEAU_DEPART.md`).

**Le trading réel reste désactivé du début à la fin.** Rien ne l'active : `compose.yaml` impose
`NELYQOR_REAL_TRADING_ALLOWED:-false`, et `mise_a_jour.sh` refuse toute version qui l'activerait par défaut.

**Où taper.** Sur le VPS, en SSH, dans `/opt/nelyqor/nelyqor-trading`. Adaptez le chemin si votre installation est
ailleurs.

**Règle.** Une étape à la fois. Vérifiez le résultat « Attendu » avant de passer à la suivante. Au moindre écart,
arrêtez-vous : rien n'est modifié avant l'étape 6.

---

## Ce que l'opération fait et ne fait pas

| Remis à zéro (simulation seulement) | Conservé |
|---|---|
| Transactions, intentions d'ordre, soldes, apports, courbe du capital et décisions du mode **simulation** | Données de marché : bougies, carnets, marchés, surveillance des baleines |
| Méta et stops des anciennes positions simulées, protections, thèses, bilans | Connaissances : apprentissage persistant, prédictions, expériences, registre des modèles, **journal des opportunités manquées**, suivi des signaux refusés |
| | Laboratoire : stratégies et rapports, portefeuilles d'essai (onglet IA). Les nouvelles stratégies `retournement` et `creux_reprise` et les nouvelles sorties y restent **désactivées** |
| | Identifiants (mot de passe, double authentification, Face ID, sessions), réglages, notifications, audit |
| | Mode réel : aucune ligne touchée |

Le bilan de la période qui s'achève est conservé à part (« performances avant le départ »). Une archive intégrale de
la base est écrite avant toute suppression, en plus de la sauvegarde chiffrée. Le départ `depart-500-2026-12` ne peut
être appliqué qu'**une seule fois** : un second essai est toujours refusé.

---

## Étape 0 — Connexion et état de départ

```bash
cd /opt/nelyqor/nelyqor-trading
sudo git -C /opt/nelyqor status --short       # AUCUNE ligne attendue
sudo git -C /opt/nelyqor log -1 --oneline     # version en service : NOTEZ-LA
sudo docker compose ps                        # engine, api, caddy : « Up (healthy) »
df -h /                                       # au moins 3 Go libres (sauvegarde + archive + nouvelle image)
```

## Étape 1 — Le trading réel est désactivé (avant)

```bash
grep -n "REAL_TRADING" .env 2>/dev/null || echo "aucune ligne dans .env : valeur par défaut false"
grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml       # attendu : 2
sudo docker compose exec -T engine env | grep REAL_TRADING       # attendu : NELYQOR_REAL_TRADING_ALLOWED=false
```

Si `.env` contient `NELYQOR_REAL_TRADING_ALLOWED=true`, arrêtez-vous.

## Étape 2 — Photographier l'état actuel (avant)

```bash
sudo docker compose exec -T engine python -c "
import sqlite3,json
c=sqlite3.connect('file:/engine/engine.db?mode=ro',uri=True)
n={t:c.execute(f'select count(*) from {t}').fetchone()[0] for t in ('fills','intents','decisions','equity_snapshots','external_flows','candles','predictions','experiments')}
e=c.execute(\"select ts,equity_eur,cash_eur from equity_snapshots where mode='simulation' order by ts desc limit 1\").fetchone()
print(json.dumps({'compteurs':n,'dernier_capital':e},default=str))" | sudo tee /root/etat_avant_patch23.json
```

Notez aussi, sur l'iPhone, le capital fictif et les positions ouvertes : ce sont les chiffres de l'ancienne période.

## Étape 3 — Sauvegarde complète vérifiée des données

```bash
sudo scripts/sauvegarde_auto.sh
```

**Attendu** : une ligne `VÉRIFIÉE /var/backups/nelyqor/engine-<date>.db.enc (authentification + déchiffrement +
intégrité ok)`. **Notez la date.** Sans la ligne `VÉRIFIÉE`, arrêtez-vous.

## Étape 4 — Sauvegarde de la configuration (`secrets/` et `.env`)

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

## Étape 5 — Vérifier la version proposée (rien n'est modifié)

```bash
sudo scripts/mise_a_jour.sh --verifier
```

**Attendu** : la nouvelle version disponible sur `main` est annoncée.

## Étape 6 — Mise à jour + nouveau départ unique

```bash
sudo scripts/mise_a_jour.sh --appliquer --nouveau-depart
```

Option avec **deux tirets ASCII** (`--`). Depuis le patch 24, si la version de `main` est déjà en service, le
départ se fait **sur place** (aucune construction), avec les mêmes contrôles, sauvegarde et retours automatiques
(`docs/PATCH24_NOUVEAU_DEPART_SUR_PLACE.md`).

Comptez 5 à 20 minutes. Le script enchaîne :
1. Les contrôles : code local intact, version issue de `main`, trading réel désactivé.
2. La lecture du départ `depart-500-2026-12`, refusé s'il a déjà été appliqué.
3. Une nouvelle sauvegarde **chiffrée et vérifiée**.
4. La construction de la nouvelle image, à part.
5. L'arrêt du moteur et de l'API, puis le nouveau départ : archive intégrale, puis remise à zéro de la simulation
   seule.
6. Le redémarrage et le contrôle de santé : 4 succès consécutifs, battement écrit par le nouveau moteur.
7. L'enregistrement du marqueur du départ.

En cas d'échec, la version précédente est rétablie **automatiquement**, avec restauration des données de la
sauvegarde.

Résultats possibles :
- **Attendu** : `NOUVEAU DÉPART « depart-500-2026-12 » enregistré` puis `MISE À JOUR RÉUSSIE`.
- `… retour automatique …` : version précédente rétablie, données d'avant restaurées. Conservez la sortie et
  arrêtez-vous.
- `ARRÊT : …` : rien n'a été changé. Conservez les 10 dernières lignes.

## Étape 7 — Vérifications après installation

**Services et trading réel**

```bash
sudo docker compose ps                                           # engine, api, caddy « healthy »
grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml       # 2
sudo docker compose exec -T engine env | grep -E "REAL_TRADING|CADENCE|REACTIVITE"
```

**Attendu** :
- `NELYQOR_REAL_TRADING_ALLOWED=false` ;
- `NELYQOR_CADENCE_DECISION=glissante` ;
- `NELYQOR_REACTIVITE=evenementielle`.

**Nouveau départ appliqué, connaissances conservées**

Relancez la commande de l'étape 2 avec `/root/etat_apres_patch23.json`, puis comparez :

```bash
sudo cat /root/etat_avant_patch23.json /root/etat_apres_patch23.json
sudo cat /var/lib/nelyqor/nouveau_depart.json
```

**Attendu** :
- `fills`, `intents`, `external_flows`, `equity_snapshots` : 0, ou quelques lignes si le robot a déjà agi.
- `candles`, `predictions`, `experiments` : **identiques ou supérieurs** (rien de perdu).
- Dernier capital : 500.
- Le marqueur affiche `depart-500-2026-12`, la date, la version et la sauvegarde.

**Réactivité, CPU et mémoire du nouveau moteur** (après 10 à 15 minutes de marche)

```bash
sudo docker stats --no-stream nelyqor-engine-1 nelyqor-api-1
sudo docker compose exec -T engine python -c "
import sqlite3,json
c=sqlite3.connect('file:/engine/engine.db?mode=ro',uri=True)
r=c.execute(\"select v from kv where k='reactivite'\").fetchone()
d=json.loads(r[0]) if r else {}
print(json.dumps({k:d.get(k) for k in ('mode','transactions_recues','declenchements','evaluations','en_attente','latence_interne_ms','duree_evaluation_ms','latence_reseau_ms')},indent=1,default=str))"
sudo docker compose logs --since 15m engine | grep -ciE "error|exception|traceback"
```

**Attendu** :
- Moteur sous **≈ 400 Mo** de mémoire. Le processeur peut dépasser brièvement 50 % d'un cœur pendant un cycle de
  décision, mais reste bas en moyenne.
- `mode` : `evenementielle` ; `transactions_recues` qui augmente ; `latence_interne_ms` : médiane < 250 ms et p95 < 1 000 ms. En essai : quelques millisecondes.
- Peu ou pas d'erreurs dans les journaux.

Si les noms de conteneurs diffèrent, `sudo docker compose ps` les donne.

**Sur l'iPhone**

Fermez complètement l'application, puis rouvrez-la. Vérifiez :
- le bandeau **SIMULATION** ;
- le capital fictif : **500 €**, sans position ;
- Réglages › « Réel autorisé côté serveur : non » ;
- l'onglet Stratégies : cartes par stratégie, opportunités manquées, apprentissage ;
- l'onglet Analyse d'une crypto : carte Monte-Carlo (indicative) ;
- les graphiques : marqueurs d'achat vert et de vente rouge, dès que des transactions existent.

**Notification de test**

```bash
sudo bash scripts/alerte.sh "Test" "Patch 23 installé, nouveau départ à 500 €"
```

## Étape 8 — Surveillance des premières 24 heures

Relancez les commandes « Réactivité, CPU et mémoire » après 1 h, puis après 24 h :
- la mémoire doit rester stable, sans croissance continue ;
- aucune erreur répétée ne doit apparaître ;
- l'heure des achats doit être **répartie** dans l'heure, et non concentrée à HH:00.

Il est normal que le robot n'achète rien pendant longtemps : la garde statistique reste exigeante. Aucune
transaction artificielle n'est créée.

## Retour arrière

**A. Désactiver seulement la nouvelle réactivité**, sans changer de version ni toucher aux données :

```bash
echo "NELYQOR_CADENCE_DECISION=horaire" | sudo tee -a .env
echo "NELYQOR_REACTIVITE=arret" | sudo tee -a .env
sudo docker compose up -d engine
```

Pour revenir au nouveau moteur, retirez ces deux lignes de `.env`, puis relancez `sudo docker compose up -d engine`.

**B. Revenir à la version précédente.** Après un nouveau départ, cela se fait toujours **avec les données d'avant** :

```bash
sudo scripts/mise_a_jour.sh --historique
sudo scripts/mise_a_jour.sh --revenir --avec-donnees
```

Les transactions simulées faites depuis la mise à jour sont alors perdues.

**C. Restauration manuelle**, seulement si le script de retour échoue (sauvegarde de l'étape 3) :

```bash
sudo docker compose stop engine api
sudo bash scripts/restore.sh /var/backups/nelyqor/engine-<date de l'étape 3>.db.enc
sudo git -C /opt/nelyqor checkout --detach <version notée à l'étape 0>
sudo docker compose up -d --build --remove-orphans
```

**D. Restaurer la configuration** : voir l'étape 7-D de `docs/MISE_A_JOUR_VPS.md`.

Après tout retour, refaites l'étape 1 (trading réel désactivé).
