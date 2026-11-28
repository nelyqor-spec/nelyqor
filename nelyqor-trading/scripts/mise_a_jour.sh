#!/usr/bin/env bash
# MISE À JOUR sans réinstallation ni perte de données, avec RETOUR AUTOMATIQUE à la version précédente (phase 8).
# En root sur le serveur, depuis le dépôt (ex. /opt/nelyqor/nelyqor-trading).
#
#   sudo scripts/mise_a_jour.sh --verifier             versions disponibles (rien n'est modifié)
#   sudo scripts/mise_a_jour.sh --appliquer [COMMIT]   met à jour vers origin/main (ou COMMIT, qui doit en faire partie)
#   sudo scripts/mise_a_jour.sh --revenir [COMMIT]     revient à la version précédente (ou à COMMIT)
#   sudo scripts/mise_a_jour.sh --revenir --avec-donnees   idem + restaure la sauvegarde faite AVANT la mise à jour
#   sudo scripts/mise_a_jour.sh --historique           versions installées (journal)
#
# Ce que fait --appliquer, dans cet ordre (le moindre échec arrête tout, la version en service reste en place) :
#  1. refuse s'il y a des modifications locales du code suivi (elles seraient perdues ; secrets/ et .env ne sont pas
#     suivis : jamais touchés) ;
#  2. refuse une version qui changerait la valeur par défaut du drapeau serveur du réel (doit rester « false ») ;
#  3. sauvegarde VÉRIFIÉE (scripts/sauvegarde_auto.sh : chiffrée, authentifiée, déchiffrée et contrôlée) ;
#  4. garde l'image en service sous le nom nelyqor-trading:version-<commit> (retour instantané, sans reconstruction) ;
#  5. construit la nouvelle image AVANT de toucher aux conteneurs (échec de construction : rien n'est arrêté) ;
#  6. redémarre la pile (les VOLUMES — base du moteur, état, audit, certificats — ne sont jamais supprimés) ;
#  7. contrôle de santé : moteur et API « healthy » et moteur vivant vu par l'API, en NELYQOR_UPDATE_WAIT_S (300 s) ;
#  8. en cas d'échec : RETOUR AUTOMATIQUE à l'image et au code précédents, puis alerte.
# Les données ne sont jamais rembobinées automatiquement (la simulation continue sans perdre d'historique) ; si une
# nouvelle version a abîmé des données, `--revenir --avec-donnees` restaure la sauvegarde de l'étape 3.
set -uo pipefail
HERE="${NELYQOR_UPDATE_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
# git checkout peut remplacer CE fichier pendant qu'il s'exécute : on s'exécute depuis une copie
if [ -z "${NELYQOR_UPDATE_REEXEC:-}" ]; then
  tmp=$(mktemp /tmp/nelyqor-maj.XXXXXX.sh) && cp "$0" "$tmp" \
    && NELYQOR_UPDATE_REEXEC="$tmp" NELYQOR_UPDATE_DIR="$HERE" exec bash "$tmp" "$@"
  echo "copie de travail impossible" >&2; exit 1
fi
trap 'rm -f "$NELYQOR_UPDATE_REEXEC"' EXIT
cd "$HERE"
DOCKER=${NELYQOR_DOCKER:-docker}
IMG=${NELYQOR_IMAGE:-nelyqor-trading:local}
KEEP_IMG=${IMG%%:*}
BRANCH=${NELYQOR_UPDATE_BRANCH:-main}
WAIT=${NELYQOR_UPDATE_WAIT_S:-300}
STATE=${NELYQOR_UPDATE_STATE:-/var/lib/nelyqor}
HIST="$STATE/versions.log"
BACKUP_CMD=${NELYQOR_UPDATE_BACKUP_CMD:-bash scripts/sauvegarde_auto.sh}
ALERT_CMD=${NELYQOR_UPDATE_ALERT_CMD:-bash scripts/alerte.sh}
[ "$(id -u)" = 0 ] || [ -n "${NELYQOR_UPDATE_TEST:-}" ] || { echo "lancer avec sudo" >&2; exit 1; }
mkdir -p "$STATE" && touch "$HIST" || { echo "journal des versions inutilisable : $HIST" >&2; exit 1; }

log() { echo "[$(date -u +%FT%TZ)] $*"; }
die() { log "ARRÊT : $*"; exit 1; }
short() { git rev-parse --short=12 "$1"; }
hist() { printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "$2" "$3" "${4:--}" >> "$HIST"; }
alerte() { $ALERT_CMD "$1" "$2" > /dev/null 2>&1 || true; }

healthy_once() {
  local s c st
  for s in engine api; do
    c=$($DOCKER compose ps -q "$s" 2>/dev/null | head -1)
    [ -n "$c" ] || return 1
    st=$($DOCKER inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c" 2>/dev/null)
    [ "$st" = healthy ] || return 1
  done
  $DOCKER compose exec -T api python -c "import json,sys,urllib.request as u; \
sys.exit(0 if json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=5)).get('engine_alive') else 1)" \
    > /dev/null 2>&1
}
wait_healthy() {
  local t=0
  while [ "$t" -lt "$WAIT" ]; do
    healthy_once && return 0
    sleep "${NELYQOR_UPDATE_POLL_S:-5}"; t=$((t + ${NELYQOR_UPDATE_POLL_S:-5}))
  done
  return 1
}
real_flag_default_ok() {  # la version cible garde « NELYQOR_REAL_TRADING_ALLOWED:-false » pour les deux services
  local n
  n=$(git show "$1:./compose.yaml" 2>/dev/null | grep -c 'NELYQOR_REAL_TRADING_ALLOWED: \${NELYQOR_REAL_TRADING_ALLOWED:-false}')
  [ "${n:-0}" -ge 1 ] && ! git show "$1:./compose.yaml" | grep -q 'NELYQOR_REAL_TRADING_ALLOWED:-true'
}
switch_to() {  # switch_to COMMIT CONSTRUIRE(0|1) : code + image + redémarrage
  git checkout -q --detach "$1" || return 2
  if [ "$2" = 1 ]; then $DOCKER compose build > "$STATE/derniere_construction.log" 2>&1 || return 3; fi
  $DOCKER compose up -d --remove-orphans > /dev/null 2>&1 || return 4
  return 0
}
restore_previous() {  # restore_previous COMMIT : retour au code ET à l'image conservés de COMMIT
  local prev=$1 tag="$KEEP_IMG:version-$(short "$1")"
  git checkout -q --detach "$prev" || return 1
  if $DOCKER image inspect "$tag" > /dev/null 2>&1; then
    $DOCKER tag "$tag" "$IMG" || return 1
    $DOCKER compose up -d --force-recreate --remove-orphans > /dev/null 2>&1 || return 1
  else
    switch_to "$prev" 1 || return 1
  fi
  wait_healthy
}

MODE=${1:-}; shift || true
case "$MODE" in
  --verifier)
    git fetch -q origin "$BRANCH" || die "récupération des versions impossible (réseau ?)"
    log "version en service : $(short HEAD) — $(git log -1 --format='%cs %s' HEAD)"
    n=$(git rev-list --count HEAD..FETCH_HEAD)
    if [ "$n" = 0 ]; then log "à jour (aucune nouvelle version sur $BRANCH)"
    else log "$n nouvelle(s) modification(s) disponible(s) :"; git log --oneline --no-decorate HEAD..FETCH_HEAD | head -30; fi
    exit 0 ;;
  --historique)
    printf 'date\tde\tvers\tstatut\tsauvegarde\n'; cat "$HIST"; exit 0 ;;
  --appliquer)
    [ -z "$(git status --porcelain --untracked-files=no)" ] \
      || die "modifications locales du code (git status) : elles seraient perdues ; les retirer d'abord"
    git fetch -q origin "$BRANCH" || die "récupération des versions impossible (réseau ?)"
    TARGET=$(git rev-parse "${1:-FETCH_HEAD}^{commit}" 2>/dev/null) || die "version inconnue : ${1:-}"
    git merge-base --is-ancestor "$TARGET" FETCH_HEAD || die "$TARGET ne fait pas partie de origin/$BRANCH : refusé"
    CUR=$(git rev-parse HEAD)
    [ "$TARGET" != "$CUR" ] || { log "déjà à jour ($(short CUR))"; exit 0; }
    real_flag_default_ok "$TARGET" || die "la version cible modifie la valeur par défaut du drapeau du réel : refusé"
    log "mise à jour $(short "$CUR") -> $(short "$TARGET")"
    log "1/4 sauvegarde vérifiée"
    out=$($BACKUP_CMD 2>&1) || { printf '%s\n' "$out" | tail -3; hist "$(short "$CUR")" "$(short "$TARGET")" "refus-sauvegarde"; die "sauvegarde en échec : mise à jour non faite"; }
    SAVE=$(printf '%s\n' "$out" | sed -n 's/^VÉRIFIÉE \([^ ]*\).*/\1/p' | tail -1)
    log "   $SAVE"
    log "2/4 image en service conservée : $KEEP_IMG:version-$(short "$CUR")"
    $DOCKER tag "$IMG" "$KEEP_IMG:version-$(short "$CUR")" || die "image en service introuvable ($IMG)"
    log "3/4 construction et redémarrage"
    switch_to "$TARGET" 1; rc=$?
    if [ "$rc" = 3 ]; then
      git checkout -q --detach "$CUR"
      hist "$(short "$CUR")" "$(short "$TARGET")" "echec-construction" "$SAVE"
      alerte "Mise a jour ANNULEE" "construction impossible ($(short "$TARGET")) ; version $(short "$CUR") toujours en service"
      die "construction impossible (journal : $STATE/derniere_construction.log) ; aucun conteneur n'a été arrêté"
    fi
    log "4/4 contrôle de santé (≤ ${WAIT} s)"
    if [ "$rc" = 0 ] && wait_healthy; then
      hist "$(short "$CUR")" "$(short "$TARGET")" "ok" "$SAVE"
      log "MISE À JOUR RÉUSSIE : $(short "$TARGET") en service (retour possible : --revenir)"
      exit 0
    fi
    log "ÉCHEC du contrôle de santé : retour automatique à $(short "$CUR")"
    if restore_previous "$CUR"; then
      hist "$(short "$CUR")" "$(short "$TARGET")" "echec-retour-auto-ok" "$SAVE"
      alerte "Mise a jour ANNULEE" "la version $(short "$TARGET") ne démarrait pas ; retour automatique à $(short "$CUR") réussi"
      die "nouvelle version défaillante ; version précédente $(short "$CUR") rétablie et saine"
    fi
    hist "$(short "$CUR")" "$(short "$TARGET")" "echec-retour-auto-ECHEC" "$SAVE"
    alerte "Mise a jour : INTERVENTION REQUISE" "retour automatique à $(short "$CUR") non sain ; voir docs/RUNBOOKS.md"
    die "retour automatique non sain : INTERVENTION REQUISE (docs/RUNBOOKS.md, « Mise à jour / retour »)" ;;
  --revenir)
    DATA=0; REF=""
    for a in "$@"; do case "$a" in --avec-donnees) DATA=1 ;; *) REF=$a ;; esac; done
    CUR=$(git rev-parse HEAD)
    if [ -z "$REF" ]; then  # dernière mise à jour réussie ARRIVÉE sur la version en service
      line=$(awk -F'\t' -v c="$(short "$CUR")" '$3==c && $4=="ok"' "$HIST" | tail -1)
      [ -n "$line" ] || die "aucune version précédente dans $HIST : préciser le commit (--historique)"
      REF=$(printf '%s' "$line" | cut -f2); SAVE=$(printf '%s' "$line" | cut -f5)
    else
      SAVE=$(awk -F'\t' -v t="$(short "$CUR")" '$3==t && $4=="ok"' "$HIST" | tail -1 | cut -f5)
    fi
    PREV=$(git rev-parse "$REF^{commit}" 2>/dev/null) || die "version inconnue : $REF"
    [ -z "$(git status --porcelain --untracked-files=no)" ] || die "modifications locales du code : les retirer d'abord"
    real_flag_default_ok "$PREV" || die "la version demandée n'a pas le drapeau du réel à « false » par défaut : refusé"
    log "retour $(short "$CUR") -> $(short "$PREV")"
    $DOCKER tag "$IMG" "$KEEP_IMG:version-$(short "$CUR")" > /dev/null 2>&1 || true
    if [ "$DATA" = 1 ]; then
      [ -n "${SAVE:-}" ] && [ "$SAVE" != - ] && [ -f "$SAVE" ] || die "sauvegarde d'avant mise à jour introuvable ($SAVE)"
      log "restauration des données d'avant la mise à jour : $SAVE"
      $DOCKER compose stop engine api > /dev/null 2>&1 || die "arrêt du moteur et de l'API impossible"
      ${NELYQOR_UPDATE_RESTORE_CMD:-bash scripts/restore.sh} "$SAVE" || die "restauration en échec : moteur et API ARRÊTÉS, voir docs/RUNBOOKS.md"
    fi
    if restore_previous "$PREV"; then
      hist "$(short "$CUR")" "$(short "$PREV")" "retour-ok" "${SAVE:--}"
      log "RETOUR RÉUSSI : $(short "$PREV") en service"; exit 0
    fi
    hist "$(short "$CUR")" "$(short "$PREV")" "retour-ECHEC" "${SAVE:--}"
    alerte "Retour de version : INTERVENTION REQUISE" "$(short "$PREV") ne démarre pas sainement"
    die "la version $(short "$PREV") ne démarre pas sainement : INTERVENTION REQUISE" ;;
  *)
    sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
