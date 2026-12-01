"""PATCH 15b — magasin de bougies des graphiques (fichiers JSON par marché / unité / année, écriture atomique).

Séparé de la base du moteur et du magasin du laboratoire. Lu en LECTURE SEULE par l'API.
- Les bougies sont celles renvoyées par l'API publique Bitvavo, sans transformation : aucune bougie inventée, aucun
  trou comblé, aucune conversion de devise (marchés -EUR uniquement, prix en euros).
- Une bougie incohérente (plus haut < ouverture/clôture, plus bas > ouverture/clôture, prix ≤ 0, volume < 0) est
  REJETÉE et comptée, jamais corrigée.
- La première bougie renvoyée par Bitvavo pour un marché fait foi comme première cotation.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

UNITES_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
MARCHE_RE = re.compile(r"^[A-Z0-9]{1,15}-EUR$")
SOURCE = "API publique Bitvavo — GET /{marché}/candles (aucune clé)"


def _ecrire_atomique(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _annee(ts: int) -> int:
    return datetime.fromtimestamp(ts / 1000, UTC).year


def valide(b: list[float]) -> bool:
    _, o, h, lo, c, v = b
    return min(o, h, lo, c) > 0 and v >= 0 and h >= max(o, c) and lo <= min(o, c)


class Magasin:
    def __init__(self, racine: str | Path) -> None:
        self.racine = Path(racine)

    def _dir(self, marche: str, unite: str) -> Path:
        if not MARCHE_RE.match(marche) or unite not in UNITES_MS:
            raise ValueError("marché ou unité invalide")
        return self.racine / marche / unite

    def meta(self, marche: str) -> dict[str, Any]:
        p = self.racine / marche / "meta.json"
        try:
            return json.loads(p.read_text()) if p.exists() else {}
        except ValueError:
            return {}

    def ecrire_meta(self, marche: str, meta: dict[str, Any]) -> None:
        _ecrire_atomique(self.racine / marche / "meta.json", meta)

    def ajouter(self, marche: str, unite: str, lignes: list[list[Any]], now_ms: int | None = None) -> dict[str, int]:
        """Fusionne des bougies Bitvavo ([ts, o, h, l, c, v] en texte ou nombres). Bougie NON CLÔTURÉE exclue."""
        now = now_ms or int(time.time() * 1000)
        pas = UNITES_MS[unite]
        par_annee: dict[int, dict[int, list[float]]] = {}
        rejetees = 0
        for r in lignes:
            try:
                b: list[float] = [int(r[0]), *(float(x) for x in r[1:6])]
            except (TypeError, ValueError, IndexError):
                rejetees += 1
                continue
            t = int(b[0])
            if t % pas or t + pas > now:                  # horodatage non aligné ou bougie encore en formation
                continue
            if not valide(b):
                rejetees += 1
                continue
            par_annee.setdefault(_annee(t), {})[t] = b
        d = self._dir(marche, unite)
        nouvelles = 0
        for an, bs in par_annee.items():
            p = d / f"{an}.json"
            exist = {int(x[0]): x for x in (json.loads(p.read_text()) if p.exists() else [])}
            avant = len(exist)
            exist.update(bs)
            nouvelles += len(exist) - avant
            _ecrire_atomique(p, [exist[t] for t in sorted(exist)])
        return {"nouvelles": nouvelles, "rejetees": rejetees}

    def annees(self, marche: str, unite: str) -> list[int]:
        d = self._dir(marche, unite)
        return sorted(int(p.stem) for p in d.glob("*.json")) if d.exists() else []

    def lire(self, marche: str, unite: str, fin: int | None = None, n: int = 500) -> list[list[float]]:
        """Les n dernières bougies CLÔTURÉES d'horodatage < fin (fin absente : jusqu'à la plus récente)."""
        out: list[list[float]] = []
        d = self._dir(marche, unite)
        for an in reversed(self.annees(marche, unite)):
            if fin is not None and an > _annee(fin):
                continue
            bs = json.loads((d / f"{an}.json").read_text())
            if fin is not None:
                bs = [b for b in bs if b[0] < fin]
            out = bs + out
            if len(out) >= n:
                break
        return out[-n:]

    def bornes(self, marche: str, unite: str) -> tuple[int | None, int | None]:
        an = self.annees(marche, unite)
        if not an:
            return None, None
        d = self._dir(marche, unite)
        a, b = json.loads((d / f"{an[0]}.json").read_text()), json.loads((d / f"{an[-1]}.json").read_text())
        return (int(a[0][0]) if a else None), (int(b[-1][0]) if b else None)
