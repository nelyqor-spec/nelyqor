"""Numéro de la version officielle (regroupe les patchs 14.2, 15 et 16 — voir docs/VERSION_2026_12.md)."""
import os
import re

VERSION = "2026.12.0"
# PATCH 17 : commit de l'image EN SERVICE (argument de construction NELYQOR_COMMIT, scripts/mise_a_jour.sh) ;
# « inconnu » pour une image construite à la main. Jamais déduit du dépôt (qui peut être en avance sur l'image).
_c = os.environ.get("NELYQOR_COMMIT", "")
COMMIT = _c if re.fullmatch(r"[0-9a-f]{7,40}", _c) else "inconnu"
