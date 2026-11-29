"""Refonte graphique : présentation seulement. Vérifie la logique d'affichage pure (ui.js, avec node), les champs
d'affichage des marchés (aucune influence sur les décisions), la sécurité du frontend (aucune ressource externe,
aucun gestionnaire inline, CSP inchangée, logos locaux CC0 sans script) et la conservation de toutes les fonctions
(commandes, signatures, double authentification, arrêt d'urgence, page Capital complète)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from decimal import Decimal as D
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend"
NODE = shutil.which("node")


def node(code: str) -> object:
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=FE, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_ui_market_filters_search_and_favorites():
    out = node("""
import { filterMarkets, toggleFavori, MAJORS_N } from "./ui.js";
const rows = Array.from({ length: 14 }, (_, i) => ({ market: `C${i}-EUR`, volume_24h_eur: 1000 - i, eligible: i % 3 !== 0 }));
rows.push({ market: "BTC-EUR", volume_24h_eur: 5000, eligible: true });
const ids = (r) => r.map((x) => x.market);
console.log(JSON.stringify({
  majors: ids(filterMarkets(rows, { filtre: "majors" })).length, n: MAJORS_N,
  alt: filterMarkets(rows, { filtre: "altcoins" }).length,
  elig: filterMarkets(rows, { filtre: "eligibles" }).every((r) => r.eligible),
  search: ids(filterMarkets(rows, { q: "bitc", noms: { BTC: "Bitcoin" } })),
  fav: ids(filterMarkets(rows, { filtre: "favoris", favoris: toggleFavori([], "C3-EUR") })),
  unfav: toggleFavori(["C3-EUR"], "C3-EUR"),
  first: ids(filterMarkets(rows))[0],
}));""")
    assert out["majors"] == out["n"] == 10 and out["alt"] == 5 and out["elig"]
    assert out["search"] == ["BTC-EUR"] and out["fav"] == ["C3-EUR"] and out["unfav"] == [] and out["first"] == "BTC-EUR"


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_ui_news_filters_links_and_labels():
    out = node("""
import { filterNews, safeHttps, IMPACT, relTime, linePoints, badgeColor } from "./ui.js";
const items = [{ impact: "negatif", importance: "elevee", cryptos: ["ETH"] }, { impact: "indetermine", importance: "faible", cryptos: ["BTC"] }];
console.log(JSON.stringify({
  imp: filterNews(items, "importantes").length, risk: filterNews(items, "risques").length,
  mine: filterNews(items, "mescryptos", ["BTC-EUR"]).length, all: filterNews(items).length,
  https: safeHttps("https://ex.com/a"), js: safeHttps("javascript:alert(1)"), http: safeHttps("http://ex.com"),
  labels: Object.keys(IMPACT), rel: relTime(Date.now() - 3 * 3600e3), lp: linePoints([1], 10, 10), lp2: linePoints([1, 2, 3], 10, 10).up,
  badge: badgeColor("XYZ") === badgeColor("XYZ"),
}));""")
    assert (out["imp"], out["risk"], out["mine"], out["all"]) == (1, 1, 1, 2)
    assert out["https"] == "https://ex.com/a" and out["js"] is None and out["http"] is None
    # mise à jour « Actualités en français » : 4 classes d'impact ; anciens libellés relus pour compatibilité
    assert out["labels"] == ["haussier", "baissier", "neutre", "indetermine", "positif", "negatif"]
    assert out["rel"] == "il y a 3 h"
    assert out["lp"] is None and out["lp2"] is True and out["badge"]


def test_display_fields_are_display_only():
    from backend.market_data.models import MarketInfo
    from backend.market_data.universe import MarketState
    from backend.runner import display_fields
    st = MarketState(MarketInfo.from_bitvavo({"market": "BTC-EUR", "base": "BTC", "quote": "EUR", "status": "trading",
                                              "pricePrecision": 5, "minOrderInQuoteAsset": "5", "minOrderInBaseAsset": "0.0001",
                                              "orderTypes": ["market", "limit"]}))
    assert display_fields(st, None) == {"base": "BTC", "price": None, "variation_24h": None, "sparkline": None}
    st.last_price, st.open_24h = D("110"), D("100")
    df = pd.DataFrame({"close": [float(x) for x in range(60)]})
    f = display_fields(st, df)
    assert f["price"] == 110.0 and f["variation_24h"] == 0.1 and len(f["sparkline"]) == 48
    # la décision ne lit jamais ces champs : ils ne sont utilisés que dans la ligne d'affichage du scanner
    src = (ROOT / "backend/runner.py").read_text()
    assert src.count("display_fields(") == 2 and "open_24h" not in (ROOT / "backend/portfolio/decision.py").read_text()


def test_frontend_security_no_external_resources_no_inline_handlers():
    texts = {p.name: p.read_text() for p in FE.glob("*.*") if p.suffix in (".js", ".html", ".css")}
    for name, t in texts.items():
        assert not re.search(r"""(src|href)=["']https?://""", t), name          # aucune ressource externe chargée
        assert not re.search(r"""\son(error|load|click|mouseover)\s*=""", t), name  # CSP script-src 'self' : rien d'inline
        assert "fonts.googleapis" not in t and "cdn." not in t, name
    app = texts["app.js"]
    assert 'rel="noopener noreferrer nofollow"' in app and "safeHttps(" in app
    csp = (ROOT / "backend/api/app.py").read_text()
    assert "img-src 'self' data:" in csp and "script-src 'self'" in csp  # CSP inchangée
    for svg in (FE / "crypto").glob("*.svg"):
        t = svg.read_text(errors="replace").lower()
        assert "<script" not in t and "href=\"http" not in t and "onload" not in t, svg.name
    assert (FE / "crypto" / "LICENCE-CC0.md").read_text().startswith("Creative Commons")
    noms = json.loads((FE / "crypto" / "noms.json").read_text())
    assert all((FE / "crypto" / f"{k.lower()}.svg").exists() for k in noms)


def test_all_functions_kept():
    app = (FE / "app.js").read_text()
    for k in ("/api/control/emergency_stop", "/api/control/pause", "/api/control/resume", "/api/control/activate_real",
              "/api/control/deactivate_real", "/api/control/liquidation_estimate", "/api/control/liquidation_confirm",
              "/api/control/ack_flow", "/api/export/operations.csv", "/api/export/fiscal", "/api/compte/2fa/debut",
              "/api/compte/2fa/confirmer", "/api/compte/2fa/codes", "/api/compte/2fa/desactiver",
              "/api/compte/appareils/revoquer", "/api/compte/appareils/revoquer_autres", "/api/logout", "/meta/command_salt",
              "signCommand", "phrase de signature", "id=\"fab-stop\"" if False else "#fab-stop", "stop-confirm",
              "cout_hebergement_estime_eur", "resultat_economique_eur", "historique", "protections_reelles", "/api/actualites"):
        assert k in app, k
    html = (FE / "index.html").read_text()
    assert all(f'data-tab="{t}"' in html for t in ("accueil", "marches", "actus", "strategies", "ia", "reglages")) \
        and 'id="fab-stop"' in html
    sw = (FE / "sw.js").read_text()
    assert '"ui.js"' in sw and '"icons.js"' in sw and 'NEVER = ["/api/", "/meta/"]' in sw
