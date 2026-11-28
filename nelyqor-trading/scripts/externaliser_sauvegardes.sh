#!/usr/bin/env bash
# EXTERNALISATION AUTOMATIQUE des sauvegardes (phase 8) : copie HORS du serveur des fichiers CHIFFRÉS et
# AUTHENTIFIÉS (*.enc, *.enc.sha256, *.enc.hmac) produits par scripts/backup.sh, puis VÉRIFICATION par relecture :
# le dernier jeu est re-téléchargé depuis la destination et contrôlé (sha256 + HMAC). Rien n'est envoyé en clair ; la
# phrase des sauvegardes ne quitte jamais le serveur (gardez-en une copie dans votre gestionnaire de mots de passe :
# sans elle, une copie externe est illisible, pour vous comme pour un tiers).
#
# Destination : UNE ligne dans secrets/backup_remote (fichier root 600, jamais monté dans un conteneur) :
#   dossier:/mnt/disque-usb/nelyqor          disque externe ou partage réseau monté sur le serveur
#   ssh:moi@mon-nas.example:/volume1/nelyqor rsync par SSH (clé SSH de root ; NAS, autre ordinateur…)
#   rclone:mondrive:nelyqor                  stockage en ligne configuré avec `rclone config` (Google Drive,
#                                             OneDrive, pCloud, Backblaze B2… ; offres gratuites suffisantes : ~10 Mo/jour)
# Aucune destination n'est créée ni payée par ce script : c'est au propriétaire de la choisir (docs/SAUVEGARDES.md).
# Rétention distante : NELYQOR_BACKUP_REMOTE_DAYS (90) jours. Appelé par scripts/sauvegarde_auto.sh après chaque
# sauvegarde vérifiée. Usage manuel : sudo scripts/externaliser_sauvegardes.sh [dossier_local]
# Sortie : 0 = copié et vérifié ; 3 = non configuré ; 1 = échec (alerte envoyée par l'appelant).
set -uo pipefail
cd "$(dirname "$0")/.."
SRC=${1:-${NELYQOR_BACKUP_DIR:-/var/backups/nelyqor}}
CONF=${NELYQOR_BACKUP_REMOTE_FILE:-secrets/backup_remote}
PASS=${NELYQOR_BACKUP_PASS_FILE:-secrets/backup_passphrase}
DAYS=${NELYQOR_BACKUP_REMOTE_DAYS:-90}
STATE=${NELYQOR_UPDATE_STATE:-/var/lib/nelyqor}
fail() { echo "ÉCHEC de l'externalisation : $1" >&2; exit 1; }

[ -s "$CONF" ] || { echo "externalisation NON CONFIGURÉE ($CONF absent) : les sauvegardes restent sur le serveur"; exit 3; }
DEST=$(head -1 "$CONF" | tr -d '\r' | sed 's/[[:space:]]*$//')
KIND=${DEST%%:*}; TARGET=${DEST#*:}
[ -n "$TARGET" ] && [ "$TARGET" != "$DEST" ] || fail "destination illisible dans $CONF (attendu dossier:… | ssh:… | rclone:…)"
# liste BLANCHE (contre-expertise phase 8) : la destination finit dans une commande distante (ssh find)
case "$TARGET" in *[!A-Za-z0-9._@/:-]*|-*|*/-*|*:-*) fail "destination refusée : seuls lettres, chiffres et . _ @ / : - (sans « - » initial)" ;; esac
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
[ -d "$SRC" ] || fail "dossier local absent : $SRC"
[ -f "$PASS" ] || fail "phrase des sauvegardes absente : $PASS"

last=$(ls -1 "$SRC"/engine-*.db.enc 2>/dev/null | sort | tail -1)
[ -n "$last" ] || fail "aucune sauvegarde locale dans $SRC"
TS=$(basename "$last" .db.enc); TS=${TS#engine-}
mapfile -t SET < <(cd "$SRC" && ls -1 ./*"-$TS".*.enc ./*"-$TS".*.enc.sha256 ./*"-$TS".*.enc.hmac 2>/dev/null | sed 's|^\./||' | sort -u)
[ "${#SET[@]}" -ge 6 ] || fail "jeu $TS incomplet (${#SET[@]} fichiers ; moteur + état attendus, avec empreintes)"

# ---------------------------------------------------------------- envoi (fichiers chiffrés UNIQUEMENT)
case "$KIND" in
  dossier)
    mkdir -p "$TARGET" || fail "destination inaccessible : $TARGET (disque monté ?)"
    for f in "$SRC"/*.enc "$SRC"/*.enc.sha256 "$SRC"/*.enc.hmac; do
      [ -e "$f" ] || continue
      b=$(basename "$f")
      cmp -s "$f" "$TARGET/$b" 2>/dev/null && continue   # déjà là et IDENTIQUE (une copie tronquée est refaite)
      cp -p "$f" "$TARGET/.$b.part" && mv -f "$TARGET/.$b.part" "$TARGET/$b" || fail "copie de $f"
    done
    find "$TARGET" -maxdepth 1 -type f -name '*-*.enc*' -mtime +"$DAYS" -delete ;;
  ssh)
    command -v rsync > /dev/null || fail "rsync absent (apt-get install rsync)"
    host=${TARGET%%:*}; rpath=${TARGET#*:}
    # sans --ignore-existing : taille ou date différente (copie interrompue) => recopie ; fichier temporaire + renommage
    rsync -a --timeout=300 --include='*.enc' --include='*.enc.sha256' --include='*.enc.hmac' --exclude='*' \
      -e "ssh ${SSH_OPTS[*]}" "$SRC"/ "$host:$rpath/" || fail "rsync vers $host"
    ssh "${SSH_OPTS[@]}" "$host" "find '$rpath' -maxdepth 1 -type f -name '*-*.enc*' -mtime +$DAYS -delete" \
      || echo "ATTENTION : rétention distante non appliquée" ;;
  rclone)
    command -v rclone > /dev/null || fail "rclone absent (https://rclone.org/install/ puis rclone config)"
    # sans --ignore-existing : rclone recopie tout fichier différent (taille, date, empreinte) ; dossier cible seul
    rclone copy --max-depth 1 --contimeout 30s --timeout 5m --include '/*.enc' --include '/*.enc.sha256' \
      --include '/*.enc.hmac' "$SRC" "$TARGET" || fail "rclone copy vers $TARGET"
    rclone delete --max-depth 1 --min-age "${DAYS}d" --include '/*-*.enc*' "$TARGET" \
      || echo "ATTENTION : rétention distante non appliquée" ;;
  *) fail "type de destination inconnu : $KIND (dossier | ssh | rclone)" ;;
esac

# ---------------------------------------------------------------- vérification par RELECTURE du dernier jeu
CHK=$(mktemp -d); trap 'rm -rf "$CHK"' EXIT
for f in "${SET[@]}"; do
  case "$KIND" in
    dossier) cp "$TARGET/$f" "$CHK/$f" ;;
    ssh) scp -q "${SSH_OPTS[@]}" "${TARGET%%:*}:${TARGET#*:}/$f" "$CHK/$f" ;;
    rclone) rclone copyto "$TARGET/$f" "$CHK/$f" ;;
  esac || fail "relecture de $f impossible depuis la destination"
done
for f in "${SET[@]}"; do
  case "$f" in
    *.enc) cmp -s "$CHK/$f" "$SRC/$f" || fail "$f : copie distante différente de l'original"
           [ "$(cut -d' ' -f1 "$CHK/$f.sha256")" = "$(sha256sum "$CHK/$f" | cut -d' ' -f1)" ] \
             || fail "$f : empreinte sha256 invalide"
           python3 scripts/backup_mac.py verify "$PASS" "$CHK/$f" > /dev/null || fail "$f : authentification (HMAC) invalide" ;;
  esac
done
mkdir -p "$STATE" 2>/dev/null && date +%s > "$STATE/derniere_externalisation" 2>/dev/null || true
echo "EXTERNALISÉE $KIND:… jeu $TS (${#SET[@]} fichiers, relus et vérifiés : sha256 + HMAC)"
