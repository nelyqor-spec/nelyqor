"""PATCH 15b — plateforme graphique : magasin, service isolé, lecture par l'API, supports/résistances."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from backend.graphiques.lecture import servir
from backend.graphiques.magasin import UNITES_MS, Magasin
from backend.graphiques.niveaux import supports_resistances
from backend.graphiques.service import remplir

ROOT = Path(__file__).resolve().parents[1]
J = 86_400_000
T0 = 1_600_000_000_000 // J * J          # première cotation fictive


class FauxBitvavo:
    """Bougies publiques fictives à partir de T0 (aucune avant) ; renvoie la plus RÉCENTE d'abord, comme Bitvavo."""

    def __init__(self, now: int) -> None:
        self.now, self.appels = now, 0

    async def candles(self, market, interval, limit=1440, start=None, end=None):
        self.appels += 1
        pas = UNITES_MS[interval]
        t = max(T0, start or T0)
        t = (t + pas - 1) // pas * pas
        out = []
        while t + pas <= (end or self.now) and t < self.now and len(out) < limit:
            p = 100 + (t - T0) / J
            out.append([t, str(p), str(p * 1.01), str(p * 0.99), str(p * 1.005), "12.5"])
            t += pas
        return list(reversed(out))


def test_historique_complet_depuis_la_premiere_cotation_et_bougie_en_cours_exclue(tmp_path):
    now = T0 + 4000 * J + 5 * 3_600_000
    mag, rest = Magasin(tmp_path), FauxBitvavo(now)
    for u in ("1d", "4h"):
        for _ in range(40):
            m = asyncio.run(remplir(rest, mag, "BTC-EUR", u, now, pause_s=0))
            if m.get("historique_complet"):
                break
        assert m["historique_complet"], u
    meta = mag.meta("BTC-EUR")
    assert meta["unites"]["1d"]["premiere_cotation_ms"] == T0
    assert mag.bornes("BTC-EUR", "1d")[0] == T0                     # rien d'inventé avant la cotation
    assert mag.bornes("BTC-EUR", "4h")[0] == T0
    d = mag.lire("BTC-EUR", "1d", n=10_000)
    assert len(d) == 4000 and all(b[0] + J <= now for b in d)       # bougie du jour (en formation) absente
    ts = [b[0] for b in d]
    assert ts == sorted(set(ts))
    # reprise : une nouvelle passe ne recrée rien
    n = rest.appels
    asyncio.run(remplir(rest, mag, "BTC-EUR", "1d", now, pause_s=0))
    assert len(mag.lire("BTC-EUR", "1d", n=10_000)) == 4000 and rest.appels - n <= 1


def test_15_minutes_limite_explicite(tmp_path):
    now = T0 + 400 * J
    mag, rest = Magasin(tmp_path), FauxBitvavo(now)
    for _ in range(40):
        m = asyncio.run(remplir(rest, mag, "ETH-EUR", "15m", now, budget_req=200, pause_s=0))
        if m.get("historique_complet"):
            break
    assert m["historique_complet"] and "180 jours" in m["limite"]


def test_bougies_incoherentes_rejetees_jamais_corrigees(tmp_path):
    mag = Magasin(tmp_path)
    r = mag.ajouter("SOL-EUR", "1d", [[T0, "10", "9", "8", "9.5", "1"],          # plus haut < ouverture
                                      [T0 + J, "10", "11", "9", "10.5", "-1"],     # volume négatif
                                      [T0 + 2 * J, "10", "11", "9", "10.5", "1"],
                                      [T0 + 2 * J + 5, "10", "11", "9", "10.5", "1"]],  # non aligné : ignoré
                    now_ms=T0 + 10 * J)
    assert r == {"nouvelles": 1, "rejetees": 2}
    assert mag.lire("SOL-EUR", "1d") == [[T0 + 2 * J, 10.0, 11.0, 9.0, 10.5, 1.0]]
    with pytest.raises(ValueError):
        mag.lire("SOL-USDT", "1d")                                     # aucune autre devise que l'euro


def test_lecture_api_pagination_retard_et_demande(tmp_path):
    mag, dem = Magasin(tmp_path / "g"), tmp_path / "demandes"
    r = servir(mag, dem, "ADA-EUR", "1d", now_ms=T0)
    assert r["disponible"] is False and r["bougies"] == [] and (dem / "ADA-EUR").exists()
    now = T0 + 600 * J
    rest = FauxBitvavo(now)
    for _ in range(10):
        if asyncio.run(remplir(rest, mag, "ADA-EUR", "1d", now, pause_s=0)).get("historique_complet"):
            break
    r = servir(mag, dem, "ADA-EUR", "1d", n=100, now_ms=now)
    assert len(r["bougies"]) == 100 and r["plus_ancien_disponible"] and r["devise"] == "EUR"
    assert r["en_retard"] is False and "Bitvavo" in r["source"]
    plus_ancien = servir(mag, dem, "ADA-EUR", "1d", fin=r["bougies"][0][0], n=100, now_ms=now)
    assert plus_ancien["bougies"][-1][0] + J == r["bougies"][0][0]
    # données anciennes jamais présentées comme actuelles
    tard = servir(mag, dem, "ADA-EUR", "1d", now_ms=now + 10 * J)
    assert tard["en_retard"] is True and tard["retard_ms"] >= 9 * J
    with pytest.raises(ValueError):
        servir(mag, dem, "../etc", "1d")


def test_supports_resistances():
    import math
    bs = []
    for i in range(200):
        p = 100 + 10 * math.sin(i / 8)
        bs.append([i * J, p, p + 1, p - 1, p, 1])
    n = supports_resistances(bs)
    assert n["supports"] and n["resistances"]
    assert all(x["prix"] < bs[-1][4] for x in n["supports"]) and all(x["prix"] > bs[-1][4] for x in n["resistances"])
    assert all(x["touches"] >= 2 for x in n["supports"] + n["resistances"])
    assert supports_resistances(bs[:5])["supports"] == []


def test_service_isole_du_moteur_dans_compose():
    c = yaml.safe_load((ROOT / "compose.yaml").read_text())
    g = c["services"]["graphiques"]
    assert g["networks"] == ["graphiques"] and "secrets" not in g
    vols = " ".join(g["volumes"])
    for interdit in ("engine", "commands", "display", "state"):
        assert interdit not in vols
    assert "graphiques_demandes:/demandes:ro" in vols
    api = " ".join(c["services"]["api"]["volumes"])
    assert "graphiques_data:/graphiques:ro" in api
    eng = " ".join(c["services"]["engine"].get("volumes", []))
    assert "graphiques" not in eng                                  # le moteur ne lit jamais ces données


NODE = __import__("shutil").which("node")


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_indicateurs_frontend_sans_valeur_inventee():
    import json
    import subprocess
    code = """import { mme, rsiDernier } from "./position.js";
const c = Array.from({ length: 60 }, (_, i) => 100 + i);
const m = mme(c, 20), trou = mme([1, 2, NaN, 4, 5], 2);
console.log(JSON.stringify({ avant: m.slice(0, 19).every(Number.isNaN), premier: m[19], dernier: m[59],
  trou: trou.map(x => Number.isNaN(x) ? null : x), rsi: rsiDernier(c), court: rsiDernier([1, 2, 3]) }));"""
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=ROOT / "frontend", capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert o["avant"] and o["premier"] == pytest.approx(109.5) and 140 < o["dernier"] < 159
    assert o["trou"] == [None, 1.5, None, None, 4.5]       # un trou interrompt la moyenne (rien de reconstitué)
    assert o["rsi"] == 100 and o["court"] is None


def test_frontend_tous_les_marches_ouvrent_un_graphique():
    js = (ROOT / "frontend" / "app.js").read_text()
    assert 'data-graph="${esc(r.market)}"' in js and "async graphique()" in js
    assert "/api/graphique/${encodeURIComponent(m)}" in js
    # PATCH 18 : page en courbes ; l'avertissement de retard est conservé (« dernière donnée » au lieu de « bougie »)
    assert "la dernière donnée n'est PAS le cours actuel" in js
