"""PATCH 10 — synchronisation des graphiques : bougies lues chez Bitvavo pour TOUTES les unités (bougie en formation
comprise), cours en direct sans requête supplémentaire, axes lisibles (faibles valeurs, heure locale), mise à jour sans
réinitialisation. Affichage seulement : aucune stratégie ni décision touchée."""
from __future__ import annotations

import json
import shutil
import subprocess
from decimal import Decimal as D
from pathlib import Path

import pytest

from backend.core.clock import FakeClock
from backend.execution.engine import OrderRequest
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


async def test_toutes_les_unites_lues_chez_bitvavo_triees_et_horodatees(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")), D(100))
    assert r.accepted
    orig, appels = eng.rest.candles, []

    async def bitvavo(m, iv, **k):  # Bitvavo renvoie la PLUS RÉCENTE d'abord ; doublon ajouté pour le test
        appels.append(iv)
        rows = list(reversed(await orig(m, iv, **k)))
        return [rows[0], *rows]
    eng.rest.candles = bitvavo
    await eng.publish_graphs()
    g = db.kv_get("graphique_BTC-EUR")
    assert sorted(appels) == sorted(["1m", "5m", "15m", "1h", "4h", "1d"])  # 1 h / 4 h / 1 j : plus l'historique clôturé
    for iv, b in g["bougies"].items():                                        # les SIX unités
        ts = [x[0] for x in b]
        assert ts == sorted(set(ts)), iv                                      # croissant, sans doublon
        assert ts[-1] == max(ts), iv                                          # la plus récente à droite
    assert set(g["lu_ms"]) == set(g["bougies"]) and g["prix_ms"] == clock.now_ms()
    clock.advance(61_000)
    appels.clear()
    await eng.publish_graphs()
    assert appels == ["1m"]                                                   # ressources bornées
    clock.advance(300_000)
    appels.clear()
    await eng.publish_graphs()
    assert sorted(appels) == ["15m", "1h", "1m", "5m"]
    eng.publish_live_prices()                                                 # cours en direct : aucune requête
    d = db.kv_get("prix_direct")["BTC-EUR"]
    assert d["prix"] == float(eng.states["BTC-EUR"].last_price) and d["ms"] > 0


def node(code: str) -> object:
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=ROOT / "frontend", capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_axes_bougie_en_formation_et_aucune_donnee_inventee():
    out = node("""
import { graduationsPrix, graduationsTemps, libelleTemps, fusionDirect } from "./position.js";
const gp = graduationsPrix(0.0022435, 0.0025083, 6);
const H = 36e5, t0 = Date.UTC(2026, 10, 29, 6, 0), bg = [[t0, 1, 1.2, 0.9, 1.1, 5], [t0 + H, 1.1, 1.3, 1.0, 1.2, 5]];
const dans = fusionDirect(bg, "1h", { prix: 1.5, ms: t0 + H + 60e3 });
const apres = fusionDirect(bg, "1h", { prix: 1.5, ms: t0 + 2 * H + 1 });
const gt = graduationsTemps(t0, t0 + 60 * H, 6);
console.log(JSON.stringify({ gp, dans: dans.at(-1), apres: apres.length, avant: apres.at(-1), gt: gt.pas,
  minuit: libelleTemps(new Date(2026, 10, 30, 0, 0).getTime(), 36e5), h: libelleTemps(new Date(2026, 10, 30, 14, 0).getTime(), 36e5) }));
""")
    gp = out["gp"]
    assert 4 <= len(gp["ticks"]) <= 8 and gp["dec"] >= 4                    # 0,0023 / 0,0024… distincts
    assert len({f"{t:.{gp['dec']}f}" for t in gp["ticks"]}) == len(gp["ticks"])
    assert out["dans"] == [out["dans"][0], 1.1, 1.5, 1.0, 1.5, 5]             # bougie en formation : cours réel
    assert out["apres"] == 2 and out["avant"][4] == 1.2                       # hors période : aucune bougie créée
    assert out["gt"] >= 432e5 and out["minuit"] == "30/11" and out["h"] == "14:00"


def test_rafraichissement_sans_reinitialisation_et_heure_affichee():
    js = (ROOT / "frontend" / "app.js").read_text()
    assert "rafraichirPosition(false), 10000" in js and "ui.posChart.maj(" in js and "Dernière actualisation" in js
    assert "/prix`" in js and "data-periode-g" in js and "PERIODE_DEFAUT" in js
    pos = (ROOT / "frontend" / "position.js").read_text()
    assert "measureText" in pos and "setLineDash([2, 2]); ctx.strokeRect" in pos  # axe mesuré ; bougie en formation


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_six_unites_minuit_ordre_et_coherence_avec_le_cours():
    out = node("""
import { preparerBougies, fusionDirect, graduationsTemps, libelleTemps, DUREES, PERIODE_DEFAUT, periodePossible, nbBougies } from "./position.js";
const res = {};
const minuit = new Date(2026, 10, 30, 0, 0).getTime();
for (const [u, d] of Object.entries(DUREES)) {
  // 40 bougies autour de minuit, livrées à l'envers (comme Bitvavo) avec un doublon
  const bg = Array.from({ length: 40 }, (_, i) => [minuit - 20 * d + i * d, 1, 1.1, 0.9, 1 + i / 1000, 1]);
  const recu = [bg[39], ...bg.slice().reverse()];
  const p = preparerBougies(recu);
  const direct = { prix: 1.2345, ms: p.at(-1)[0] + d / 2 };
  const f = fusionDirect(recu, u, direct);
  const gt = graduationsTemps(p[0][0], p.at(-1)[0] + d, 6);
  const labs = gt.ticks.map((t) => libelleTemps(t, gt.pas));
  res[u] = { croissant: p.every((b, i) => !i || b[0] > p[i - 1][0]), n: p.length, dernier: f.at(-1)[4],
    ticksCroissants: gt.ticks.every((t, i) => !i || t > gt.ticks[i - 1]),
    minuit: gt.pas < 864e5 && gt.ticks.includes(minuit) ? labs[gt.ticks.indexOf(minuit)] : null,
    defaut: periodePossible(PERIODE_DEFAUT[u], u), nDefaut: nbBougies(PERIODE_DEFAUT[u], u) };
}
console.log(JSON.stringify(res));
""")
    assert set(out) == {"1m", "5m", "15m", "1h", "4h", "1d"}
    for u, r in out.items():
        assert r["croissant"] and r["n"] == 40 and r["ticksCroissants"], u     # plus récente à droite, sans doublon
        assert r["dernier"] == 1.2345, u                                      # dernier chandelier = cours actuel
        assert r["defaut"] and 6 <= r["nDefaut"] <= 300, u                    # période par défaut cohérente
        if r["minuit"] is not None:
            assert r["minuit"] == "30/11", u                                  # passage à minuit : la date
    assert out["15m"]["minuit"] == "30/11"
