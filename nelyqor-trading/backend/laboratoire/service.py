"""Service « laboratoire » (conteneur `laboratoire`) : laboratoire continu et ISOLÉ.

Une fois par jour (NELYQOR_LABO_INTERVAL_S, défaut 86 400 s, minimum 3 600 s) :
1. télécharge de façon incrémentale les bougies 1 h PUBLIQUES de Bitvavo (aucune clé) des marchés EUR les plus
   liquides, dans son propre magasin (`/laboratoire/marche`) ;
2. évalue les stratégies d'origine et leurs variantes filtrées sur la période inédite (backend/laboratoire/evaluation.py) ;
3. évalue le filtre « actualités » à partir du journal du service `news` (volume monté en LECTURE SEULE) ;
4. écrit atomiquement `/laboratoire/laboratoire.json`, lu en lecture seule par l'API.

Aucun secret, aucun accès à la base du moteur, au canal de commandes ni à l'affichage : ce service ne peut ni passer
d'ordre, ni activer quoi que ce soit. Une panne n'a aucun effet sur le trading.

  python -m backend.laboratoire.service [--une-fois]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from ..core.config import load_strategy_params
from ..core.logging import get_logger
from ..strategies.base import build_strategies

log = get_logger("laboratoire")
NEGATIVE = ("piratage", "faillite", "radiation")
VERSION = "laboratoire-1"


def write_atomic(obj: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, default=str)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


async def select_markets(rest: Any, n: int) -> list[str]:
    """Marchés EUR les plus liquides (volume 24 h en EUR), en service."""
    t = await rest.ticker_24h()
    rows = []
    for r in t:
        m = str(r.get("market", ""))
        if not m.endswith("-EUR"):
            continue
        try:
            rows.append((float(r.get("volumeQuote") or 0), m))
        except (TypeError, ValueError):
            continue
    return [m for _, m in sorted(rows, reverse=True)[:n]]


async def refresh_data(root: Path, n_markets: int, days: int) -> list[str]:
    from ..data.downloader import download_market
    from ..data.store import CandleStore
    from ..market_data.bitvavo_rest import BitvavoREST

    store = CandleStore(root / "marche")
    rest = BitvavoREST()  # PUBLIC : aucune clé
    rest.budget.reserve = 400  # PATCH 17 (P0) : quota IP de Bitvavo partagé ; priorité au moteur principal
    try:
        markets = await select_markets(rest, n_markets)
        for m in markets:
            try:
                await download_market(rest, store, m, "1h", days, pause_s=0.2)
            except Exception as e:  # noqa: BLE001 — un marché en échec n'arrête pas le laboratoire
                log.warning("téléchargement en échec", extra={"data": {"market": m, "err": type(e).__name__}})
    finally:
        await rest.client.aclose()
    return markets


def load_data(root: Path, markets: list[str]) -> dict[str, Any]:
    from ..data.store import CandleStore

    store = CandleStore(root / "marche")
    out = {}
    for m in markets:
        try:
            df = store.load_real(m, "1h")
        except Exception as e:  # noqa: BLE001
            log.warning("données illisibles", extra={"data": {"market": m, "err": type(e).__name__}})
            continue
        if len(df):
            out[m] = df
    return out


def news_negatives(news_dir: Path) -> list[tuple[int, str]]:
    """Actualités négatives point-in-time (heure de RÉCEPTION par le robot) depuis le journal du service news."""
    from ..events import journal

    ev_dir = news_dir / "evenements"
    if not ev_dir.exists():
        return []
    out = []
    try:
        for e in journal.load_observations(ev_dir):
            if set(e.categories) & set(NEGATIVE):
                for a in e.assets:
                    out.append((int(e.received_ms), str(a).upper()))
    except Exception as e:  # noqa: BLE001 — journal illisible : filtre non évaluable
        log.warning("journal des actualités illisible", extra={"data": {"err": type(e).__name__}})
    return sorted(set(out))


def run_once(root: Path, news_dir: Path, n_markets: int = 20, days: int = 540, download: bool = True,
             now_ms: int | None = None) -> dict[str, Any]:
    from .evaluation import evaluate, evaluate_news

    t0 = time.monotonic()
    now = now_ms or int(time.time() * 1000)
    params = load_strategy_params()
    strategies = build_strategies(params)
    fee = float(params["simulation"]["fee_taker"])
    rt = 2 * fee + float(params["simulation"]["slippage_bps"]) * 2 / 1e4
    markets: list[str] = []
    if download:
        try:
            markets = asyncio.run(refresh_data(root, n_markets, days))
        except Exception as e:  # noqa: BLE001 — réseau coupé : on évalue ce qui est déjà téléchargé
            log.warning("mise à jour des données impossible", extra={"data": {"err": type(e).__name__}})
    if not markets:
        from ..data.store import CandleStore

        markets = CandleStore(root / "marche").markets()[:n_markets]
    data = load_data(root, markets)
    proto = None
    try:
        import datetime as _dt

        v = str(params.get("version", "")).split(".")[0]
        proto = int(_dt.datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=_dt.UTC).timestamp() * 1000)
    except ValueError:
        proto = None
    report: dict[str, Any] = {
        "version": VERSION, "genere_ms": now, "parametres_strategies": params.get("version"),
        "source": "bougies 1 h réelles, API publique Bitvavo", "marches_demandes": len(markets),
        "isolement": "service sans secret ni accès au moteur ; rapport en lecture seule pour l'API ; aucune activation "
                     "automatique",
    }
    ev = evaluate(data, strategies, rt_cost=rt, prospectif_depuis_ms=proto)
    report.update({k: v for k, v in ev.items()})
    report["prospectif_depuis_ms"] = proto
    report["actualites"] = evaluate_news(data, news_negatives(news_dir), strategies, rt_cost=rt)
    report["duree_s"] = round(time.monotonic() - t0, 1)
    write_atomic(report, root / "laboratoire.json")
    log.info("laboratoire : évaluation terminée", extra={"data": {"marches": len(data), "duree_s": report["duree_s"]}})
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--une-fois", action="store_true")
    ap.add_argument("--sans-telechargement", action="store_true", help="évaluer les données déjà présentes (tests)")
    a = ap.parse_args()
    root = Path(os.environ.get("NELYQOR_LABO_DIR", "/laboratoire"))
    news = Path(os.environ.get("NELYQOR_NEWS_DIR", "/news"))
    interval = max(3600, int(os.environ.get("NELYQOR_LABO_INTERVAL_S", "86400")))
    n = max(1, min(40, int(os.environ.get("NELYQOR_LABO_MARCHES", "20"))))
    days = max(120, min(1100, int(os.environ.get("NELYQOR_LABO_JOURS", "540"))))
    while True:
        t0 = time.monotonic()
        try:
            run_once(root, news, n, days, download=not a.sans_telechargement)
        except Exception:  # noqa: BLE001
            log.exception("laboratoire")
        if a.une_fois:
            return 0
        time.sleep(max(600.0, interval - (time.monotonic() - t0)))


if __name__ == "__main__":
    raise SystemExit(main())
