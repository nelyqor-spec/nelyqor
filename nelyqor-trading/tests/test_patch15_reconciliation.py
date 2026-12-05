"""PATCH 15 — réconciliation financière : l'historique des investissements (backend/api/historique.py) doit concorder
EXACTEMENT avec le journal comptable (backend/accounting/ledger.py) : quantités, coût restant, résultat réalisé, résultat
latent, frais, espèces et capital. Cas imposé : achat → vente partielle → nouvel achat → vente partielle → clôture."""
from __future__ import annotations

import random
from decimal import Decimal as Dec

from backend.accounting.ledger import Fill, Ledger
from backend.api import historique as H
from backend.storage.db import Database

T0 = 1_770_000_000_000


def _ins(db, fills):
    for i, (ts, mk, side, a, p, fee) in enumerate(fills):
        db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (f"f{i:04d}", None, ts, mk, side, str(a), str(p), str(fee), "EUR", str(fee),
                                                  "simulation"))


def _ledger(fills, cash):
    led = Ledger(Dec(cash))
    for i, (ts, mk, side, a, p, fee) in enumerate(fills):
        led.apply_fill(Fill(ts, mk, side, Dec(str(a)), Dec(str(p)), Dec(str(fee)), "EUR", Dec(str(fee)), f"f{i:04d}"))
    return led


def test_cas_impose_cout_moyen_courant_sans_effet_retroactif(tmp_path):
    db = Database(tmp_path / "e.db")
    f = [(T0, "ETH-EUR", "buy", "1", "100", "0.25"),          # coût 100,25
         (T0 + 1, "ETH-EUR", "sell", "0.5", "120", "0.15"),   # sort 50,125 -> réalisé 60 − 0,15 − 50,125 = 9,725
         (T0 + 2, "ETH-EUR", "buy", "1", "200", "0.50"),      # coût restant 50,125 + 200,5 = 250,625 pour 1,5
         (T0 + 3, "ETH-EUR", "sell", "0.75", "210", "0.39375"),  # sort 125,3125 -> 157,5 − 0,39375 − 125,3125 = 31,79375
         (T0 + 4, "ETH-EUR", "sell", "0.75", "190", "0.35625")]  # sort 125,3125 -> 142,5 − 0,35625 − 125,3125 = 16,83125
    _ins(db, f)
    (p,) = H.principal(db, "simulation")
    assert p["statut"] == "vendu" and [e["nature"] for e in p["executions"]] == \
        ["ouverture", "vente_partielle", "renfort", "vente_partielle", "vente_complete"]
    assert [e.get("resultat_realise_eur") for e in p["executions"] if e["sens"] == "vente"] == ["9.7250", "31.7938", "16.8312"]  # arrondi au plus proche pair
    # la première vente partielle garde SON coût (50,125), même après le second achat plus cher
    assert p["executions"][1]["cout_sortant_eur"] == "50.1250"
    led = _ledger(f, "1000")
    assert Dec(p["resultat_net_eur"]) == led.s.realized_eur.quantize(Dec("0.0001")) == Dec("58.3500")
    # mêmes opérations, position encore ouverte après la deuxième vente partielle
    db2 = Database(tmp_path / "e2.db")
    _ins(db2, f[:4])
    db2.kv_set("prix_direct", {"ETH-EUR": {"prix": 180.0, "ms": T0 + 5}})
    (o,) = H.principal(db2, "simulation")
    led2 = _ledger(f[:4], "1000")
    pos = led2.s.positions["ETH"]
    assert Dec(o["resultat_realise_eur"]) == led2.s.realized_eur.quantize(Dec("0.0001")) == Dec("41.5188")
    assert Dec(o["quantite_restante"]) == pos.qty and Dec(o["cout_restant_eur"]) == pos.cost_eur.quantize(Dec("0.0001"))
    assert Dec(o["resultat_latent_eur"]) == (pos.qty * 180 - pos.cost_eur).quantize(Dec("0.0001"))
    assert Dec(o["resultat_latent_eur"]) == led2.unrealized_eur({"ETH": Dec(180)}).quantize(Dec("0.0001"))


def test_reconciliation_aleatoire_capital_especes_positions_realise_latent_frais(tmp_path):
    rnd = random.Random(15)
    for essai in range(25):
        db = Database(tmp_path / f"r{essai}.db")
        fills, qte = [], {"ETH-EUR": Dec(0), "SOL-EUR": Dec(0), "ADA-EUR": Dec(0)}
        ts = T0
        for _ in range(rnd.randint(5, 40)):
            mk = rnd.choice(list(qte))
            px = Dec(str(round(rnd.uniform(0.5, 300), 4)))
            ts += rnd.randint(1, 3_600_000)
            if qte[mk] > 0 and rnd.random() < 0.45:
                q = qte[mk] if rnd.random() < 0.4 else (qte[mk] * Dec(str(round(rnd.uniform(0.1, 0.9), 2)))).quantize(Dec("0.00000001"))
                side = "sell"
                qte[mk] -= q
            else:
                q = Dec(str(round(rnd.uniform(0.01, 3), 6)))
                side = "buy"
                qte[mk] += q
            fills.append((ts, mk, side, q, px, (q * px * Dec("0.0025")).quantize(Dec("0.00000001"))))
        _ins(db, fills)
        prix = {mk: Dec(str(round(rnd.uniform(0.5, 300), 4))) for mk in qte}
        db.kv_set("prix_direct", {mk: {"prix": float(v), "ms": ts} for mk, v in prix.items()})
        xs = H.principal(db, "simulation")
        led = _ledger(fills, "100000")
        # 1. aucune exécution perdue ni dupliquée
        assert sorted(e["id"] for p in xs for e in p["executions"]) == [f"f{i:04d}" for i in range(len(fills))]
        # 2. résultat réalisé : positions vendues + ventes partielles des positions ouvertes = journal comptable
        real = sum(Dec(p["resultat_net_eur"] if p["statut"] == "vendu" else p["resultat_realise_eur"]) for p in xs)
        assert abs(real - led.s.realized_eur) < Dec("0.001"), essai
        # 3. positions ouvertes : quantité et coût restant identiques au journal ; latent identique
        ouvertes = {p["marche"]: p for p in xs if p["statut"] == "en_cours"}
        for mk in qte:
            pos = led.s.positions.get(mk.split("-")[0])
            if pos is None or pos.qty == 0:
                assert mk not in ouvertes
                continue
            o = ouvertes[mk]
            assert Dec(o["quantite_restante"]) == pos.qty
            assert abs(Dec(o["cout_restant_eur"]) - pos.cost_eur) < Dec("0.001")
            assert abs(Dec(o["resultat_latent_eur"]) - (pos.qty * Dec(str(float(prix[mk]))) - pos.cost_eur)) < Dec("0.001")
        # 4. frais et espèces : espèces = capital initial − achats − frais d'achat + ventes − frais de vente
        frais = sum(Dec(p["frais_eur"]) for p in xs)
        assert frais == led.s.fees_eur.quantize(Dec("0.0001")) or abs(frais - led.s.fees_eur) < Dec("0.001")
        especes = Dec(100000) - sum(Dec(p["investi_eur"]) for p in xs) + sum(Dec(p["recupere_eur"]) for p in xs) - frais
        assert abs(especes - led.s.cash["EUR"]) < Dec("0.001")
        # 5. capital = espèces + valeur des positions = capital initial + réalisé + latent
        latent = sum(Dec(p["resultat_latent_eur"]) for p in xs if p["statut"] == "en_cours")
        valeur = sum(Dec(p["valeur_actuelle_eur"]) for p in xs if p["statut"] == "en_cours")
        px_led = {mk.split("-")[0]: Dec(str(float(v))) for mk, v in prix.items()}
        assert abs(especes + valeur - led.value_eur(px_led)) < Dec("0.001")
        assert abs(Dec(100000) + real + latent - led.value_eur(px_led)) < Dec("0.001")


def test_vente_superieure_a_la_quantite_jamais_completee(tmp_path):
    db = Database(tmp_path / "e.db")
    _ins(db, [(T0, "ETH-EUR", "buy", "1", "100", "0.25"), (T0 + 1, "ETH-EUR", "sell", "1", "110", "0.27")])
    db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
            "VALUES('x',NULL,?, 'ETH-EUR','sell','0.5','110','0.1','EUR','0.1','simulation')", (T0 + 2,))
    xs = H.principal(db, "simulation")
    assert any(p.get("resultat_net_eur") is None and "non" in (p.get("note") or "") for p in xs)


def test_these_enregistree_comparee_au_resultat_reel_apres_cloture(tmp_path):
    db = Database(tmp_path / "t.db")
    f = [(T0, "ETH-EUR", "buy", "1", "100", "0.25"), (T0 + 3_600_000, "ETH-EUR", "sell", "1", "110", "0.275"),
         (T0 + 7_200_000, "ETH-EUR", "buy", "1", "100", "0.25")]
    _ins(db, f)
    db.kv_set("theses_simulation", {f"ETH-EUR|{T0 - 5_000}": {"ts": T0 - 5_000, "esperance_nette": 0.01,
                                                              "scenario_defavorable": -0.03, "scenario_favorable": 0.05,
                                                              "duree_estimee_h": 2, "horizon": "moyen terme"}})
    xs = H.principal(db, "simulation")
    vendu = next(x for x in xs if x["statut"] == "vendu")
    ouvert = next(x for x in xs if x["statut"] == "en_cours")
    t = vendu["these"]
    assert t["resultat"]["rendement_net"] == float(vendu["rendement"])
    assert t["dans_l_intervalle_10_90"] is False and t["lecture"].startswith("hors")   # ≈ +9,2 % > 5 %
    assert t["ecart_duree_h"] == -1.0
    assert "these" not in ouvert                    # aucune thèse enregistrée pour le second achat : rien d'inventé
    assert H.bilan_theses(xs)["theses_cloturees"] == 1
