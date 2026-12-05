#!/usr/bin/env python3
"""PATCH 16 — vérifie les portefeuilles du moteur d'essai à partir de leurs bases (lecture seule).

  python scripts/verifier_essai.py <dossier_essai>        # code de sortie 1 si une anomalie est trouvée
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.essai.verification import verifier_dossier  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    pb, resumes = verifier_dossier(Path(sys.argv[1]))
    print(json.dumps({"anomalies": pb, "bras": resumes}, indent=1, ensure_ascii=False))
    return 1 if pb else 0


if __name__ == "__main__":
    raise SystemExit(main())
