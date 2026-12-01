"""PATCH 14.1 — historique des investissements : positions regroupées (achats multiples, ventes partielles / totales),
comptabilité exacte et identique au journal, aucun doublon, aucune valeur inventée, historique complet publié vers
l'affichage, trois portefeuilles indépendants."""
from __future__ import annotations

import json
from decimal import Decimal

from backend.api import historique as H
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from backend.strategies.adaptatif_direct import ObservateurAdaptatif
from backend.strategies.adaptative import FRAIS_TAKER
from backend.strategies.evenementiel import ligne_journal
from backend.strategies.persistance import instantane

H1 = 3_600_000


def _fill(db, fid, ts, mk, side, amount, price, fee, intent=None, mode="simulation"):
    db.exec("INSERT OR IGNORE INTO fills(id,intent_id,ts,market,side,amount,price,fee_eur,mode) VALUES(?,?,?,?,?,?,?,?,?)",
            (fid, intent, ts, mk, side, str(amount), str(price), str(fee), mode))


def _principal_db(tmp_path):
    db = Database(tmp_path / "e.db")
    t = 1_000 * H1
    _fill(db, "f1", t, "ETH-EUR", "buy", "1", "100", "0.25")
    _fill(db, "f2", t + H1, "ETH-EUR", "buy", "1", "110", "0.275")            # renfort
    _fill(db, "f3", t + 2 * H1, "ETH-EUR", "sell", "0.5", "120", "0.15", "i3")  # vente partielle
    _fill(db, "f3", t + 2 * H1, "ETH-EUR", "sell", "0.5", "120", "0.15", "i3")  # doublon : ignoré
    _fill(db, "f4", t + 3 * H1, "ETH-EUR", "sell", "1.5", "130", "0.4875", "i4")  # vente totale (stop)
    _fill(db, "f5", t + 4 * H1, "SOL-EUR", "buy", "2", "50", "0.25")
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,status) VALUES('i4',?,?,?,?,?,?)",
            (t, "simulation", "ETH-EUR", "sell", "stopLoss", "filled"))
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) "
            "VALUES('d3',?,?,?,?,?,1,?,'{}',0)", (t + 2 * H1 - 1000, "simulation", "ETH-EUR", "tendance", "vendre",
                                                  json.dumps(["objectif partiel atteint"])))
    db.kv_set("positions_ouvertures", [{"mode": "simulation", "marche": "ETH-EUR", "ts": t - 1000, "strategie": "tendance",
                                        "raisons": ["tendance haussière confirmée"]}])
    db.kv_set("prix_direct", {"SOL-EUR": {"prix": 55.0, "ms": t + 5 * H1}})
    return db, t


def test_principal_regroupe_achats_et_ventes_partielles_comptabilite_exacte(tmp_path):
    db, t = _principal_db(tmp_path)
    xs = H.principal(db, "simulation")
    v = [p for p in xs if p["statut"] == "vendu"]
    o = [p for p in xs if p["statut"] == "en_cours"]
    assert len(v) == 1 and len(o) == 1
    p = v[0]
    assert [e["nature"] for e in p["executions"]] == ["ouverture", "renfort", "vente_partielle", "vente_complete"]
    assert p["achats"] == 2 and p["ventes_partielles"] == 1 and len(p["executions"]) == 4   # aucun doublon
    assert Decimal(p["investi_eur"]) == 210 and Decimal(p["recupere_eur"]) == 255
    assert Decimal(p["frais_eur"]) == Decimal("1.1625")
    assert Decimal(p["resultat_net_eur"]) == Decimal("43.8375")                 # 255 − 210 − 1,1625
    # même résultat que la reconstitution déjà utilisée par l'application (aucune divergence de comptabilité)
    try:
        from backend.api.app import _cloturees
    except ImportError:   # environnement sans FastAPI : vérifié en recette
        _cloturees = None
    assert _cloturees is None or Decimal(_cloturees(db, "simulation")[0]["resultat_eur"]) == Decimal(p["resultat_net_eur"]).quantize(Decimal("0.01"))
    assert p["duree_ms"] == 3 * H1 and p["strategie"] == "tendance"
    assert p["executions"][0]["raisons"] == ["tendance haussière confirmée"]
    assert p["executions"][2]["raisons"] == ["objectif partiel atteint"]
    assert "stop" in p["executions"][3]["raisons"][0]
    assert p["executions"][1]["raisons"] is None                                 # non enregistrée : jamais inventée
    q = o[0]
    assert Decimal(q["valeur_actuelle_eur"]) == 110 and Decimal(q["resultat_latent_eur"]) == Decimal("9.75")
    assert Decimal(q["investi_eur"]) == 100 and q["ouverture_ms"] == t + 4 * H1


def test_filtres_bilan_pagination(tmp_path):
    db, t = _principal_db(tmp_path)
    xs = H.principal(db, "simulation")
    assert len(H.filtrer(xs, "vendus", None)) == 1 and len(H.filtrer(xs, "vendus", t + 4 * H1)) == 0
    b = H.bilan(H.filtrer(xs, "vendus", None))
    assert b == {"clotures": 1, "gagnantes": 1, "perdantes": 0, "neutres": 0, "non_calculables": 0, "taux_reussite": "1.0000",
                 "benefice_net_eur": "43.84", "frais_eur": "1.16"}
    assert H.bilan([])["taux_reussite"] is None
    now = 1_765_000_000_000
    assert now - 86_400_000 < H.debut_periode("aujourdhui", now) <= now and H.debut_periode("tout", now) is None


def test_vente_sans_achat_enregistre_jamais_completee(tmp_path):
    db = Database(tmp_path / "e.db")
    _fill(db, "x1", 5, "BTC-EUR", "sell", "0.1", "50000", "1")
    p = H.principal(db, "simulation")[0]
    assert p["statut"] == "vendu" and p["resultat_net_eur"] is None and "non enregistré" in p["note"]


def _photo(bid, ts):
    return {"bid": bid, "ask": bid * 1.001, "ts": ts}


def test_adaptatif_valeurs_exactes_du_journal_et_trois_portefeuilles_separes(tmp_path):
    db = Database(tmp_path / "e.db")
    ad = ObservateurAdaptatif(lambda o: db.exec("INSERT OR REPLACE INTO opportunites(id,ts,marche,origine,statut,mode,score,"
                                                "conditions,raisons,prix_entree,prix_sortie,quantite,frais_eur,resultat_eur,"
                                                "execution,maj_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ligne_journal(o)))
    t = 2_000 * H1
    ad._acheter("ETH-EUR", "cfg", "lateral", _photo(2000.0, t), 0.001, 0.0002, t, {"raison": "espérance positive", "moyenne": 0.01})
    ad._gerer(t + 60_000, {"ETH-EUR": _photo(1500.0, t + 60_000)})              # stop : vente virtuelle
    ad._acheter("SOL-EUR", "cfg", "lateral", _photo(150.0, t + 2 * H1), 0.001, 0.0002, t + 2 * H1, {"raison": "r", "moyenne": 0.01})
    ad.valo["500"] = {"t": t + 3 * H1, "v": 0, "prix": {"SOL-EUR": 160.0}}
    db.kv_set("observateurs_etat", instantane(ad, None, None))
    db.kv_set("haute_frequence", {"adaptatif": ad.etat()})
    for nom in ("500", "100"):
        xs = H.adaptatif(db, nom)
        pf = ad.portefeuilles[nom]
        v = [p for p in xs if p["statut"] == "vendu"]
        assert len(v) == len(pf.journal) == 1
        j = pf.journal[0]
        p = v[0]
        assert abs(Decimal(p["resultat_net_eur"]) - Decimal(str(j["resultat_eur"]))) < Decimal("0.0001")
        assert Decimal(p["investi_eur"]) + Decimal(p["frais_achat_eur"]) == Decimal(str(j["montant"])).quantize(Decimal("0.0001")) \
            or abs(Decimal(p["investi_eur"]) + Decimal(p["frais_achat_eur"]) - Decimal(str(j["montant"]))) < Decimal("0.0002")
        assert p["executions"][0]["raisons"] and p["executions"][1]["raisons"] == [j["raison"]]
        assert p.get("note") is None and p["portefeuille"] == nom
        o = [p for p in xs if p["statut"] == "en_cours"]
        assert len(o) == 1 and o[0]["marche"] == "SOL-EUR"
        q = pf.positions["SOL-EUR"]
        if nom == "500":
            lat = Decimal(str(q["qte"])) * 160 - Decimal(str(q["montant"]))
            assert abs(Decimal(o[0]["resultat_latent_eur"]) - lat) < Decimal("0.0002")
        else:
            assert o[0]["valeur_actuelle_eur"] is None                          # cours non relevé : pas de valeur
    # aucune fusion : les identifiants et montants de chaque portefeuille restent distincts
    assert {p["id"] for p in H.adaptatif(db, "500")}.isdisjoint({p["id"] for p in H.adaptatif(db, "100")})


def test_adaptatif_ancien_format_sans_execution_complete_par_le_journal(tmp_path):
    db = Database(tmp_path / "e.db")
    t = 3_000 * H1
    montant, entree, sortie, c = 20.0, 100.0, 103.0, FRAIS_TAKER
    qte = montant * (1 - c) / entree
    recu = qte * sortie * (1 - c)
    for o in ({"id": "b", "ts": t, "marche": "ADA-EUR", "origine": "adaptatif/100", "statut": "decision_acheter",
               "raisons": ["cfg", "r", "montant virtuel 20.00 €"], "prix_entree": entree},
              {"id": "s", "ts": t + H1, "marche": "ADA-EUR", "origine": "adaptatif/100", "statut": "decision_vendre",
               "raisons": ["durée maximale"], "prix_entree": entree, "prix_sortie": 103.1, "resultat_eur": round(recu - montant, 4)}):
        db.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,mode,score,conditions,raisons,prix_entree,prix_sortie,"
                "quantite,frais_eur,resultat_eur,execution,maj_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ligne_journal(o))
    db.kv_set("observateurs_etat", {"adaptatif": {"portefeuilles": {"100": {"journal": [
        {"marche": "ADA-EUR", "t_achat": t, "t_vente": t + H1, "entree": entree, "sortie": sortie,
         "resultat_eur": recu - montant, "rendement": recu / montant - 1, "raison": "durée maximale"}]}}}})
    p = H.adaptatif(db, "100")[0]
    assert abs(Decimal(p["resultat_net_eur"]) - Decimal(str(recu - montant))) < Decimal("0.0001")
    assert Decimal(p["executions"][1]["prix"]) == Decimal("103.0")             # prix exécuté du journal, pas le bid
    # sans journal : le prix de vente exécuté n'est pas enregistré → affiché comme manquant, jamais reconstitué
    db.kv_set("observateurs_etat", {})
    p2 = H.adaptatif(db, "100")[0]
    assert p2["executions"][1]["prix"] is None and "non enregistré" in p2["note"]
    assert Decimal(p2["resultat_net_eur"]) == Decimal(str(round(recu - montant, 4))).quantize(Decimal("0.0001"))


def test_affichage_recoit_tout_l_historique_de_facon_incrementale(tmp_path):
    src = Database(tmp_path / "e.db")
    now = [10_000 * H1]
    for k in range(1_200):                                                    # plus que la fenêtre de 1000 lignes
        src.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,conditions,raisons,maj_ms) VALUES(?,?,?,?,?,?,?,?)",
                 (f"r{k}", now[0] - 3_000 + k, "X-EUR", "radar", "vue", "{}", "[]", now[0]))
    for k in range(5):
        src.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,conditions,raisons,maj_ms) VALUES(?,?,?,?,?,?,?,?)",
                 (f"a{k}", k, "ETH-EUR", "adaptatif/500", "decision_acheter", "{}", "[]", k))
    src.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) "
             "VALUES('d0',1,'simulation','ETH-EUR','s','vendre',1,'[]','{}',0)")
    src.exec("INSERT INTO candles(market,interval,ts,close) VALUES('ETH-EUR','1h',?,'100')", (now[0] - H1,))
    pub = DisplayPublisher(src, tmp_path / "d.db", lambda: now[0])
    pub.publish(force=True)
    dst = Database(tmp_path / "d.db")
    n = lambda sql: dst.one(sql)["n"]  # noqa: E731
    assert n("SELECT COUNT(*) n FROM opportunites WHERE origine='adaptatif/500'") == 5
    assert n("SELECT COUNT(*) n FROM decisions") == 1 and n("SELECT COUNT(*) n FROM candles") == 1
    # publications suivantes : seules les nouvelles lignes sont relues, les anciennes ne sont jamais effacées
    src.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,conditions,raisons,maj_ms) VALUES(?,?,?,?,?,?,?,?)",
             ("a9", now[0], "ETH-EUR", "adaptatif/500", "decision_vendre", "{}", "[]", now[0]))
    now[0] += 20_000
    pub.publish()
    assert n("SELECT COUNT(*) n FROM opportunites WHERE origine='adaptatif/500'") == 6
    assert n("SELECT COUNT(*) n FROM opportunites") == 1000 + 5   # fenêtre glissante (1000 lignes) inchangée + virtuels
    assert n("SELECT COUNT(*) n FROM decisions") == 1 and n("SELECT COUNT(*) n FROM candles") == 1
