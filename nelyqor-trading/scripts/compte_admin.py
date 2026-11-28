#!/usr/bin/env python3
"""Administration du compte propriétaire depuis le SERVEUR (phase 8), sans passer par l'application.

À lancer dans le conteneur de l'API (seul à ouvrir api.db) :
    docker compose exec -T api python scripts/compte_admin.py --etat
    docker compose exec -T api python scripts/compte_admin.py --fermer-sessions
    docker compose exec -T api python scripts/compte_admin.py --reinitialiser-2fa
(scripts/revoquer_acces.sh --sessions et --2fa le font pour vous.)

--fermer-sessions     : ferme les sessions de TOUS les appareils. Depuis la phase 8, elles survivent au redémarrage
                        de l'API : redémarrer ne suffit plus.
--reinitialiser-2fa   : téléphone perdu ET codes de récupération perdus. Désactive la double authentification et
                        ferme toutes les sessions ; la réactiver ensuite dans Réglages › Sécurité.
                        L'accès SSH au serveur (clé) est la preuve d'identité.
--debloquer-2fa       : le second facteur est bloqué après 10 codes faux en 24 h (mot de passe juste) : quelqu'un
                        connaît sans doute votre mot de passe. Changez-le d'abord (revoquer_acces.sh --mot-de-passe),
                        puis débloquez.
--etat                : double authentification active ou non, codes restants, appareils connectés (sans secret).
Rien de secret n'est affiché ; chaque action est inscrite au journal d'audit de l'API."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.api.auth import AuthManager, parse_owner_secret  # noqa: E402
from backend.core.config import Settings  # noqa: E402
from backend.storage.channels import open_api_db  # noqa: E402


def main(argv: list[str], settings: Settings | None = None) -> int:
    ops = {"--etat", "--fermer-sessions", "--reinitialiser-2fa", "--debloquer-2fa"}
    if len(argv) != 1 or argv[0] not in ops:
        print(__doc__)
        return 2
    s = settings or Settings(role="api")
    db = open_api_db(s.api_file)
    pw_hash, user = parse_owner_secret(s.read_secret("owner_password_hash"))
    auth = AuthManager(pw_hash, username=user, store=db)
    op = argv[0]
    if op == "--fermer-sessions":
        n = auth.revoke_others(None)
        print(f"{n} session(s) fermée(s) : se reconnecter sur chaque appareil.")
    elif op == "--reinitialiser-2fa":
        auth.disable_2fa(keep_sid=None)
        print("Double authentification désactivée et sessions fermées. La réactiver : Réglages › Sécurité.")
    elif op == "--debloquer-2fa":
        auth.unblock_2fa()
        print("Second facteur débloqué (compteur d'échecs remis à zéro).")
    if op != "--etat":
        db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                (int(time.time() * 1000), "serveur", f"compte_admin {op}", "ssh", 1, "{}"))
    st = {**auth.twofa_status(), "appareils": [{k: d[k] for k in ("appareil", "ip", "vue_ms")} for d in auth.devices()]}
    print(json.dumps(st, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
