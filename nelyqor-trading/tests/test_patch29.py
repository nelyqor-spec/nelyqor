"""PATCH 29 — blocage des achats : signal obsolète, exploration contrôlée (simulation, 5 à 10 €, 50 €, 3 positions),
journal d'apprentissage des décisions (1/5/15/30/60 min), mode de la stratégie événementielle, achat fictif de bout en
bout. Ces tests vérifient des PROPRIÉTÉS (bornes, refus non contournés, désactivation par défaut, chemin du Guardian),
jamais une rentabilité."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from decimal import Decimal as D
from pathlib import Path

import numpy as np
import pandas as pd

from backend.analyse import journal_decisions as JDM
from backend.analyse.explication import _main_motif
from backend.analyse.journal_decisions import JournalDecisions
from backend.core.clock import FakeClock
from backend.core.config import HardLimits
from backend.portfolio import decision as DEC
from backend.portfolio import exploration as XP
from backend.portfolio.decision import DecisionEngine, HeldPosition, age_signal, rang_opportunite
from backend.runner import invariants_achat
from backend.strategies.base import Signals, Strategy
from tests.conftest import post_command
from tests.test_maj_strategies import EveryK, state_for, trend_df
from tests.test_resilience import make_engine

H = 3_600_000
M = 60_000
FRONT = Path(__file__).resolve().parents[1] / "frontend" / "app.js"


def _entree(df=None, strat=None, **kw):
    df = trend_df(drift=0.006) if df is None else df
    de = DecisionEngine([strat or EveryK()], HardLimits.load(), D("0.0025"), D("0.0015"))
    st = kw.pop("st", None) or _etat(df)
    eq = kw.pop("equity", D(500))
    return de.evaluate_entry(st.info, st, df, eq, kw.pop("dispo", eq), D(0), kw.pop("held", None), D(1_000_000),
                             **kw)[0]


def _etat(df):
    """Marché de test au minimum Bitvavo de 5 € (minimum en base négligeable, comme la plupart des marchés EUR)."""
    from backend.market_data.models import MarketInfo
    from tests.conftest import BTC_RAW
    st = state_for(df)
    st.info = MarketInfo.from_bitvavo({**BTC_RAW, "minOrderInBaseAsset": "0.00000001"})
    return st


def _xp(engage=D(0), positions=0):
    return XP.ContexteExploration(engage=engage, positions=positions)


class Persistant(Strategy):
    """Signal vrai sur les `duree` dernières bougies (et toutes les 30 bougies avant)."""
    name = "persistant"

    def __init__(self, duree: int) -> None:
        super().__init__({})
        self.duree = duree

    def signals(self, df: pd.DataFrame) -> Signals:
        n = len(df)
        e = np.zeros(n, dtype=bool)
        e[::30] = True
        e[n - self.duree:] = True
        return Signals(e, np.zeros(n, dtype=bool), np.full(n, 0.8), 24)


# ------------------------------------------------------------------ 4. signal obsolète (achat trop tardif)
def test_age_du_signal():
    assert age_signal(np.array([0, 1, 1, 0, 1, 1, 1], bool)) == 3
    assert age_signal(np.array([1, 1], bool)) == 2
    assert age_signal(np.array([1, 0], bool)) == 0 and age_signal(np.array([], bool)) == 0


def test_signal_obsolete_refuse_et_signal_frais_examine():
    vieux = _entree(strat=Persistant(DEC.AGE_MAX_SIGNAL + 2), risque_auto=True)
    assert vieux.action == "attendre" and any("signal obsolète" in r for r in vieux.reasons)
    assert _main_motif(vieux.reasons)[0] == "signal_obsolete"
    frais = _entree(strat=Persistant(1), risque_auto=True)
    assert not any("signal obsolète" in r for r in frais.reasons) and frais.details["age_signal_barres"] == 1
    # la protection s'applique aussi à l'exploration : jamais contournée
    vieux_x = _entree(strat=Persistant(DEC.AGE_MAX_SIGNAL + 2), risque_auto=True, seuil_t=1e6, exploration=_xp())
    assert vieux_x.action == "attendre" and "experimental" not in vieux_x.details


# ------------------------------------------------------------------ 3. exploration contrôlée
def test_exploration_absente_par_defaut_aucun_changement():
    a = _entree(risque_auto=True, seuil_t=1e6)
    b = _entree(risque_auto=True, seuil_t=1e6, exploration=None)
    assert a.action == b.action == "attendre" and a.reasons == b.reasons and "experimental" not in a.details
    assert any("avantage net non démontré" in r for r in a.reasons)


def test_exploration_petite_position_marquee_sur_refus_du_seul_seuil():
    p = _entree(risque_auto=True, seuil_t=1e6, exploration=_xp())
    assert p.action == "acheter" and p.details["methode"] == XP.METHODE and p.order_type == "market"
    e = p.details["experimental"]
    assert e["type"] == "exploration" and e["n_cycles"] >= 20 and e["esperance_nette"] > 0 and e["t"] < e["seuil_t"]
    assert any("avantage net non démontré" in r for r in e["refus_moteur_principal"])   # refus principal conservé
    assert D(5) <= p.amount_quote <= D(10)
    assert p.details["perte_estimee_au_stop_eur"] <= p.details["budget_perte_eur"] == 5.0
    assert 0 < p.details["stop"] < p.details["prix_reference_achat"]
    assert invariants_achat(p) is None
    assert rang_opportunite(p)[0] == 0.0 < rang_opportunite(_entree(risque_auto=True))[0]   # toujours après le principal
    assert _main_motif(p.reasons[:-1])[0] == "seuil_statistique"


def test_exploration_ne_contourne_aucun_autre_refus():
    kw = {"risque_auto": True, "seuil_t": 1e6}
    rare = _entree(strat=EveryK(k=100), exploration=_xp(), **kw)             # historique insuffisant (< 20 cycles)
    assert rare.action == "attendre" and "experimental" not in rare.details
    baisse = _entree(df=trend_df(drift=-0.001), exploration=_xp(), **kw)     # espérance négative démontrée
    assert baisse.action == "attendre" and "experimental" not in baisse.details
    plein = _entree(exploration=_xp(positions=3), **kw)
    assert plein.action == "attendre" and any("3 positions expérimentales" in r for r in plein.reasons)
    epuise = _entree(exploration=_xp(engage=D("45")), **kw)
    assert epuise.action == "attendre" and any("budget insuffisant" in r for r in epuise.reasons)
    pos = HeldPosition("BTC-EUR", D("0.0001"), D(1), 0, "factice", D("0.5"))
    tenu = _entree(exploration=_xp(), held=pos, **kw)
    assert tenu.action == "attendre" and any("renforcement" in r for r in tenu.reasons)
    df = trend_df(drift=0.006)
    st = _etat(df)
    st.best_ask = st.best_bid * D("1.01")                                     # écart de 1 % > 0,4 %
    large = _entree(df=df, st=st, exploration=_xp(), **kw)
    assert large.action == "attendre" and any("écart achat/vente" in r for r in large.reasons)
    pauvre = _entree(exploration=_xp(), dispo=D(3), **kw)                     # trésorerie fictive insuffisante
    assert pauvre.action == "attendre" and any("trésorerie" in r for r in pauvre.reasons)
    # dans tous ces cas, le motif publié reste celui de la garde principale (jamais « exploration »)
    for q in (plein, epuise, large, pauvre):
        assert _main_motif(q.reasons)[0] == "seuil_statistique"


def test_exploration_montant_et_budget():
    m, motif = XP.montant(D("3"), D(500), _xp(), D(500), D("0.0025"), 0.05)
    assert motif is None and m == D("5.00")                                   # jamais sous 5 €
    m, motif = XP.montant(D("7.34"), D(500), _xp(), D(500), D("0.0025"), 0.05)
    assert motif is None and m == D("7.34")                                   # le plus petit montant permis
    m, motif = XP.montant(D("12"), D(500), _xp(), D(500), D("0.0025"), 0.05)
    assert m == 0 and "plafond de 10 €" in motif                              # jamais agrandi au-delà de 10 €
    assert XP.budget(D(500)) == D(50) and XP.budget(D(200)) == D(20)          # 50 € et jamais plus de 10 %
    m, motif = XP.montant(D("5"), D(200), _xp(engage=D("16")), D(200), D("0.0025"), 0.05)
    assert m == 0 and "budget" in motif
    m, motif = XP.montant(D("10"), D(500), _xp(), D(500), D("0.0025"), 0.6)  # perte au stop 6 € > 1 % de 500 €
    assert m == 0 and "1 %" in motif


def test_invariants_exploration_reverifies():
    base = {"methode": XP.METHODE, "montant_eur": "6", "stop": 0.9, "prix_reference_achat": 1.0,
            "perte_estimee_au_stop_eur": 0.5, "budget_perte_eur": 5.0,
            "experimental": {"type": "exploration", "n_cycles": 25, "esperance_nette": 0.001}}
    p = type("P", (), {"details": base})()
    assert invariants_achat(p) is None
    for k, v, attendu in (("montant_eur", "11", "5 à 10"), ("stop", 1.1, "stop"),
                          ("perte_estimee_au_stop_eur", 6.0, "perte au stop")):
        q = type("P", (), {"details": {**base, k: v}})()
        assert attendu in invariants_achat(q)
    q = type("P", (), {"details": {**base, "experimental": {**base["experimental"], "n_cycles": 12}}})()
    assert "historique insuffisant" in invariants_achat(q)
    q = type("P", (), {"details": {**base, "experimental": {**base["experimental"], "esperance_nette": -0.01}}})()
    assert "espérance" in invariants_achat(q)


async def test_exploration_desactivee_par_defaut_commande_et_jamais_en_reel(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    seen = []
    eng.decider.evaluate_entry = lambda *a, **k: (seen.append(k), [])[1]  # type: ignore[method-assign]
    await eng.step()
    assert seen and all(k["exploration"] is None for k in seen) and not eng.exploration_active()
    post_command(eng, "x1", clock.now_ms(), "set_exploration", {"actif": True})
    clock.advance(61_000)
    seen.clear()
    await eng.step()
    assert json.loads(db.one("SELECT result FROM control_commands WHERE id='x1'")["result"])["ok"]
    assert eng.exploration_active() and seen and all(isinstance(k["exploration"], XP.ContexteExploration) for k in seen)
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='exploration contrôlée'")["n"] == 1
    assert eng._contexte_exploration("real", {}, {}) is None                  # jamais en réel
    post_command(eng, "x2", clock.now_ms(), "set_exploration", {"actif": "oui"})
    clock.advance(61_000)
    await eng.step()
    assert not json.loads(db.one("SELECT result FROM control_commands WHERE id='x2'")["result"])["ok"]


def test_api_exploration(tmp_path):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    c = TestClient(create_app(s, AuthManager(hash_password("un-mot-de-passe-solide-42"))), base_url="https://t")
    assert c.get("/api/exploration").status_code == 401
    assert c.get("/api/journal_decisions").status_code == 401
    h = {"X-CSRF-Token": c.post("/api/login", json={"password": "un-mot-de-passe-solide-42"}).json()["csrf"]}
    r = c.get("/api/exploration").json()
    assert r["actif"] is False and r["bilan"]["positions"] == 0 and r["regles"]["positions_max"] == 3
    assert r["regles"]["montant_max_eur"] == "10" and r["regles"]["budget_eur"] == "50"
    assert c.get("/api/journal_decisions").json()["cumul"] == {}
    assert c.post("/api/control/exploration", json={"actif": True}).status_code == 403            # CSRF requis
    assert c.post("/api/control/exploration", json={"actif": True}, headers=h).status_code == 422  # confirmation
    assert c.post("/api/control/exploration", json={"actif": True, "confirmation": True}, headers=h).status_code == 200
    assert c.post("/api/control/exploration", json={"actif": False}, headers=h).status_code == 200  # arrêt libre
    cmds = [r["command"] for r in open_command_writer(s.commands_file).q("SELECT command FROM control_commands")]
    assert cmds == ["set_exploration", "set_exploration"]


# ------------------------------------------------------------------ 7. achat fictif de bout en bout
def _moteur_avec_signal_valide(tmp_path, clock):
    eng, db = make_engine(tmp_path, clock)
    debut = clock.now_ms() // H * H - 1200 * H
    eng.rest.df = trend_df(n=1200, drift=0.006, start=debut)                 # tendance nette : t très au-dessus du seuil
    eng.decider.strategies = [EveryK(k=30)]
    return eng, db


async def test_signal_valide_declenche_un_achat_fictif_de_bout_en_bout(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = _moteur_avec_signal_valide(tmp_path, clock)
    await eng.step()
    achats = db.q("SELECT market,strategy,accepted,reasons FROM decisions WHERE accepted=1")
    assert achats, "un signal validé par la garde doit produire un achat fictif"
    assert {a["strategy"] for a in achats} == {"factice"}
    ordres = db.q("SELECT market,side,order_type,post_only,status FROM intents WHERE mode='simulation'")
    assert ordres and all(o["side"] == "buy" for o in ordres)               # ordre FICTIF soumis (Guardian passé)
    # le comparateur a préféré un ordre limité (faiseur) : il est rempli quand le marché passe sous son prix
    df = eng.rest.df
    df.iloc[-1, df.columns.get_loc("close")] *= 0.99
    clock.advance(61_000)
    await eng.step()
    pos = eng.held_positions("simulation")
    assert pos and all(p.stop > 0 and p.qty > 0 for p in pos.values())      # position ouverte, stop posé
    assert all(eng.paper.in_order.get(p.market.split("-")[0], D(0)) > 0 for p in pos.values())   # stop réservé
    meta = db.kv_get("position_meta_simulation")
    assert all(not m.get("experimental") for m in meta.values())           # achat PRINCIPAL, pas une exploration
    assert eng.exec.mode == "simulation"                                    # jamais d'ordre réel
    # l'opportunité est journalisée pour l'apprentissage (prix d'entrée exécutable, décision, raison)
    ouv = list(eng.journal_decisions.ouverts.values())
    assert any(e["decision"] == "acceptee" and e["prix_entree"] > 0 for e in ouv)


# ------------------------------------------------------------------ 5. journal d'apprentissage des décisions
def _ent(accepte=False, raisons=("avantage net non démontré : t = 1.00 < seuil 3.95",), mk="BTC-EUR", s="momentum"):
    return {"market": mk, "strategy": s, "accepted": accepte, "reasons": list(raisons)}


def test_journal_releves_apres_frais_qualites_et_cumuls():
    j = JournalDecisions()
    t0 = 1_770_000_000_000
    assert j.ouvrir(_ent(), t0, 100.0)
    assert not j.ouvrir(_ent(), t0 + 10 * M, 100.0)                        # même signal, même heure : une seule entrée
    assert j.ouvrir(_ent(accepte=True, raisons=("conditions d'entrée réunies",)), t0 + 10 * M, 100.0)
    assert not j.ouvrir(_ent(s="-"), t0, 100.0) and not j.ouvrir(_ent(mk="ETH-EUR"), t0, None)
    chemin = {0: 100.0, 1: 99.0, 5: 98.0, 15: 101.0, 30: 103.0, 45: 104.0, 60: 102.0, 70: 102.0}
    for mn, px in chemin.items():
        j.observer(t0 + mn * M + 2000, lambda m, px=px, mn=mn: (px, t0 + mn * M + 2000))
    clos = [e for e in j.clos if e["decision"] == "refusee"]
    assert len(clos) == 1
    e = clos[0]
    assert e["motif"] == "seuil_statistique" and e["statut"] == "complet"
    assert e["points"]["60"]["net"] == round(JDM.net(100.0, 102.0), 6) and not e["points"]["60"]["en_retard"]
    assert e["points"]["1"]["net"] < 0                                     # frais et baisse comptés
    assert e["meilleur_net_possible"] == round(JDM.net(100.0, 104.0), 6)
    assert e["score_entree"] == round((104 - 100) / (104 - 98), 3) and e["qualite_entree"] == "bonne"
    assert e["score_sortie_60"] == round((102 - 98) / (104 - 98), 3)
    r = j.resume()
    c = r["cumul"]["refusee:seuil_statistique"]
    assert c["n"] == 1 and c["horizons"]["60"]["n"] == 1 and c["horizons"]["60"]["net_moyen"] > 0
    assert set(c["horizons"]) == {"1", "5", "15", "30", "60"}


def test_journal_jamais_de_prix_impute_ni_de_releve_anterieur():
    j = JournalDecisions()
    t0 = 1_770_000_000_000
    j.ouvrir(_ent(), t0, 100.0)
    j.observer(t0 + 61 * M, lambda m: (101.0, t0 - 5000))                  # prix reçu AVANT la décision : ignoré
    assert not next(iter(j.ouverts.values()))["points"]
    j.observer(t0 + 31 * M, lambda m: (101.0, t0 + 31 * M))                # premier prix reçu 31 min après
    p = next(iter(j.ouverts.values()))["points"]
    assert p["1"]["en_retard"] and p["15"]["en_retard"] and not p["30"]["en_retard"] and "60" not in p
    j.observer(t0 + 4 * H, lambda m: None)                                 # plus aucun prix : clos non évaluable
    assert not j.ouverts and j.clos[-1]["statut"] == "non évaluable" and j.clos[-1]["qualite_entree"] == "non évaluable"
    c = j.resume()["cumul"]["toutes"]
    assert c["non_evaluables"] == 1 and "1" not in c["horizons"]           # relevé en retard exclu des moyennes


def test_journal_repris_apres_redemarrage():
    j = JournalDecisions()
    t0 = 1_770_000_000_000
    j.ouvrir(_ent(), t0, 100.0)
    j.observer(t0 + 2 * M, lambda m: (100.5, t0 + 2 * M))
    k = JournalDecisions()
    k.restaurer(json.loads(json.dumps(j.etat())))
    assert k.ouverts.keys() == j.ouverts.keys() and k.dernier == j.dernier
    assert not k.ouvrir(_ent(), t0 + 5 * M, 100.0)                          # déduplication conservée


# ------------------------------------------------------------------ 6. interface : mode de la stratégie événementielle
def test_texte_du_mode_evenementiel_suit_le_mode_choisi():
    if not shutil.which("node"):
        import pytest
        pytest.skip("node indisponible")
    src = FRONT.read_text()
    f = re.search(r"const MODES_EV = \{.*?\n\};\nfunction modeEvenementiel\(choisi, applique\) \{.*?\n\}", src, re.S)
    assert f, "fonction modeEvenementiel introuvable"
    js = ("const esc = (x) => String(x);\n" + f.group(0) +
          "\nconsole.log(JSON.stringify([modeEvenementiel('simulation','simulation'), modeEvenementiel('observation',"
          "'observation'), modeEvenementiel('simulation','observation'), modeEvenementiel(undefined, undefined)]));")
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out[0].startswith('<p class="reason">Simulation') and "VIRTUELLES" not in out[0]
    assert "Mode appliqué par le moteur : Simulation" in out[0]
    assert out[1].startswith('<p class="reason">Observation')
    assert "encore le mode « Observation »" in out[2]                       # écart interface / moteur signalé
    assert out[3].startswith('<p class="reason">Observation')
    assert "Observation : décisions et exécutions VIRTUELLES au carnet réel (rien n'est acheté). Simulation" not in src
