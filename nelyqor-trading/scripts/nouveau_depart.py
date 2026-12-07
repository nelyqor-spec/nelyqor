"""PATCH 22 — nouveau départ UNIQUE de la simulation (voir backend/core/depart.py).

Appelé par `scripts/mise_a_jour.sh --appliquer --nouveau-depart`, dans un conteneur ponctuel du moteur
(`docker compose run --rm --no-deps engine …`), moteur et API ARRÊTÉS. Ne jamais lancer à la main moteur en marche.

  python scripts/nouveau_depart.py verifier  [--config config/nouveau_depart.json]   rien n'est modifié
  python scripts/nouveau_depart.py appliquer [--config …] [--db /engine/engine.db] [--affichage /display/affichage.db]

Sortie : une ligne « DEPART_JSON {…} » (compte rendu), code 0 ; refus : « REFUS : … », code 2 (rien n'est modifié).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core import depart  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("verifier", "appliquer"))
    ap.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config" / "nouveau_depart.json"))
    ap.add_argument("--db", default=os.environ.get("NELYQOR_DB", "/engine/engine.db"))
    ap.add_argument("--affichage", default=os.environ.get("NELYQOR_DISPLAY_DB", "/display/affichage.db"))
    ap.add_argument("--archives", default=None, help="défaut : dossier « archives » à côté de la base du moteur")
    ap.add_argument("--version", default=os.environ.get("NELYQOR_COMMIT", "inconnue"))
    a = ap.parse_args()
    try:
        cfg = depart.lire_config(a.config)
        if a.action == "verifier":
            print("DEPART_JSON " + json.dumps({"config": cfg, "base": a.db, "version": a.version}))
            return 0
        archives = Path(a.archives) if a.archives else Path(a.db).parent / "archives"
        rec = depart.appliquer(a.db, cfg, a.version, int(time.time() * 1000), archives, a.affichage)
    except depart.DepartRefuse as e:
        print(f"REFUS : {e}")
        return 2
    print("DEPART_JSON " + json.dumps(rec, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
