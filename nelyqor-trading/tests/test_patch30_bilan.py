"""PATCH 30 — bilan quotidien (Europe/Paris), analyse des décisions, dossier vidéo TikTok, export sans secret.

Journal construit À LA MAIN dans une base jetable (tests) : aucune donnée de marché n'est inventée par le code testé."""
from __future__ import annotations

import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.bilan import quotidien as BQ
from backend.bilan import video as V
from backend.storage.db import Database

P = ZoneInfo("Europe/Paris")
JOUR = "2026-12-10"


def ms(jour: str, h: int, m: int = 0) -> int:
    y, mo, d = map(int, jour.split("-"))
    return int(datetime(y, mo, d, h, m, tzinfo=P).timestamp() * 1000)


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "e.db")
    yield d
    d.close()


def fill(db, fid, ts, mk, side, qty, px, fee, intent, strat="pro_x", otype="market"):
    db.exec("INSERT OR IGNORE INTO intents(id,ts,mode,market,side,order_type,strategy,status,details) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (intent, ts, "simulation", mk, side, otype, strat, "filled", "{}"))
    db.exec("INSERT OR IGNORE INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,taker,mode) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (fid, intent, ts, mk, side, str(qty), str(px), str(fee), "EUR", str(fee), 1,
                                                "simulation"))


def equity(db, ts, eq, pos=0.0):
    db.exec("INSERT OR REPLACE INTO equity_snapshots VALUES(?,?,?,?,?)", (ts, "simulation", str(eq), str(eq - pos), str(pos)))


def test_bornes_journee_paris_et_changement_d_heure():
    a, b = BQ.bornes_jour("2026-03-29")          # passage à l'heure d'été : journée de 23 h
    assert (b - a) == 23 * 3_600_000
    a, b = BQ.bornes_jour("2026-10-25")          # retour à l'heure d'hiver : 25 h
    assert (b - a) == 25 * 3_600_000
    assert BQ.jour_de(ms(JOUR, 0, 30)) == JOUR and BQ.jour_de(ms(JOUR, 0, 0) - 1) == "2026-12-09"


def test_journee_positive_realise_frais_sans_double_comptage(db):
    equity(db, ms(JOUR, 0) - 60_000, 500.0)
    fill(db, "b1", ms(JOUR, 9), "SOL-EUR", "buy", 1.0, 100.0, 0.25, "i1")
    # fills partiels de la vente, et une ligne en DOUBLE (même identifiant) : jamais comptée deux fois
    fill(db, "s1", ms(JOUR, 11), "SOL-EUR", "sell", 0.4, 106.0, 0.106, "i2")
    fill(db, "s1", ms(JOUR, 11), "SOL-EUR", "sell", 0.4, 106.0, 0.106, "i2")
    fill(db, "s2", ms(JOUR, 11, 1), "SOL-EUR", "sell", 0.6, 106.0, 0.159, "i2")
    net = 106.0 - 0.106 - 0.159 - 100.25
    equity(db, ms(JOUR, 23, 59), 500.0 + net)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    f = b["finances"]
    assert b["statut"] == "final"
    assert f["benefices_realises_eur"] == pytest.approx(net, abs=0.01)
    assert f["frais_eur"] == pytest.approx(0.25 + 0.106 + 0.159, abs=1e-4)
    assert f["performance_eur"] == pytest.approx(net, abs=0.01)
    assert b["activite"]["achats"] == 1 and b["activite"]["ventes"] == 1
    op = b["operations"][0]
    assert op["prix_achat"] == pytest.approx(100.0) and op["prix_vente"] == pytest.approx(106.0)
    assert op["resultat_net_eur"] == pytest.approx(net, abs=0.01)


def test_journee_negative_et_analyse(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    fill(db, "b1", ms(JOUR, 9), "ADA-EUR", "buy", 100, 1.0, 0.25, "i1")
    fill(db, "s1", ms(JOUR, 10), "ADA-EUR", "sell", 100, 0.95, 0.2375, "i2", otype="stopLoss")
    equity(db, ms(JOUR, 23, 59), 100 - 5.4875)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    assert b["finances"]["performance_eur"] < 0 and b["finances"]["pertes_realisees_eur"] == pytest.approx(-5.49, abs=0.01)
    assert b["operations"][0]["motif_vente"].startswith("stop déclenché")
    d = V.construire(b)
    assert "difficile" in d["accroche"] or "sans filtre" in d["accroche"]
    assert "ADA" in d["voix_off"] and "fictif" in d["voix_off"]


def test_journee_sans_transaction(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    equity(db, ms(JOUR, 23, 59), 100.0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    assert b["operations"] == [] and b["finances"]["performance_eur"] == 0
    d = V.construire(b)
    assert "rien acheté" in d["accroche"]
    assert "Aucune opération clôturée" in d["consigne_claude"]


def test_position_ouverte_depuis_la_veille_et_latent(db):
    veille = "2026-12-09"
    equity(db, ms(veille, 12), 100.0, 0.0)
    fill(db, "b1", ms(veille, 15), "BTC-EUR", "buy", 0.001, 50_000, 0.125, "i1")
    equity(db, ms(JOUR, 0) - 60_000, 100.0 - 0.125 + 0.0, 50.0)     # latent au début : 50 − 50,125
    equity(db, ms(JOUR, 23, 59), 100.0 - 0.125 + 2.0, 52.0)          # latent à la fin : 52 − 50,125
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    f = b["finances"]
    assert f["positions_ouvertes"] == 1 and f["resultat_realise_eur"] == 0
    assert f["variation_latent_eur"] == pytest.approx(2.0, abs=0.01)
    assert f["ecart_rapprochement_eur"] == pytest.approx(0.0, abs=0.01)
    assert b["operations"] == []                   # ouverte la veille : pas une opération du jour


def test_apport_de_capital_n_est_pas_un_gain_et_reinitialisation(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source) VALUES(?,?,?,?,?,?,?,?)",
            ("f1", ms(JOUR, 10), "simulation", "deposit", "EUR", "400", "400", "owner"))
    equity(db, ms(JOUR, 23, 59), 500.0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    assert b["finances"]["performance_eur"] == 0 and b["finances"]["apports_nets_eur"] == 400
    db.kv_set("nouveau_depart", {"capital_eur": "500", "ts_ms": ms(JOUR, 12)}, 0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    assert b["finances"]["reinitialisation"]["pendant_la_journee"]
    assert b["finances"]["capital_debut_eur"] == 500 and b["finances"]["performance_eur"] == 0


def test_bilan_provisoire_utilise_l_equity_actuelle(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 14), equity_actuelle=103.0)
    assert b["statut"] == "provisoire" and b["finances"]["performance_eur"] == 3.0
    assert "provisoires" in V.construire(b)["voix_off"]


def test_capital_non_mesurable_jamais_estime(db):
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    assert b["finances"]["capital_debut_eur"] is None and b["finances"]["performance_eur"] is None
    assert any("non mesurable" in n for n in b["finances"]["notes"])
    assert "non mesurable" in V.construire(b)["voix_off"]


def test_abandon_depuis_le_sommet_identifie(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    fill(db, "b1", ms(JOUR, 9), "PORTAL-EUR", "buy", 2500, 0.02, 0.125, "ia")
    fill(db, "s1", ms(JOUR, 13), "PORTAL-EUR", "sell", 2500, 0.0204, 0.1275, "ib")
    db.kv_set("suivis_securisation_simulation", [{"marche": "PORTAL-EUR", "intent_achat": "ia", "gain_max_net": 0.12,
                                                   "gain_max_brut": 0.125, "baisse_max": -0.01, "seuil": None,
                                                   "historique": []}], 0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    o = b["operations"][0]
    assert o["abandonne_depuis_sommet"] == pytest.approx(0.12 - o["rendement_net"], abs=1e-6)
    assert any(m["type"] == "bénéfice insuffisamment sécurisé" for m in b["analyse"]["mauvaises"])
    assert "rétrospectivement" in b["analyse"]["avertissement"]


def test_script_correspond_aux_donnees_et_n_invente_rien(db):
    equity(db, ms(JOUR, 0) - 60_000, 500.0)
    fill(db, "b1", ms(JOUR, 9), "SOL-EUR", "buy", 1.0, 100.0, 0.25, "i1")
    fill(db, "s1", ms(JOUR, 11), "SOL-EUR", "sell", 1.0, 104.0, 0.26, "i2")
    equity(db, ms(JOUR, 23, 59), 503.49)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    d = V.construire(b)
    # chaque montant en euros cité dans la voix off provient du bilan
    autorises = {V._eur(x, s) for x in (b["finances"]["performance_eur"], b["finances"]["capital_fin_eur"],
                                         b["operations"][0]["resultat_net_eur"]) for s in (True, False)}
    cites = {x.strip() for x in re.findall(r"[−+]?[\d ]+,\d\d €", d["voix_off"])}
    assert cites and cites <= autorises
    assert [s["debut_s"] for s in d["decoupage"]] == [0, 5, 15, 30, 42, 55]
    assert "SOL" in d["voix_off"] and d["mention_simulation"] in d["consigne_claude"]
    for cle in ("Format", "Données financières", "Opérations sélectionnées", "Analyse des décisions",
                "Découpage seconde par seconde", "Style graphique", "Description TikTok", "Hashtags", "Graphiques"):
        assert cle in d["consigne_claude"]


def test_export_ne_fuit_aucun_secret(db):
    equity(db, ms(JOUR, 0) - 60_000, 100.0)
    db.exec("INSERT INTO incidents(id,ts,severity,kind,message) VALUES(?,?,?,?,?)",
            ("x", ms(JOUR, 8), "warn", "api", "erreur api_key=ABCDEF0123456789ABCDEF0123456789ABCD depuis 10.1.2.3 "
                                               "contact owner@example.com"))
    equity(db, ms(JOUR, 23, 59), 100.0)
    b = BQ.calculer(db, "simulation", JOUR, ms(JOUR, 0) + 30 * 3_600_000)
    exp = V.export(b)
    tout = json.dumps(exp, ensure_ascii=False)
    for secret in ("ABCDEF0123456789ABCDEF0123456789ABCD", "10.1.2.3", "owner@example.com", "api_key="):
        assert secret not in tout
    assert set(exp["fichiers"]) >= {"rapport.md", "donnees.json", "operations.csv", "script_voix_off.txt", "montage.txt",
                                    "description_tiktok.txt", "consigne_claude.txt"}
