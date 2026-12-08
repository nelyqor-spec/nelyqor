"""PATCH 23 (détection active des opportunités) : stratégies de laboratoire, sorties de recherche, Monte-Carlo
informatif, activité par stratégie et marqueurs. Aucun appel réseau, aucune donnée réelle inventée."""
from __future__ import annotations

import json
import math
import time
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.analyse import montecarlo as MC
from backend.strategies.cycle import Regles, simuler
from backend.strategies.opportunites import (
    ACTIVES_PAR_DEFAUT,
    STRATEGIES_OPPORTUNITES,
    CreuxReprise,
    Retournement,
)
from tests.test_v2026_12_graphiques_direct import api  # noqa: F401  (fixture)

H = 3_600_000


def _df(c: np.ndarray, vol: np.ndarray | None = None, bruit: float = 0.002) -> pd.DataFrame:
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) * (1 + bruit)
    lo = np.minimum(o, c) * (1 - bruit)
    v = np.ones(len(c)) * 10 if vol is None else vol
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v},
                        index=pd.Index(1_700_000_000_000 + np.arange(len(c), dtype="int64") * H, dtype="int64"))


def _baisse_puis_retournement() -> pd.DataFrame:
    c = np.concatenate([np.linspace(100, 70, 200), np.linspace(70, 74, 15), np.linspace(74, 72, 6),
                        np.linspace(72, 82, 25), np.full(30, 82.0)])
    v = np.ones(len(c)) * 10
    v[221:246] = 30                                    # reprise sur volume élevé
    return _df(c, v)


# ------------------------------------------------------------------------------------------------- stratégies
def test_strategies_de_laboratoire_desactivees_et_hors_moteur():
    from backend.core.config import load_strategy_params
    from backend.strategies.base import build_strategies
    assert ACTIVES_PAR_DEFAUT is False
    actives = {s.name for s in build_strategies(load_strategy_params())}
    assert not actives & set(STRATEGIES_OPPORTUNITES)      # jamais ajoutées au moteur


def test_retournement_detecte_apres_baisse_etablie_et_jamais_pendant_la_chute():
    df = _baisse_puis_retournement()
    s = Retournement().signals(df)
    idx = np.flatnonzero(s.entry)
    assert len(idx) >= 1 and idx.min() > 215              # pas d'achat pendant la baisse (bougies 0–214)
    i = int(idx[0])
    assert s.stop is not None and s.stop[i] < df["close"].iloc[i]     # stop structurel sous le prix


def test_creux_reprise_rejette_le_rebond_sans_suite():
    """Chute, rebond faible (< 38,2 % de la chute) puis nouvelle chute : aucun achat (dead-cat bounce)."""
    c = np.concatenate([np.full(80, 100.0), np.linspace(100, 60, 30), np.linspace(60, 66, 8), np.linspace(66, 50, 20),
                        np.full(20, 50.0)])
    s = CreuxReprise().signals(_df(c))
    assert not s.entry[110:].any()


def test_creux_reprise_achete_apres_reprise_confirmee():
    c = np.concatenate([np.full(80, 100.0), np.linspace(100, 60, 30), np.full(6, 60.5), np.linspace(60.5, 80, 20),
                        np.full(10, 80.0)])
    o = np.concatenate([[c[0]], c[:-1]])
    v = np.where(c > o, 30.0, 5.0)                          # volume acheteur dominant pendant la reprise
    s = CreuxReprise().signals(_df(c, v))
    idx = np.flatnonzero(s.entry)
    assert len(idx) and idx.min() > 116                     # après le creux et la stabilisation, jamais pendant la chute


@pytest.mark.parametrize("cls", [Retournement, CreuxReprise])
def test_aucune_donnee_future(cls):
    """Le signal à l'indice t est identique avec ou sans les bougies postérieures à t."""
    df = _baisse_puis_retournement()
    complet = cls().signals(df)
    for t in (150, 220, 240, 260):
        tronque = cls().signals(df.iloc[:t + 1])
        assert bool(tronque.entry[t]) == bool(complet.entry[t])
        assert bool(tronque.exit[t]) == bool(complet.exit[t])


# ------------------------------------------------------------------------------------------------- sorties
def _hausse_puis_essoufflement() -> pd.DataFrame:
    c = np.concatenate([np.full(60, 100.0), np.linspace(100, 130, 30), np.linspace(130, 120, 20), np.full(30, 120.0)])
    return _df(c)


def _signal_unique(df: pd.DataFrame, i: int):
    from backend.strategies.base import Signals
    e = np.zeros(len(df), dtype=bool)
    e[i] = True
    return Signals(e, np.zeros(len(df), dtype=bool), np.ones(len(df)), 200)


def test_sortie_essoufflement_vend_apres_gain_quand_l_elan_se_perd():
    df = _hausse_puis_essoufflement()
    sig = _signal_unique(df, 61)
    std = simuler(df, sig, Regles())
    ess = simuler(df, sig, replace(Regles(), sortie="essoufflement"))
    assert ess and ess[0]["raison"] == "essoufflement"
    assert not std or ess[0]["sortie"] < std[0]["sortie"]  # standard : encore détenue (ou vendue plus tard)
    assert ess[0]["net"] > 0                                # gain sécurisé après frais


def test_sortie_suiveur_volatilite_ne_baisse_jamais_le_stop():
    df = _hausse_puis_essoufflement()
    sig = _signal_unique(df, 61)
    r = simuler(df, sig, replace(Regles(), sortie="suiveur_volatilite"))
    assert r and r[0]["raison"] in ("stop", "durée maximale")
    assert r[0]["px_sortie"] >= r[0]["stop_initial"] * (1 - 0.01)


def test_regle_standard_inchangee():
    """La règle du moteur (« standard ») est inchangée par l'ajout des variantes de recherche."""
    df = _hausse_puis_essoufflement()
    sig = _signal_unique(df, 61)
    assert Regles().sortie == "standard"
    a = simuler(df, sig, Regles())
    b = simuler(df, sig, replace(Regles(), essoufflement_ema=21))       # paramètre sans effet hors variante
    assert a == b


# ------------------------------------------------------------------------------------------------- Monte-Carlo
def _bougies15(n: int = 5760, graine: int = 2, sigma: float = 0.003) -> list[list[float]]:
    r = np.random.default_rng(graine)
    c = 100 * np.exp(np.cumsum(r.normal(0, sigma, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    h, lo = np.maximum(o, c) * 1.001, np.minimum(o, c) * 0.999
    return [[i * 900_000, o[i], h[i], lo[i], c[i], 1.0] for i in range(n)]


def test_monte_carlo_2000_trajectoires_horizons_et_probabilites():
    t0 = time.perf_counter()
    r = MC.simuler(_bougies15(), "momentum", graine=1)
    assert time.perf_counter() - t0 < 5                     # ne bloque pas (≈ 0,1 s en pratique)
    assert r["disponible"] and r["trajectoires"] == 2000 and r["informatif"] is True
    assert list(r["horizons"]) == ["15 min", "1 h", "4 h", "24 h", "7 j"]
    for v in r["horizons"].values():
        assert math.isclose(v["vert"] + v["rouge"] + v["bleu"], 1.0, abs_tol=1e-9)
        assert min(v["vert"], v["rouge"], v["bleu"]) >= 0
    # plus l'horizon est long, moins il reste de trajectoires « ni l'un ni l'autre »
    bleus = [v["bleu"] for v in r["horizons"].values()]
    assert all(a >= b for a, b in zip(bleus, bleus[1:]))
    assert r["objectif_relatif"] > 0 > r["stop_relatif"] and r["limites"]
    assert {t["issue"] for t in r["traces"]} <= {"vert", "rouge", "bleu"}


def test_monte_carlo_reproductible_et_objectif_par_strategie():
    a = MC.simuler(_bougies15(), "momentum", graine=5)
    b = MC.simuler(_bougies15(), "momentum", graine=5)
    assert a["horizons"] == b["horizons"]
    c = MC.simuler(_bougies15(), "mean_reversion", graine=5)
    assert c["objectif_relatif"] < a["objectif_relatif"]    # objectif plus proche pour les stratégies de retour


def test_monte_carlo_blocs_conservent_la_volatilite_groupee():
    """Volatilité en grappes : le rééchantillonnage par blocs garde l'autocorrélation des |rendements|."""
    r = np.random.default_rng(0)
    n = 6000
    vol = np.repeat(r.choice([0.001, 0.01], n // 200), 200)
    m = np.column_stack([r.normal(0, 1, n) * vol, np.zeros(n), np.zeros(n)])
    idx = MC.indices_blocs(n, 2000, 50, np.random.default_rng(1))
    x = np.abs(m[idx][:, :, 0])

    def ac1(a: np.ndarray) -> float:
        return float(np.mean([np.corrcoef(z[:-1], z[1:])[0, 1] for z in a]))
    iid = np.abs(m[np.random.default_rng(2).integers(0, n, (50, 2000))][:, :, 0])
    assert ac1(x) > 0.2 > ac1(iid)


def test_monte_carlo_historique_insuffisant():
    r = MC.simuler(_bougies15(100), "momentum")
    assert r["disponible"] is False and "insuffisant" in r["raison"]


def test_monte_carlo_jamais_lu_par_le_moteur():
    import pathlib
    racine = pathlib.Path(__file__).resolve().parents[1] / "backend"
    for f in [racine / "runner.py", *(racine / "portfolio").glob("*.py"), *(racine / "execution").glob("*.py")]:
        assert "montecarlo" not in f.read_text(), f


# ------------------------------------------------------------------------------------------------- API et activité
def _journal(db) -> None:
    t = 1_700_000_000_000
    rows = [("i1", t, "BTC-EUR", "buy", "momentum"), ("i2", t + 3_600_000, "BTC-EUR", "sell", "momentum"),
            ("i3", t + 7_200_000, "ETH-EUR", "buy", "breakout")]
    for iid, ts, mk, side, strat in rows:
        db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,amount,strategy,status,client_order_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", (iid, ts, "simulation", mk, side, "market", "1", strat, "FILLED", iid))
    fills = [("f1", "i1", t, "BTC-EUR", "buy", "0.01", "50000", "1.25"),
             ("f2", "i2", t + 3_600_000, "BTC-EUR", "sell", "0.01", "51000", "1.275"),
             ("f3", "i3", t + 7_200_000, "ETH-EUR", "buy", "0.1", "3000", "0.75")]
    for fid, iid, ts, mk, side, a, px, fee in fills:
        db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee_eur,mode) VALUES(?,?,?,?,?,?,?,?,?)",
                (fid, iid, ts, mk, side, a, px, fee, "simulation"))
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) "
            "VALUES(?,?,?,?,?,?,?,?,?,0)", ("d1", t + 7_000_000, "simulation", "SOL-EUR", "breakout", "acheter", 0,
                                            json.dumps(["garde statistique non passée"]), "{}"))


def test_activite_par_strategie_et_marqueurs(tmp_path):
    from backend.api.activite import activite, cycles
    from backend.storage.db import Database
    db = Database(tmp_path / "a.db")
    _journal(db)
    cyc, marq = cycles(db, "simulation")
    assert [m["sens"] for m in marq] == ["achat", "vente", "achat"]
    vente = marq[1]
    assert vente["prix"] == 51000 and vente["strategie"] == "momentum" and vente["resultat_eur"] == "7.48"
    cat = [{"nom": "momentum", "libelle": "momentum", "etat": "active"},
           {"nom": "breakout", "libelle": "breakout", "etat": "active"}]
    a = {s["nom"]: s for s in activite(db, "simulation", cat, 171)["strategies"]}
    assert a["momentum"]["achats"] == 1 and a["momentum"]["ventes"] == 1 and a["momentum"]["taux_reussite"] == 1.0
    assert a["momentum"]["resultat_realise_eur"] == "7.48" and a["momentum"]["positions_ouvertes"] == []
    assert a["breakout"]["positions_ouvertes"] == ["ETH-EUR"] and a["breakout"]["resultat_realise_eur"] == "0.00"
    assert a["breakout"]["dernier_refus"]["raisons"] == ["garde statistique non passée"]
    assert a["breakout"]["marches_surveilles"] == 171


def test_api_activite_marqueurs_montecarlo(api):  # noqa: F811
    from backend.graphiques.magasin import Magasin
    from backend.storage.db import Database
    c, pw, tmp, _ = api
    for u in ("/api/strategies/activite", "/api/marqueurs/BTC-EUR", "/api/montecarlo/BTC-EUR"):
        assert c.get(u).status_code == 401                 # session obligatoire
    c.post("/api/login", json={"password": pw})
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher
    db = Database(tmp / "e.db")
    _journal(db)
    s = Settings(db_path=tmp / "e.db", role="api", secrets_dir=tmp, cookie_secure=True)
    DisplayPublisher(db, s.display_file, lambda: 2).publish(force=True)    # copie d'affichage lue par l'API
    a = c.get("/api/strategies/activite").json()
    noms = {s["nom"]: s for s in a["strategies"]}
    assert noms["momentum"]["etat"] == "active" and noms["retournement"]["etat"].startswith("laboratoire")
    m = c.get("/api/marqueurs/BTC-EUR").json()
    assert [x["sens"] for x in m["marqueurs"]] == ["achat", "vente"]
    assert c.get("/api/marqueurs/btc").status_code == 400
    r = c.get("/api/montecarlo/BTC-EUR").json()
    assert r["disponible"] is False                         # aucune bougie : rien d'inventé
    now = int(time.time() * 1000)
    Magasin(tmp / "g").ajouter("BTC-EUR", "15m", [[now // 900_000 * 900_000 - (2000 - i) * 900_000, *b[1:]]
                                                  for i, b in enumerate(_bougies15(2000))], now)
    r = c.get("/api/montecarlo/BTC-EUR?strategie=inconnue_x").json()   # mémoire 5 min par (marché, stratégie)
    assert r["disponible"] and r["strategie"] == "defaut" and r["trajectoires"] == 2000
    assert c.get("/api/montecarlo/BTC-EUR?methode=autre").status_code == 400


# ------------------------------------------------------------------------------------------------- opportunités manquées
def test_journal_manquees_classe_cause_et_issue():
    from backend.analyse.manquees import JournalManquees, classer_cause
    j = JournalManquees()
    t0 = 1_700_000_000_000
    ev = {"market": "SOL-EUR", "sens": "hausse", "prix": 100.0, "ts_echange_ms": t0, "motif": "mouvement rapide (10 s)"}
    j.ouvrir(ev, {"resultat": "signal refusé", "raisons": ["garde statistique : t = 1,2 < 3,95"]}, t0 + 200, 120.0)
    assert j.ouvrir({**ev, "ts_echange_ms": t0 + 1000}, {"resultat": "aucun signal"}, t0 + 1200) is None  # dédoublonné
    ev2 = {"market": "ADA-EUR", "sens": "hausse", "prix": 1.0, "ts_echange_ms": t0}
    j.ouvrir(ev2, {"resultat": "aucun signal"}, t0 + 100, 90.0)
    j.ouvrir({"market": "XRP-EUR", "sens": "baisse", "prix": 2.0}, {"resultat": "aucun signal"}, t0)   # baisse : ignorée
    for m, (p_sol, p_ada) in {5: (101.0, 1.0), 15: (102.0, 0.999), 60: (103.0, 0.998)}.items():
        j.mettre_a_jour({"SOL-EUR": p_sol, "ADA-EUR": p_ada}, t0 + m * 60_000)
    r = j.resume()
    par = {e["marche"]: e for e in r["dernieres"]}
    # PATCH 28 : la garde est détaillée (historique, espérance, seuil statistique)
    assert par["SOL-EUR"]["cause"] == "garde_seuil" and par["SOL-EUR"]["issue"] == "hausse réelle"
    assert par["SOL-EUR"]["manquee"] and not par["SOL-EUR"]["erreur_probable"]    # refus voulu : pas une erreur
    assert par["ADA-EUR"]["issue"] == "fausse alerte" and not par["ADA-EUR"]["manquee"]
    assert r["manquees"] == 1 and r["classees"] == 2 and r["en_suivi"] == 0
    assert classer_cause("signal refusé", ["minimum de commande Bitvavo non atteint"], 10) == "capital"
    assert classer_cause("signal refusé", ["donnée périmée (12 s)"], 10) == "donnees"
    # PATCH 25 : le motif réel passe avant la latence ; la latence n'est la cause que si rien d'autre n'explique
    assert classer_cause("aucun signal", [], 1500) == "aucun_signal"
    assert classer_cause("signal refusé", ["seuil t non atteint"], 1500) == "garde_seuil"   # PATCH 28
    assert classer_cause("signal refusé", [], 1500) == "latence"
    assert classer_cause("achat accepté", [], 10, retard_ms=6 * 60_000) == "tardif"


def test_achat_apres_debut_du_mouvement_compte_comme_tardif():
    from backend.analyse.manquees import JournalManquees
    j = JournalManquees()
    t0 = 1_700_000_000_000
    ev = {"market": "SOL-EUR", "sens": "hausse", "prix": 100.0, "ts_echange_ms": t0}
    j.ouvrir(ev, {"resultat": "aucun signal"}, t0)
    j.ouvrir({**ev, "prix": 103.0}, {"resultat": "achat accepté"}, t0 + 8 * 60_000)
    assert j.ouvertes["SOL-EUR"]["cause"] == "tardif" and j.ouvertes["SOL-EUR"]["retard_ms"] == 8 * 60_000


def test_apprentissage_par_strategie_et_regime(tmp_path):
    from backend.api.activite import apprentissage
    from backend.storage.db import Database
    db = Database(tmp_path / "a.db")
    _journal(db)
    ouv = [{"mode": "simulation", "marche": "BTC-EUR", "ts": 1_700_000_000_000 - 5_000, "strategie": "momentum",
            "raisons": ["signal confirmé"], "details": {"regime": "haussier"}}]
    a = apprentissage(db, "simulation", ouv)
    assert a["positions_cloturees"] == 1
    t = a["par_strategie_et_regime"][0]
    assert (t["strategie"], t["regime"], t["positions"], t["taux_reussite"]) == ("momentum", "haussier", 1, 1.0)
    assert t["echantillon_suffisant"] is False and a["meilleures"][0]["raisons_achat"] == ["signal confirmé"]


def test_journal_manquees_conserve_apres_redemarrage() -> None:
    """Le journal (entrées suivies, classées, compteurs) survit à un redémarrage : rien de ce qui a été appris n'est
    perdu lors d'une mise à jour ; un état illisible est ignoré sans bloquer le démarrage."""
    import json

    from backend.analyse.manquees import JournalManquees
    j = JournalManquees()
    t0 = 1_770_000_000_000
    j.ouvrir({"market": "BTC-EUR", "sens": "hausse", "prix": 100.0}, {"resultat": "aucun signal"}, t0)
    j.ouvrir({"market": "ETH-EUR", "sens": "hausse", "prix": 10.0}, {"resultat": "aucun signal"}, t0 + 50 * 60_000)
    j.mettre_a_jour({"BTC-EUR": 103.0, "ETH-EUR": 10.0}, t0 + 61 * 60_000)        # BTC classé, ETH encore suivi
    etat = json.loads(json.dumps(j.etat()))                                      # aller-retour par la base (JSON)
    k = JournalManquees()
    assert k.restaurer(etat)
    assert k.resume()["classees"] == 1 and k.resume()["en_suivi"] == 1 and k.resume()["manquees"] == 1
    k.mettre_a_jour({"ETH-EUR": 10.0}, t0 + 111 * 60_000)                         # le suivi continue après reprise
    assert k.resume()["classees"] == 2
    vide = JournalManquees()
    assert not vide.restaurer({"version": 1, "closes": 5}) and not vide.restaurer("x") and not vide.restaurer(None)
    assert vide.resume()["classees"] == 0
