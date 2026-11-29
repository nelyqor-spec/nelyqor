#!/usr/bin/env bash
# PATCH 8 — installation INITIALE (une seule fois, en root) de l'agent de mise à jour depuis l'iPhone.
#   cd /opt/nelyqor/nelyqor-trading && sudo scripts/installer_maj_iphone.sh
# Crée /var/lib/nelyqor/maj (état lisible par l'API, en lecture seule), installe et démarre nelyqor-maj.timer.
# Ne touche ni aux secrets, ni à .env, ni aux données, ni aux conteneurs. Désinstallation : --retirer.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "lancer avec sudo" >&2; exit 1; }
DEPOT=$(cd "$(dirname "$0")/.." && pwd)
case "${1:-}" in
  --retirer)
    systemctl disable --now nelyqor-maj.timer 2>/dev/null || true
    rm -f /etc/systemd/system/nelyqor-maj.service /etc/systemd/system/nelyqor-maj.timer
    systemctl daemon-reload; echo "agent de mise à jour retiré (état conservé dans /var/lib/nelyqor/maj)"; exit 0 ;;
esac
command -v python3 >/dev/null || { echo "python3 requis sur l'hôte" >&2; exit 1; }
[ -s "$DEPOT/secrets/owner_command_key" ] || echo "ATTENTION : secrets/owner_command_key absent : toute demande sera refusée (signature invérifiable)"
install -d -m 0755 -o root -g root /var/lib/nelyqor /var/lib/nelyqor/maj
for u in nelyqor-maj.service nelyqor-maj.timer; do
  sed "s#@DEPOT@#$DEPOT#g" "$DEPOT/deploy/systemd/$u" > "/etc/systemd/system/$u"
  chmod 0644 "/etc/systemd/system/$u"
done
systemctl daemon-reload
NELYQOR_MAJ_DIR=/var/lib/nelyqor/maj python3 -I "$DEPOT/scripts/maj_agent.py" verifier || echo "vérification initiale impossible (réseau ?) : elle sera refaite"
systemctl enable --now nelyqor-maj.timer
echo "Installé. Redémarrer l'API pour monter l'état : docker compose up -d api"
echo "Suivi : systemctl list-timers nelyqor-maj.timer ; journalctl -u nelyqor-maj.service"
