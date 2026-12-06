"""Rejeu local d'une hausse juste après redémarrage, sans connexion à une place."""
import json
from decimal import Decimal as D

import pytest

from backend.runner import Engine
from tests.conftest import STATE_KEY
from tests.test_audit_entree_papier_nelyqor import M, T, make, proposes


def ventes(db):
    return sum((D(f["amount"]) for f in db.q("SELECT amount FROM fills WHERE side='sell'")), D(0))


@pytest.mark.parametrize("redemarrage", [False, True])
async def test_la_hausse_ne_liquide_pas_sur_signal_de_vente_partielle_en_papier(tmp_path, redemarrage):
    eng, db, st = await make(tmp_path, 500, "1")
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    await eng.executer_evenementiel()
    qty = eng.held_positions("simulation")[M].qty
    entree = e.positions[M].entree
    assert qty > 0 and not e.positions[M].partiel
    eng.sauver_evenementiel()
    if redemarrage:
        eng = Engine(eng.s, db, eng.rest, eng.clock, state_key=STATE_KEY)
        eng.start()
        eng.clock.advance(1000)
        await eng.step()
        assert eng.real_exec is None
        e = eng.evenementiel
        assert e.mode == "simulation" and e.positions[M].entree == entree
        assert eng.held_positions("simulation")[M].qty == qty
    eng.clock.advance(1000)
    eng.rest.df = eng.rest.df * (entree * 1.05 / eng.rest._px())
    await eng.refresh_tickers()
    st = eng.states[M]
    assert 1.049 < float(st.best_bid) / entree < 1.051
    photo = {"bid": float(st.best_bid), "pression_acheteuse_30s": .8, "var_10s": .01}
    e.seconde({M: photo}, eng.clock.now_ms())
    demandes = [o["part"] for o in e.ordres if o["cote"] == "sell"]
    await eng.executer_evenementiel()
    print("APRÈS HAUSSE", redemarrage, "parts", demandes, "vendu", ventes(db), "détenu_ini", qty,
          "reste_evenementiel", e.positions.get(M).qte if M in e.positions else None)
    assert demandes == [] and ventes(db) == 0
    assert eng.held_positions("simulation")[M].qty == qty
    assert e.positions[M].qte == pytest.approx(float(qty))
    # Contrôle : une intention de sortie intégrale authentique reste suivie.
    e.seconde({M: {**photo, "pression_acheteuse_30s": .2, "var_10s": -.01}}, eng.clock.now_ms())
    assert [o["part"] for o in e.ordres if o["cote"] == "sell"] == [1.0]
    await eng.executer_evenementiel()
    assert ventes(db) == qty and M not in eng.held_positions("simulation")
    assert M not in e.positions
    assert not db.q("SELECT * FROM opportunites WHERE statut='vente_partielle'")


async def test_revenir_en_observation_retablit_le_partiel_virtuel(tmp_path):
    eng, db, st = await make(tmp_path, 500, "1")
    assert eng.set_radar_mode("simulation")["ok"]
    assert eng.set_radar_mode("observation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    qte = e.positions[M].qte
    px = e.positions[M].entree
    e.seconde({M: {"bid": px * 1.05, "pression_acheteuse_30s": .8, "var_10s": .01,
                   "liquidite_eur_1pct": 10000}}, T + 1000)
    assert e.positions[M].partiel and e.positions[M].qte == pytest.approx(qte / 2)
    assert e.ordres == [] and ventes(db) == 0
    row = db.one("SELECT conditions FROM opportunites WHERE statut='vente_partielle'")
    assert json.loads(row["conditions"])["bid"] == pytest.approx(px * 1.05)


@pytest.mark.parametrize("fraction", [0.5, None])
async def test_executer_refuse_fraction_inattendue_sans_vendre(tmp_path, fraction):
    eng, db, st = await make(tmp_path, 500, "1")
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    await eng.executer_evenementiel()
    qty = eng.held_positions("simulation")[M].qty
    e.ordres.append({"cote": "sell", "marche": M, "part": fraction, "id": e.positions[M].id})
    await eng.executer_evenementiel()
    assert ventes(db) == 0
    assert eng.held_positions("simulation")[M].qty == qty
    assert not db.q("SELECT * FROM intents WHERE side='sell'")
