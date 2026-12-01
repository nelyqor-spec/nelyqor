#!/usr/bin/env python3
"""PATCH 14.2 — récupération des clés d'accès (Face ID) DEPUIS LE SERVEUR, quand les identifiants habituels sont
indisponibles (iPhone perdu ou volé, Face ID inutilisable).

Lister / révoquer dans la base du MOTEUR (à lancer dans le conteneur du moteur) :
    docker compose exec engine python scripts/passkeys_admin.py lister
    docker compose exec engine python scripts/passkeys_admin.py revoquer <identifiant|tout>
Révoquer aussi côté AGENT de mise à jour (sur l'hôte, en root ; mémoire locale jamais effacée par le moteur) :
    sudo python3 -I scripts/passkeys_admin.py revoquer-hote <identifiant|tout>

Révocation TOTALE la plus sûre : changer la phrase de signature (scripts/set_password.py --phrase-seule, puis
redémarrer le moteur). Toute inscription signée avec l'ancienne phrase devient invalide pour le moteur ET pour
l'agent : aucune clé ancienne ne peut plus autoriser quoi que ce soit. Aucun secret n'est affiché.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

DB = Path(os.environ.get("NELYQOR_DB_PATH", "/engine/engine.db"))
MAJ = Path(os.environ.get("NELYQOR_MAJ_DIR", "/var/lib/nelyqor/maj"))


def _lire(cx: sqlite3.Connection) -> list[dict]:
    r = cx.execute("SELECT v FROM kv WHERE k='passkeys'").fetchone()
    v = json.loads(r[0]) if r else []
    return [e for e in v if isinstance(e, dict)] if isinstance(v, list) else []


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("lister", "revoquer", "revoquer-hote"):
        print(__doc__)
        return 2
    if argv[1] == "revoquer-hote":
        if len(argv) != 3:
            print("identifiant (ou « tout ») requis")
            return 2
        MAJ.mkdir(parents=True, exist_ok=True)
        f = MAJ / "passkeys_revoquees.json"
        cur = set(json.loads(f.read_text())) if f.exists() else set()
        if argv[2] == "tout":   # l'agent ne connaît les clés que par le moteur : il refusera désormais toute clé
            (MAJ / "passkeys_tout_revoque_ms").write_text(str(int(time.time() * 1000)))
        else:
            cur.add(argv[2])
        f.write_text(json.dumps(sorted(cur)))
        print("révocation enregistrée pour l'agent de mise à jour")
        return 0
    cx = sqlite3.connect(DB, timeout=30)
    with cx:
        reg = _lire(cx)
        if argv[1] == "lister":
            for e in reg:
                print(f"{e.get('id')}\t{e.get('nom')}\tajoutée {e.get('cree_ms')}\t"
                      f"{'RÉVOQUÉE' if e.get('revoquee_ms') else 'active'}")
            print(f"{len(reg)} clé(s)")
            return 0
        if len(argv) != 3:
            print("identifiant (ou « tout ») requis")
            return 2
        now, n = int(time.time() * 1000), 0
        for e in reg:
            if (argv[2] == "tout" or e.get("id") == argv[2]) and not e.get("revoquee_ms"):
                e["revoquee_ms"] = now
                n += 1
        cx.execute("INSERT OR REPLACE INTO kv(k, v, updated_ms) VALUES('passkeys', ?, ?)", (json.dumps(reg), now))
    print(f"{n} clé(s) révoquée(s) dans la base du moteur")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
