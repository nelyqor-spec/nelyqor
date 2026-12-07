#!/usr/bin/env bash
# MISE À JOUR sans réinstallation ni perte de données, avec RETOUR AUTOMATIQUE à la version précédente (phase 8).
# En root sur le serveur, depuis le dépôt (ex. /opt/nelyqor/nelyqor-trading).
#
#   sudo scripts/mise_a_jour.sh --verifier             versions disponibles (rien n'est modifié)
#   sudo scripts/mise_a_jour.sh --appliquer [COMMIT]   met à jour vers origin/main (ou COMMIT, qui doit en faire partie)
#   sudo scripts/mise_a_jour.sh --revenir [COMMIT]     revient à la version précédente (ou à COMMIT)
#   sudo scripts/mise_a_jour.sh --revenir --avec-donnees   idem + restaure la sauvegarde faite AVANT la mise à jour
#   sudo scripts/mise_a_jour.sh --historique           versions installées (journal)
#   sudo scripts/mise_a_jour.sh --appliquer [COMMIT] --nouveau-depart
#        PATCH 22 : idem + NOUVEAU DÉPART UNIQUE de la simulation (config/nouveau_depart.json de la version cible) :
#        après la sauvegarde vérifiée et la construction, moteur et API arrêtés, archive intégrale séparée de la base,
#        portefeuille de simulation remis au capital indiqué, copie d'affichage vidée, date et version enregistrées.
#        Jamais sans cette option ; un identifiant déjà appliqué est TOUJOURS refusé (marqueur $STATE/nouveau_depart.json
#        ET historique dans la base). En cas d'échec du contrôle de santé : retour automatique ET restauration de la
#        sauvegarde faite juste avant (l'ancienne version ne connaît pas le nouveau départ).
#        PATCH 24 : si la version cible est DÉJÀ en service, le départ se fait SUR PLACE (aucune construction, même
#        image) avec exactement les mêmes garanties : drapeau du réel, sauvegarde vérifiée, image conservée, refus
#        d'un second départ, retour et restauration automatiques. Sans --nouveau-depart : « déjà à jour », rien fait.
#
# Ce que fait --appliquer, dans cet ordre (le moindre échec arrête tout, la version en service reste en place) :
#  1. refuse s'il y a des modifications locales du code suivi (elles seraient perdues ; secrets/ et .env ne sont pas
#     suivis : jamais touchés) ;
#  2. refuse une version qui changerait la valeur par défaut du drapeau serveur du réel (doit rester « false ») ;
#  3. sauvegarde VÉRIFIÉE (scripts/sauvegarde_auto.sh : chiffrée, authentifiée, déchiffrée et contrôlée) ;
#  4. garde l'image en service sous le nom nelyqor-trading:version-<commit> (retour instantané, sans reconstruction) ;
#  5. construit la nouvelle image dans une copie séparée du code (git worktree), AVANT de toucher au code en service
#     et aux conteneurs (échec de construction : rien n'est modifié ni arrêté) ;
#  6. redémarre TOUTE la pile, Caddy compris (les VOLUMES — base du moteur, état, audit, certificats — ne sont
#     jamais supprimés) ;
#  7. contrôle de santé, en NELYQOR_UPDATE_WAIT_S (420 s) : moteur et API « healthy », moteur vivant vu par l'API, ET
#     battement de cœur écrit par le NOUVEAU moteur (postérieur à son démarrage), NELYQOR_UPDATE_STABLE (4) succès
#     CONSÉCUTIFS espacés de NELYQOR_UPDATE_POLL_S (15 s) : une version qui tombe après une minute est refusée ;
#  8. en cas d'échec : RETOUR AUTOMATIQUE à l'image et au code précédents, puis alerte.
# Les données ne sont jamais rembobinées automatiquement (la simulation continue sans perdre d'historique) ; si une
# nouvelle version a abîmé des données, `--revenir --avec-donnees` restaure la sauvegarde de l'étape 3.
# Limite : une migration de schéma faite par la nouvelle version n'est pas défaite par le retour automatique (les
# anciennes versions ignorent les tables ajoutées) ; `--avec-donnees` rétablit exactement l'état d'avant.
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
WAIT=${NELYQOR_UPDATE_WAIT_S:-420}
POLL=${NELYQOR_UPDATE_POLL_S:-15}
STABLE=${NELYQOR_UPDATE_STABLE:-4}
KEEP_VERSIONS=${NELYQOR_UPDATE_KEEP_IMAGES:-5}
STATE=${NELYQOR_UPDATE_STATE:-/var/lib/nelyqor}
HIST="$STATE/versions.log"
BACKUP_CMD=${NELYQOR_UPDATE_BACKUP_CMD:-bash scripts/sauvegarde_auto.sh}
ALERT_CMD=${NELYQOR_UPDATE_ALERT_CMD:-bash scripts/alerte.sh}
RESTORE_CMD=${NELYQOR_UPDATE_RESTORE_CMD:-bash scripts/restore.sh}
# PATCH 22 : conteneur PONCTUEL du moteur (mêmes volumes), moteur et API arrêtés
DEPART_CMD=${NELYQOR_UPDATE_DEPART_CMD:-$DOCKER compose run --rm --no-deps -T engine python scripts/nouveau_depart.py appliquer}
DEPART_MARK="$STATE/nouveau_depart.json"
[ "$(id -u)" = 0 ] || [ -n "${NELYQOR_UPDATE_TEST:-}" ] || { echo "lancer avec sudo" >&2; exit 1; }
mkdir -p "$STATE" && touch "$HIST" || { echo "journal des versions inutilisable : $HIST" >&2; exit 1; }

log() { echo "[$(date -u +%FT%TZ)] $*"; }
die() { log "ARRÊT : $*"; exit 1; }
short() { git rev-parse --short=12 "$1"; }
hist() { printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "$2" "$3" "${4:--}" >> "$HIST"; }
alerte() { $ALERT_CMD "$1" "$2" > /dev/null 2>&1 || true; }

healthy_once() {
  local s c st started
  for s in engine api; do
    c=$($DOCKER compose ps -q "$s" 2>/dev/null | head -1)
    [ -n "$c" ] || return 1
    st=$($DOCKER inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c" 2>/dev/null)
    [ "$st" = healthy ] || return 1
  done
  $DOCKER compose exec -T api python -c "import json,sys,urllib.request as u; \
sys.exit(0 if json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=5)).get('engine_alive') else 1)" \
    > /dev/null 2>&1 || return 1
  # contre-expertise : le battement lu doit venir du NOUVEAU moteur (écrit après son démarrage), pas de l'ancien
  c=$($DOCKER compose ps -q engine 2>/dev/null | head -1)
  started=$(date -d "$($DOCKER inspect -f '{{.State.StartedAt}}' "$c" 2>/dev/null)" +%s 2>/dev/null) || return 1
  $DOCKER compose exec -T engine python -c "import json,sqlite3,sys; \
r=sqlite3.connect('file:/engine/engine.db?mode=ro',uri=True).execute(\"select v from kv where k='engine_heartbeat'\").fetchone(); \
h=json.loads(r[0]) if r else {}; sys.exit(0 if h and h['ts']/1000>float(sys.argv[1]) and not h.get('boucle_figee') else 1)" \
    "$started" > /dev/null 2>&1
}
wait_healthy() {  # STABLE succès CONSÉCUTIFS avant WAIT secondes
  local t=0 ok=0
  while [ "$t" -lt "$WAIT" ]; do
    if healthy_once; then ok=$((ok + 1)); [ "$ok" -ge "$STABLE" ] && return 0; else ok=0; fi
    sleep "$POLL"; t=$((t + POLL))
  done
  return 1
}
real_flag_default_ok() {  # TOUTES les mentions du drapeau du réel dans compose.yaml : « ${…:-false} » exactement
  local f bad n
  f=$(git show "$1:./compose.yaml" 2>/dev/null) || return 1
  n=$(printf '%s\n' "$f" | grep -c 'NELYQOR_REAL_TRADING_ALLOWED')
  bad=$(printf '%s\n' "$f" | grep 'NELYQOR_REAL_TRADING_ALLOWED' \
        | grep -cv '^[[:space:]]*NELYQOR_REAL_TRADING_ALLOWED: \${NELYQOR_REAL_TRADING_ALLOWED:-false}[[:space:]]*$')
  [ "${n:-0}" -ge 1 ] && [ "${bad:-1}" = 0 ]
}
build_candidate() {  # build_candidate COMMIT : image construite depuis une copie séparée (code en service intact)
  local wt rel rc
  wt=$(mktemp -d /tmp/nelyqor-maj-src.XXXXXX) && rmdir "$wt"
  rel=$(git rev-parse --show-prefix)
  git worktree add -q --detach "$wt" "$1" || return 1
  $DOCKER build -t "$KEEP_IMG:candidat" "$wt/$rel" --build-arg NELYQOR_COMMIT="$(git rev-parse "$1")" > "$STATE/derniere_construction.log" 2>&1; rc=$?
  git worktree remove --force "$wt" > /dev/null 2>&1 || rm -rf "$wt"
  return "$rc"
}
switch_to() {  # switch_to COMMIT : code + image candidate + redémarrage de TOUTE la pile (Caddy compris)
  git checkout -q --detach "$1" || return 2
  $DOCKER tag "$KEEP_IMG:candidat" "$IMG" || return 3
  $DOCKER compose up -d --force-recreate --remove-orphans > /dev/null 2>&1 || return 4
  return 0
}
purge_old_images() {  # garde les KEEP_VERSIONS images de version les plus récentes (disque)
  $DOCKER image ls "$KEEP_IMG" --format '{{.Tag}}' 2>/dev/null | grep '^version-' | tail -n +"$((KEEP_VERSIONS + 1))" \
    | while read -r t; do $DOCKER rmi "$KEEP_IMG:$t" > /dev/null 2>&1 || true; done
}
restore_previous() {  # restore_previous COMMIT : retour au code ET à l'image conservés de COMMIT
  local prev=$1 tag="$KEEP_IMG:version-$(short "$1")"
  git checkout -q --detach "$prev" || return 1
  if $DOCKER image inspect "$tag" > /dev/null 2>&1; then
    $DOCKER tag "$tag" "$IMG" || return 1
    $DOCKER compose up -d --force-recreate --remove-orphans > /dev/null 2>&1 || return 1
  else
    build_candidate "$prev" && switch_to "$prev" || return 1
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
    DEPART=0; REF=""
    for a in "$@"; do case "$a" in --nouveau-depart) DEPART=1 ;; *) REF=$a ;; esac; done
    [ -z "$(git status --porcelain --untracked-files=no)" ] \
      || die "modifications locales du code (git status) : elles seraient perdues ; les retirer d'abord"
    git fetch -q origin "$BRANCH" || die "récupération des versions impossible (réseau ?)"
    TARGET=$(git rev-parse "${REF:-FETCH_HEAD}^{commit}" 2>/dev/null) || die "version inconnue : ${REF:-}"
    git merge-base --is-ancestor "$TARGET" FETCH_HEAD || die "$TARGET ne fait pas partie de origin/$BRANCH : refusé"
    CUR=$(git rev-parse HEAD)
    SURPLACE=0
    if [ "$TARGET" = "$CUR" ]; then
      [ "$DEPART" = 1 ] || { log "déjà à jour ($(short "$CUR"))"; exit 0; }
      # PATCH 24 : version déjà en service + --nouveau-depart : départ SUR PLACE (même code, même image, aucune
      # construction) ; tous les autres contrôles, la sauvegarde vérifiée et les retours automatiques sont identiques
      SURPLACE=1
    fi
    real_flag_default_ok "$TARGET" || die "la version cible modifie la valeur par défaut du drapeau du réel : refusé"
    DEPART_ID=""
    if [ "$DEPART" = 1 ]; then
      DEPART_ID=$(git show "$TARGET:./config/nouveau_depart.json" 2>/dev/null | python3 -c \
        "import json,sys; print(json.load(sys.stdin)['id'])" 2>/dev/null) \
        || die "la version cible ne contient pas de config/nouveau_depart.json valide : refusé"
      if [ -f "$DEPART_MARK" ] && python3 -c "import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get('id')==sys.argv[2] else 1)" \
           "$DEPART_MARK" "$DEPART_ID" 2>/dev/null; then
        die "nouveau départ « $DEPART_ID » déjà appliqué ($DEPART_MARK) : jamais deux fois"
      fi
      log "NOUVEAU DÉPART demandé : « $DEPART_ID » (une seule fois)"
    fi
    if [ "$SURPLACE" = 1 ]; then
      log "version $(short "$CUR") déjà en service : nouveau départ SUR PLACE (aucune construction, même image)"
    else
      log "mise à jour $(short "$CUR") -> $(short "$TARGET")"
    fi
    log "1/4 sauvegarde vérifiée"
    out=$($BACKUP_CMD 2>&1); brc=$?
    SAVE=$(printf '%s\n' "$out" | sed -n 's/^VÉRIFIÉE \([^ ]*\).*/\1/p' | tail -1)
    if [ -z "$SAVE" ]; then  # aucune sauvegarde locale VÉRIFIÉE : on ne touche à rien
      printf '%s\n' "$out" | tail -3; hist "$(short "$CUR")" "$(short "$TARGET")" "refus-sauvegarde"
      die "sauvegarde en échec : mise à jour non faite"
    fi
    # sauvegarde locale vérifiée mais externalisation en échec : elle a déjà alerté ; la mise à jour peut continuer
    [ "$brc" = 0 ] || log "   ATTENTION : $(printf '%s\n' "$out" | tail -1) (sauvegarde locale vérifiée : on continue)"
    log "   $SAVE"
    log "2/4 image en service conservée : $KEEP_IMG:version-$(short "$CUR")"
    $DOCKER tag "$IMG" "$KEEP_IMG:version-$(short "$CUR")" || die "image en service introuvable ($IMG)"
    if [ "$SURPLACE" = 1 ]; then
      log "3/4 aucune construction (version déjà en service), nouveau départ puis redémarrage"
    else
      log "3/4 construction (copie séparée), puis redémarrage"
    fi
    if [ "$SURPLACE" = 0 ] && ! build_candidate "$TARGET"; then
      hist "$(short "$CUR")" "$(short "$TARGET")" "echec-construction" "$SAVE"
      alerte "Mise a jour ANNULEE" "construction impossible ($(short "$TARGET")) ; version $(short "$CUR") toujours en service"
      die "construction impossible (journal : $STATE/derniere_construction.log) ; aucun conteneur n'a été arrêté"
    fi
    DEPART_OK=0
    if [ "$DEPART" = 1 ]; then
      log "   nouveau départ : arrêt du moteur et de l'API, archive, remise à zéro de la simulation"
      # PATCH 23 : journaux des conteneurs conservés AVANT leur recréation (Docker les efface avec le conteneur)
      JLOG="$STATE/journaux-avant-$DEPART_ID-$(date -u +%Y%m%dT%H%M%SZ).log.gz"
      if (umask 077; $DOCKER compose logs --no-color --timestamps engine api 2>/dev/null | gzip -c > "$JLOG") \
           && [ -s "$JLOG" ]; then
        log "   journaux du moteur et de l'API conservés : $JLOG"
      else
        log "   ATTENTION : journaux des conteneurs non conservés (la base et la sauvegarde chiffrée le sont)"
      fi
      git checkout -q --detach "$TARGET" && { [ "$SURPLACE" = 1 ] || $DOCKER tag "$KEEP_IMG:candidat" "$IMG"; } \
        && $DOCKER compose stop engine api > /dev/null 2>&1 || die "arrêt pour le nouveau départ impossible : INTERVENTION REQUISE"
      sleep "${NELYQOR_UPDATE_DEPART_PAUSE_S:-20}"   # le dernier battement du moteur arrêté doit vieillir (contrôle du script)
      dout=$($DEPART_CMD 2>&1); drc=$?
      printf '%s\n' "$dout" | grep -E '^(REFUS|DEPART_JSON)' | cut -c1-400
      if [ "$drc" != 0 ] || ! printf '%s\n' "$dout" | grep -q '^DEPART_JSON '; then
        # refus ou échec : la transaction n'a rien modifié ; la version précédente repart avec ses données
        hist "$(short "$CUR")" "$(short "$TARGET")" "refus-nouveau-depart" "$SAVE"
        restore_previous "$CUR" || true
        alerte "Mise a jour ANNULEE" "nouveau départ refusé ou en échec ; version $(short "$CUR") rétablie, données inchangées"
        die "nouveau départ non appliqué ; version $(short "$CUR") rétablie, données inchangées"
      fi
      DEPART_OK=1
      $DOCKER compose up -d --force-recreate --remove-orphans > /dev/null 2>&1; rc=$?
    else
      switch_to "$TARGET"; rc=$?
    fi
    log "4/4 contrôle de santé (≤ ${WAIT} s, ${STABLE} succès consécutifs)"
    if [ "$rc" = 0 ] && wait_healthy; then
      if [ "$DEPART_OK" = 1 ]; then
        printf '%s\n' "$dout" | sed -n 's/^DEPART_JSON //p' | tail -1 | python3 -c "import json,sys; r=json.load(sys.stdin); \
r.update(commit=sys.argv[1], sauvegarde_avant=sys.argv[2]); open(sys.argv[3],'w').write(json.dumps(r, indent=1))" \
          "$(git rev-parse "$TARGET")" "$SAVE" "$DEPART_MARK" || log "   ATTENTION : marqueur $DEPART_MARK non écrit (l'historique de la base refuse quand même un second départ)"
        hist "$(short "$CUR")" "$(short "$TARGET")" "ok-nouveau-depart" "$SAVE"
        log "NOUVEAU DÉPART « $DEPART_ID » enregistré ($DEPART_MARK)"
      else
        hist "$(short "$CUR")" "$(short "$TARGET")" "ok" "$SAVE"
      fi
      purge_old_images
      log "MISE À JOUR RÉUSSIE : $(short "$TARGET") en service (retour possible : --revenir)"
      exit 0
    fi
    log "ÉCHEC du contrôle de santé : retour automatique à $(short "$CUR")"
    if [ "$DEPART_OK" = 1 ]; then
      # l'ancienne version ne connaît pas le nouveau départ : on rétablit AUSSI les données d'avant (sauvegarde vérifiée)
      log "   restauration des données d'avant le nouveau départ : $SAVE"
      $DOCKER compose stop engine api > /dev/null 2>&1
      if ! $RESTORE_CMD "$SAVE"; then
        hist "$(short "$CUR")" "$(short "$TARGET")" "echec-restauration-ECHEC" "$SAVE"
        alerte "Mise a jour : INTERVENTION REQUISE" "restauration d'avant nouveau départ en échec ; moteur et API ARRÊTÉS"
        die "restauration en échec : moteur et API ARRÊTÉS, voir docs/RUNBOOKS.md"
      fi
    fi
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
    fi
    PREV=$(git rev-parse "$REF^{commit}" 2>/dev/null) || die "version inconnue : $REF"
    # données à restaurer : la sauvegarde faite en QUITTANT la version demandée (dernière mise à jour réussie depuis elle)
    SAVE=$(awk -F'\t' -v p="$(short "$PREV")" '$2==p && $4=="ok"' "$HIST" | tail -1 | cut -f5)
    [ -z "$(git status --porcelain --untracked-files=no)" ] || die "modifications locales du code : les retirer d'abord"
    real_flag_default_ok "$PREV" || die "la version demandée n'a pas le drapeau du réel à « false » par défaut : refusé"
    # PATCH 22 : une version antérieure au nouveau départ ne le connaît pas (capital de 100 €) : données d'avant exigées
    if [ -f "$DEPART_MARK" ] && [ "$DATA" = 0 ] && ! git cat-file -e "$PREV:./backend/core/depart.py" 2>/dev/null; then
      die "version antérieure au nouveau départ : utiliser --revenir $REF --avec-donnees (sinon portefeuille incohérent)"
    fi
    log "retour $(short "$CUR") -> $(short "$PREV")"
    $DOCKER tag "$IMG" "$KEEP_IMG:version-$(short "$CUR")" > /dev/null 2>&1 || true
    if [ "$DATA" = 1 ]; then
      [ -n "${SAVE:-}" ] && [ "$SAVE" != - ] && [ -f "$SAVE" ] || die "sauvegarde d'avant mise à jour introuvable ($SAVE)"
      log "restauration des données d'avant la mise à jour : $SAVE"
      $DOCKER compose stop engine api > /dev/null 2>&1 || die "arrêt du moteur et de l'API impossible"
      $RESTORE_CMD "$SAVE" || die "restauration en échec : moteur et API ARRÊTÉS, voir docs/RUNBOOKS.md"
    fi
    if restore_previous "$PREV"; then
      hist "$(short "$CUR")" "$(short "$PREV")" "retour-ok" "${SAVE:--}"
      log "RETOUR RÉUSSI : $(short "$PREV") en service"; exit 0
    fi
    hist "$(short "$CUR")" "$(short "$PREV")" "retour-ECHEC" "${SAVE:--}"
    alerte "Retour de version : INTERVENTION REQUISE" "$(short "$PREV") ne démarre pas sainement"
    die "la version $(short "$PREV") ne démarre pas sainement : INTERVENTION REQUISE" ;;
  *)
    sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
