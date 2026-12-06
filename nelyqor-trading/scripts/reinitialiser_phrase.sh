#!/usr/bin/env bash
# PATCH 17 — Réinitialiser la « Nelyqor Trading — Phrase secrète de confirmation » (phrase de signature) DEPUIS LE
# SERVEUR, avec un accès administrateur (sudo). À lancer dans le dépôt, ex. /opt/nelyqor/nelyqor-trading.
#
#   sudo scripts/reinitialiser_phrase.sh                 nouvelle phrase (saisie masquée, deux fois)
#   sudo scripts/reinitialiser_phrase.sh --fermer-sessions   idem + ferme les sessions de tous les appareils
#   sudo scripts/reinitialiser_phrase.sh --verifier      contrôle des prérequis seulement (aucune modification)
#   sudo scripts/reinitialiser_phrase.sh --annuler       revient à la phrase PRÉCÉDENTE (dernière copie de sécurité)
#
# Garanties :
# - la phrase actuelle n'est JAMAIS affichée ni transmise : le serveur ne la connaît pas (il ne garde qu'une clé qui en
#   est dérivée, PBKDF2-SHA256 600 000 itérations) ; elle ne peut donc pas être « retrouvée », seulement remplacée ;
# - la nouvelle phrase est saisie MASQUÉE dans un conteneur SANS réseau ; elle n'est écrite nulle part en clair (ni
#   fichier, ni journal, ni GitHub) : seuls un nouveau sel (public) et une nouvelle clé dérivée sont écrits ;
# - l'obligation de confirmation reste entière : activation du réel, liquidation et mises à jour exigent toujours la
#   phrase (ou Face ID pour les mises à jour seulement, après nouvelle inscription) ;
# - l'ancienne clé dérivée et l'ancien sel sont gardés (root, 600) pour pouvoir annuler : --annuler ;
# - le journal $STATE/securite.log reçoit une ligne datée SANS aucun secret.
# Conséquences : les clés Face ID inscrites avec l'ancienne phrase ne sont plus reconnues (les réinscrire dans
# Réglages › Sécurité et Face ID) ; une commande signée en attente avec l'ancienne phrase est refusée.
set -euo pipefail
cd "$(dirname "$0")/.."
LIBELLE="Nelyqor Trading — Phrase secrète de confirmation"
SEC="${NELYQOR_SECRETS_DIR:-$(pwd)/secrets}"
STATE="${NELYQOR_UPDATE_STATE:-/var/lib/nelyqor}"
IMG="${NELYQOR_IMAGE:-nelyqor-trading:local}"
UID_APP=10001
die() { echo "ÉCHEC : $*" >&2; exit 1; }
ok() { echo "  ✔ $*"; }
[ "$(id -u)" = 0 ] || die "accès administrateur requis : relancer avec sudo"
MODE=nouvelle; FERMER=0
for a in "$@"; do
  case "$a" in
    --verifier) MODE=verifier ;; --annuler) MODE=annuler ;; --fermer-sessions) FERMER=1 ;;
    -h|--aide) sed -n '2,22p' "$0"; exit 0 ;;
    *) die "option inconnue : $a (voir --aide)" ;;
  esac
done
journal() { install -d -m 700 "$STATE"; printf '%s %s (par %s)\n' "$(date -u +%FT%TZ)" "$1" "${SUDO_USER:-root}" >> "$STATE/securite.log"; chmod 600 "$STATE/securite.log"; }
droits() {
  chown "$UID_APP:$UID_APP" "$SEC/owner_command_key" "$SEC/owner_command_salt"
  chmod 600 "$SEC/owner_command_key"; chmod 644 "$SEC/owner_command_salt"   # sel PUBLIC (servi par Caddy)
}
moteur_sain() {  # recrée le moteur (il ne lit sa clé qu'au démarrage) et attend « healthy » (3 min au plus)
  docker compose up -d --force-recreate engine >/dev/null
  for _ in $(seq 1 36); do
    if docker compose ps engine 2>/dev/null | grep -q "(healthy)"; then ok "moteur redémarré et en bonne santé"; return 0; fi
    sleep 5
  done
  echo "  ⚠ le moteur n'est pas « healthy » après 3 min : voir « sudo docker compose logs --tail 50 engine »" >&2
  return 1
}
sel_servi() {  # le sel lu par l'iPhone (Caddy, /meta/command_salt) doit être le nouveau
  local dom; dom=$(grep -E '^NELYQOR_DOMAIN=' .env 2>/dev/null | cut -d= -f2- || true)
  if [ -z "$dom" ]; then echo "  (domaine absent de .env : vérification du sel servi ignorée)"; return 0; fi
  if [ "$(curl -fsS --max-time 10 "https://$dom/meta/command_salt" 2>/dev/null | tr -d '\n')" = "$(tr -d '\n' < "$SEC/owner_command_salt")" ]; then
    ok "nouveau sel servi à l'iPhone par https://$dom/meta/command_salt"
  else
    docker compose up -d --force-recreate caddy >/dev/null && ok "Caddy recréé pour servir le nouveau sel"
  fi
}

# ---------------------------------------------------------------- prérequis (aucune modification)
command -v docker >/dev/null || die "docker introuvable"
[ -f compose.yaml ] || die "compose.yaml introuvable : lancer depuis le dépôt (ex. /opt/nelyqor/nelyqor-trading)"
[ -s "$SEC/owner_password_hash" ] || die "secrets/owner_password_hash absent : installation incomplète (scripts/install_serveur.sh)"
docker image inspect "$IMG" >/dev/null 2>&1 || die "image $IMG absente"
[ "$(grep -c 'NELYQOR_REAL_TRADING_ALLOWED:-false' compose.yaml)" = 2 ] || die "compose.yaml : drapeau du réel modifié — arrêt par prudence"
ok "prérequis : accès administrateur, dépôt, image $IMG, drapeau du réel par défaut à false"
[ -s "$SEC/owner_command_key" ] && ok "clé de signature actuelle présente (son contenu n'est jamais affiché)" \
  || echo "  (aucune phrase définie aujourd'hui : elle sera créée)"
[ "$MODE" = verifier ] && { echo "Vérification seulement : rien n'a été modifié."; exit 0; }

# ---------------------------------------------------------------- annulation : retour à la phrase précédente
if [ "$MODE" = annuler ]; then
  D=$(ls -1d "$STATE"/phrase/*/ 2>/dev/null | sort | tail -1 || true)
  [ -n "$D" ] && [ -s "$D/owner_command_key" ] && [ -s "$D/owner_command_salt" ] || die "aucune copie de sécurité dans $STATE/phrase/"
  install -m 600 "$D/owner_command_key" "$SEC/.owner_command_key.tmp" && mv -f "$SEC/.owner_command_key.tmp" "$SEC/owner_command_key"
  cat "$D/owner_command_salt" > "$SEC/owner_command_salt"   # en place : même inode (fichier lié dans Caddy)
  droits
  mv "$D" "${D%/}.restauree"
  journal "phrase secrète de confirmation : retour à la phrase précédente (copie ${D%/})"
  moteur_sain || true; sel_servi
  echo "Phrase PRÉCÉDENTE rétablie. Les clés Face ID inscrites avec elle sont de nouveau reconnues."
  exit 0
fi

# ---------------------------------------------------------------- nouvelle phrase
D="$STATE/phrase/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$STATE/phrase" "$D"
if [ -s "$SEC/owner_command_key" ]; then
  cp -p "$SEC/owner_command_key" "$SEC/owner_command_salt" "$D/" && chmod 600 "$D"/* && chown root:root "$D"/*
  ok "ancienne clé dérivée et ancien sel mis de côté (root, 600) : $D"
fi
AVANT=$(sha256sum "$SEC/owner_command_key" 2>/dev/null | cut -c1-64 || echo aucune)
echo
echo "Identifiant à enregistrer dans votre gestionnaire de mots de passe : « $LIBELLE »"
echo "Règles : 16 caractères au moins, DIFFÉRENTE du mot de passe de connexion. Rien ne s'affiche pendant la saisie."
echo "Conseil : enregistrez-la d'abord dans le gestionnaire, puis copiez-la ici (deux fois)."
docker run --rm -it --network none --user 0 -e NELYQOR_ROLE=lab -v "$SEC:/out" "$IMG" \
  python scripts/set_password.py /out/owner_password_hash --phrase-seule \
  || { rmdir "$D" 2>/dev/null || true; die "saisie interrompue ou refusée : AUCUNE modification (phrase actuelle conservée)"; }
APRES=$(sha256sum "$SEC/owner_command_key" | cut -c1-64)
[ "$AVANT" != "$APRES" ] || die "la clé n'a pas changé : rien n'a été appliqué"
droits
ok "nouvelle clé dérivée et nouveau sel écrits (aucune phrase en clair sur le disque)"
journal "phrase secrète de confirmation réinitialisée (copie de l'ancienne clé : $D)"
moteur_sain || echo "  → en cas de problème : sudo scripts/reinitialiser_phrase.sh --annuler"
sel_servi
if [ "$FERMER" = 1 ]; then
  docker compose exec -T api python scripts/compte_admin.py --fermer-sessions >/dev/null && ok "sessions de tous les appareils fermées"
fi
cat <<EOF

Terminé. Sur l'iPhone :
  1. Réglages › Sécurité et Face ID › « Vérifier ma phrase de signature… » : saisir la NOUVELLE phrase (aucun effet).
  2. Face ID : les clés inscrites avec l'ancienne phrase ne sont plus reconnues ; « Configurer Face ID… » pour la
     réinscrire (mot de passe, code à 6 chiffres, nouvelle phrase, puis Face ID).
Le trading réel n'est pas modifié (toujours désactivé). Annuler : sudo scripts/reinitialiser_phrase.sh --annuler
EOF
