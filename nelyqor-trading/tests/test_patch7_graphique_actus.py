"""PATCH 7 — courbe du capital (données réelles seulement) et qualité des actualités traduites."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core.config import Settings
from backend.news import traduction as T
from backend.news.enrichissement import enrichir
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend"
NODE = shutil.which("node")
PW = "un-mot-de-passe-solide-42"
MIN = 60_000


def _client(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    now = int(time.time() * 1000)
    eng = Database(s.db_path)
    eng.kv_set("engine_heartbeat", {"mode": "simulation", "ts": now}, now)
    # 3 jours d'instantanés réels (1/min), un apport fictif de 50 € il y a 1 jour, un achat et une vente
    rows = [(now - k * MIN, "simulation", f"{100 + (k % 7) * 0.01:.2f}", "0", "0") for k in range(3 * 1440)]
    with eng.tx() as cx:
        cx.executemany("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", rows)
    eng.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
             "('a1',?,'simulation','deposit','EUR','50','50','apport_fictif',1)", (now - 1440 * MIN,))
    for i, (side, dt) in enumerate((("buy", 600), ("sell", 60))):
        eng.exec("INSERT INTO fills(id,intent_id,exchange_order_id,ts,market,side,amount,price,fee,fee_currency,"
                 "fee_eur,taker,mode) VALUES(?,?,?,?,'TIA-EUR',?,'16.5','0.31','0.01','EUR','0.01',1,'simulation')",
                 (f"f{i}", f"i{i}", f"o{i}", now - dt * MIN, side))
    DisplayPublisher(eng, s.display_file, lambda: now).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    return c, now


def test_courbe_uniquement_donnees_reelles_periodes_reference_et_reperes(tmp_path):
    c, now = _client(tmp_path)
    assert c.get("/api/portfolio/courbe?periode=7j").status_code == 401
    c.post("/api/login", json={"password": PW})
    assert c.get("/api/portfolio/courbe?periode=1an").status_code == 400
    vus = set()
    for per in ("24h", "7j", "30j", "90j", "tout"):
        d = c.get(f"/api/portfolio/courbe?periode={per}").json()
        pts = d["points"]
        assert 2 <= len(pts) <= 400 and d["mode"] == "simulation"
        assert all(pts[i]["t"] < pts[i + 1]["t"] for i in range(len(pts) - 1))
        vus |= {p["v"] for p in pts}
        # référence : capital initial, puis + 50 € d'apport à partir de son horodatage
        assert {p["ref"] for p in pts} <= {"100", "150"}
        assert [m["cote"] for m in d["marqueurs"]] == ["achat", "vente"]
        assert d["marqueurs"][0]["marche"] == "TIA-EUR" and d["marqueurs"][0]["montant_eur"] == "5.12"
    reelles = {f"{100 + (k % 7) * 0.01:.2f}" for k in range(7)}
    assert vus <= reelles  # aucune valeur inventée, interpolée ni lissée
    d24 = c.get("/api/portfolio/courbe?periode=24h").json()
    assert d24["points"][0]["t"] >= now - 86_400_000 - MIN


def _node(code: str) -> object:
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=FE, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_geometrie_couleur_echelle_proportionnee_et_reperes():
    out = _node("""
import { courbeGeom, PERIODES } from "./ui.js";
const t = (i) => 1e12 + i * 60000;
const petit = Array.from({ length: 60 }, (_, i) => ({ t: t(i), v: 100 - i * 0.002, ref: 100 }));   // -0,12 €
const gros = Array.from({ length: 60 }, (_, i) => ({ t: t(i), v: 100 + i * 0.5, ref: 100 }));
const apport = Array.from({ length: 60 }, (_, i) => ({ t: t(i), v: i < 30 ? 100 : 149, ref: i < 30 ? 100 : 150 }));
const a = courbeGeom(petit, [{ t: t(10), cote: "achat" }, { t: t(999), cote: "vente" }], 300, 120);
const b = courbeGeom(gros, [], 300, 120);
const c = courbeGeom(apport, [], 300, 120);
console.log(JSON.stringify({ aUp: a.up, aDrop: a.pts.at(-1)[1] - a.pts[0][1], aMarks: a.marks.length,
  bUp: b.up, bDrop: b.pts[0][1] - b.pts.at(-1)[1], cUp: c.up, per: PERIODES.map((p) => p[0]),
  vide: courbeGeom([{ t: 1, v: 1 }], [], 300, 120) }));
""")
    assert out["aUp"] is False and out["bUp"] is True
    assert 0 < out["aDrop"] < 10       # perte de 0,12 € sur 100 € : petite à l'écran (pas amplifiée)
    assert out["bDrop"] > 80           # vraie hausse de 30 % : occupe la hauteur
    assert out["aMarks"] == 1          # repère hors période ignoré
    assert out["cUp"] is False         # un apport n'est pas une performance : 100 -> 149 avec +50 € = -1 €
    assert out["per"] == ["24h", "7j", "30j", "90j", "tout"] and out["vide"] is None


def test_frontend_courbe_interaction_tactile_et_actualisation():
    js = (FE / "app.js").read_text()
    assert "/api/portfolio/courbe?periode=" in js and "onpointermove" in js and "data-periode" in js
    assert "setInterval(() => { if (tab === \"accueil\"" in js  # actualisation automatique (30 s)
    css = (FE / "app.css").read_text()
    assert "touch-action: pan-y" in css and ".periodes button" in css


# ------------------------------------------------------------------ actualités
class Faux:
    moteur = "faux"

    def __init__(self, table: dict[str, str]) -> None:
        self.table, self.vus = table, []

    def traduire(self, textes: list[str]) -> list[str]:
        self.vus += textes
        return [self.table.get(x, x) for x in textes]


def test_termes_proteges_et_second_essai_avec_reperes():
    src = "Chainlink and Tether rally as BTC climbs"
    f = Faux({src: "Lien de chaîne et attache grimpent alors que BTC monte",
              "NQZ0 and NQZ1 rally as NQZ2 climbs": "NQZ0 et NQZ1 grimpent alors que NQZ2 monte"})
    r = T.traduire_textes([src], "en", f, None)[0]
    assert r["statut"] == "traduit" and r["fr"] == "Chainlink et Tether grimpent alors que BTC monte"
    # repère perdu : jamais de texte inventé -> traduction écartée, original affiché
    f2 = Faux({src: "Lien de chaîne grimpe", "NQZ0 and NQZ1 rally as NQZ2 climbs": "NQZ0 grimpe"})
    r2 = T.traduire_textes([src], "en", f2, None)[0]
    assert r2["fr"] is None and r2["statut"] == "rejetee" and "terme" in r2["raison"]


def test_melange_francais_anglais_rejete_et_typographie():
    src = "Bitcoin price falls after the Fed decision while traders wait"
    f = Faux({src: "Le prix du Bitcoin falls after the Fed decision while traders wait"})
    r = T.traduire_textes([src], "en", f, None)[0]
    assert r["fr"] is None and "anglais résiduel" in r["raison"]
    assert T.polir("le Bitcoin monte : pourquoi ?") == "Le Bitcoin monte : pourquoi ?"
    assert T.polir("réserves de pièces stables") == "Réserves de stablecoin"
    assert not T.anglais_residuel("Le Bitcoin dépasse 100 000 $ selon les données de la SEC")


def test_carte_titre_francais_extrait_anglais_traduite_separement():
    ext = "The exchange said the outage was resolved and that withdrawals will resume."
    f = Faux({ext: "La plateforme a indiqué que la panne était résolue et que les retraits reprendront."})
    now = int(time.time() * 1000)
    feed = {"actualites": [{"id": "1", "titre": "Bitvavo : les retraits suspendus pendant une heure",
                            "extrait": ext, "source": "x", "url": "https://example.com/a", "date_ms": now,
                            "date_type": "publication", "recu_ms": now, "cryptos": ["BTC"], "importance": "moyenne"}]}
    out = enrichir(feed, f, None, now)["actualites"]
    assert out, "carte attendue"
    c = out[0]
    assert c["titre_fr"] == "Bitvavo : les retraits suspendus pendant une heure"  # français d'origine, non retraduit
    assert c["extrait_fr"].startswith("La plateforme")                               # extrait anglais traduit
    assert c["url"] == "https://example.com/a" and c["date_publication_ms"] == now and c["source"] == "x"
    assert c["impact"] in ("haussier", "baissier", "neutre", "indetermine")


def test_cache_versionne_les_anciennes_traductions_sont_refaites(tmp_path):
    cache = T.Cache(tmp_path / "c.db")
    cache.c.execute("INSERT INTO t VALUES(?,?,?,?)", (__import__("hashlib").sha256(b"en\x00Hello world now").hexdigest(),
                                                       "Bonjour world now", "ancien", 0))
    assert cache.get("Hello world now") is None  # ancienne entrée (clé sans version) ignorée
