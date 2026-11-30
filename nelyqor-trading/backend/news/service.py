"""Service « actualités » (conteneur `news`) : collecte périodique des flux publics puis flux d'affichage.

Aucun secret, aucune clé, aucun accès à la base du moteur ni au canal de commandes. Il écrit seulement dans son
propre volume (`/news`), que l'API lit en LECTURE SEULE. Une panne de ce service n'a aucun effet sur le trading.

  python -m backend.news.service [--une-fois]
Variables : NELYQOR_NEWS_DIR (/news), NELYQOR_NEWS_INTERVAL_S (900, minimum 300), NELYQOR_EVENTS_UA (facultatif).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from ..core.logging import get_logger
from ..events.collector import collect, http_fetcher, now_ms
from ..events.sources import select
from .enrichissement import enrichir
from .feed import build_feed, write_feed
from .traduction import Cache, Traducteur, charger

log = get_logger("news")
_TRADUCTEUR: Traducteur | None = None


def traducteur(root: Path) -> Traducteur | None:
    """Moteur local chargé une seule fois par processus ; None tant que le modèle n'est pas installé (réessai)."""
    global _TRADUCTEUR
    if _TRADUCTEUR is None:
        _TRADUCTEUR = charger(root)
    return _TRADUCTEUR


def run_once(root: Path) -> dict[str, int]:
    events_dir = root / "evenements"
    try:
        res = collect(select(None), events_dir, http_fetcher(), time_budget_s=240.0, pause_s=0.5)
        log.info("collecte des actualités", extra={"data": {"ok": res["ok"], "sources": res["sources"],
                                                           "nouvelles": res["new"]}})
    except Exception as e:  # noqa: BLE001 — réseau, source : le flux existant reste servi
        log.warning("collecte des actualités en échec", extra={"data": {"err": type(e).__name__}})
    now = now_ms()
    feed = build_feed(events_dir, now)
    try:
        cache = Cache(root / "traductions.db")
        try:
            feed = enrichir(feed, traducteur(root), cache, now)
        finally:
            cache.close()
    except Exception as e:  # noqa: BLE001 — enrichissement impossible : flux brut (langue originale) servi
        log.warning("enrichissement des actualités en échec", extra={"data": {"err": type(e).__name__}})
    write_feed(feed, root / "actualites.json")
    radar_cycle(root, feed)
    log.info("actualités publiées", extra={"data": {"n": feed.get("n"), "traduction": feed.get("traduction")}})
    return {"n": int(feed["n"])}


def radar_cycle(root: Path, feed: dict[str, Any] | None = None) -> None:
    """PATCH 14 : Opportunity Radar (service isolé) ; une erreur n'affecte jamais les actualités."""
    if os.environ.get("NELYQOR_RADAR", "1") == "0":
        return
    try:
        from ..radar.radar import cycle, http_fetch
        if feed is None:
            p = root / "actualites.json"
            feed = json.loads(p.read_text()) if p.exists() else {}
        r = cycle(root / "radar_etat.json", root / "radar.json", http_fetch, list((feed or {}).get("actualites") or []))
        log.info("radar", extra={"data": {"cotations": len(r["cotations"]),
                                          "sources_ok": sum(1 for v in r["sources"].values() if v.get("ok"))}})
    except Exception as e:  # noqa: BLE001
        log.warning("radar en échec", extra={"data": {"err": type(e).__name__}})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--une-fois", action="store_true")
    a = ap.parse_args()
    root = Path(os.environ.get("NELYQOR_NEWS_DIR", "/news"))
    interval = max(300, int(os.environ.get("NELYQOR_NEWS_INTERVAL_S", "900")))
    prochaine = 0.0
    while True:
        t0 = time.monotonic()
        try:
            if t0 >= prochaine:   # actualités (et radar) toutes les `interval` s
                prochaine = t0 + interval
                run_once(root)
            else:                 # PATCH 14 : radar seul toutes les 5 min entre deux collectes d'actualités
                radar_cycle(root)
        except Exception:  # noqa: BLE001
            log.exception("service des actualités")
        if a.une_fois:
            return 0
        time.sleep(max(30.0, 300 - (time.monotonic() - t0)))


if __name__ == "__main__":
    raise SystemExit(main())
