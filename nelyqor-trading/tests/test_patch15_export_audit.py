"""PATCH 15 — export d'audit : lecture seule, aucun secret, contenu complet pour vérifier les chiffres."""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

from backend.storage.db import Database

ROOT = Path(__file__).resolve().parents[1]


def test_export_audit_sans_secret_et_en_lecture_seule(tmp_path):
    db = Database(tmp_path / "e.db")
    db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee_eur,mode) VALUES('f1','i1',1,'ETH-EUR','buy','1','100','0.25','simulation')")
    db.exec("INSERT INTO control_commands(id,ts,command,payload,status) VALUES('c1',1,'update_request','{\"signature\":\"s\"}','done')")
    db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(1,'owner','login','203.0.113.9',1,'{}')")
    for k in ("passkeys", "used_command_nonces", "push_token_x", "maj_demande", "inconnue_future"):
        db.kv_set(k, {"x": k})
    # JSON imbriqués : clés sensibles enfouies dans des clés AUTORISÉES
    db.kv_set("profil_strategie", {"profil": "equilibre", "commande": {"signature": "abc", "sig_nonce": "n1",
                                   "options": [{"password_ok": True, "cle": "x" * 64}]}})
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,status,client_order_id,exchange_order_id,last_error) "
            "VALUES('i1',1,'simulation','ETH-EUR','buy','market','filled','cli-SECRET','ex-SECRET','erreur SECRET')")
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) VALUES"
            "('d1',1,'simulation','ETH-EUR','s','acheter',1,'[\"r\"]','{\"token\":\"t\",\"ok\":{\"session_id\":\"s\"}}',0)")
    db.close()
    avant = (tmp_path / "e.db").read_bytes()
    r = subprocess.run([sys.executable, "-", ], input=(ROOT / "scripts/export_audit.py").read_bytes(), capture_output=True,
                       env={**os.environ, "NELYQOR_DB_PATH": str(tmp_path / "e.db")}, timeout=60)
    assert r.returncode == 0, r.stderr
    d = json.loads(gzip.decompress(r.stdout))
    texte = json.dumps(d)
    assert d["fills"][0]["id"] == "f1" and d["kv"]["profil_strategie"]["v"]["profil"] == "equilibre"
    assert d["decisions"][0]["details"] == {"ok": {}} and d["decisions"][0]["reasons"] == ["r"]
    for interdit in ("passkeys", "used_command_nonces", "push_token_x", "203.0.113.9", "control_commands", '"signature"',
                     "sig_nonce", "password", "SECRET", "x" * 64, "maj_demande", "inconnue_future", '"token"', "session_id"):
        assert interdit not in texte, interdit
    assert d["format"] == "nelyqor-audit-2" and d["resume"]["fills"] == 1
    assert (tmp_path / "e.db").read_bytes() == avant


def test_analyse_audit_distingue_executions_et_positions(tmp_path):
    from tests.audit_synthetique import ecrire
    src = ecrire(tmp_path / "audit.json.gz")
    r = subprocess.run([sys.executable, str(ROOT / "scripts/analyse_audit.py"), str(src), str(tmp_path / "r.md")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    a = json.loads((tmp_path / "r.json").read_text())
    assert a["executions"] == {"total": 6, "achats": 4, "ventes": 2, "frais_eur": 0.7}
    p = a["positions"]
    assert (p["cloturees"], p["gagnantes"], p["perdantes"], p["en_cours"]) == (2, 1, 1, 1)
    assert p["net_total"] == 0.15 and p["profit_factor"]["valeur"] == 2.0
    i = a["indices"]
    assert i["achats_doublons_moins_2min"] == 1 and i["rachats_moins_de_6h"] == 1
    assert i["gain_superieur_a_2x_frais_puis_perte"] == 1 and i["extremes_mesurables"] == 2
    assert "espérance nette insuffisante" in (tmp_path / "r.md").read_text()


def test_audit_bougies_chevauchantes_frais_reels_incomplets_apports_et_mode(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("aa", ROOT / "scripts/analyse_audit.py")
    aa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aa)
    H1 = 3_600_000
    # extrêmes : une bougie qui commence AVANT l'achat (ou finit après la vente) n'est jamais utilisée
    ser = {"1h": [(0, 999.0, 1.0), (H1, 110.0, 95.0), (2 * H1, 120.0, 90.0), (3 * H1, 999.0, 1.0)]}
    ex = aa.extremes(ser, H1 // 2, 3 * H1 + H1 // 2)
    assert (ex["haut"], ex["bas"], ex["resolution"]) == (120.0, 90.0, "1h")
    assert ex["couverture"] == 0.667 and ex["incertain"] is True                 # 2 h sur 3 couvertes : signalé incertain
    assert aa.extremes(ser, H1, 3 * H1)["incertain"] is False                    # couverture complète
    assert aa.extremes(ser, H1 // 2, H1 + H1 // 2).get("haut") is None           # aucune bougie entière : aucune valeur
    fin = {"1m": [(H1 // 2 + k * 60_000, 101.0 + k, 99.0) for k in range(60)], **ser}
    assert aa.extremes(fin, H1 // 2, H1 + H1 // 2)["resolution"] == "1m"          # données fines utilisées
    # profit factor : aucun gain -> 0 ; aucune perte -> non défini (jamais une division par zéro)
    assert aa.profit_factor([], [-1.0])["valeur"] == 0.0 and aa.profit_factor([1.0], [])["valeur"] is None
    assert aa.profit_factor([], [])["valeur"] is None
    # apports neutralisés, mode filtré, historique incomplet compté à part
    from backend.storage.db import Database
    db = Database(tmp_path / "a.db")
    for ts, mode, eq in ((1, "simulation", "500"), (10, "simulation", "1500"), (1, "real", "50")):
        db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (ts, mode, eq, eq, "0"))
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,identified) "
            "VALUES('x',5,'simulation','deposit','EUR','1000','1000',1)")
    c = aa._capital(db, "simulation", 0, 2**62)
    assert c["apports_nets"] == 1000 and c["variation_hors_apports"] == 0 and c["rendement_hors_apports"] == 0
    db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
            "VALUES('v',NULL,20,'BTC-EUR','sell','0.1','50000','1','EUR','1','simulation')")
    db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
            "VALUES('r',NULL,20,'ETH-EUR','buy','1','10','0','EUR','0','real')")
    a = aa.analyser({"kv": {}}, db, "simulation")
    assert a["positions"]["historique_incomplet"] == 1 and a["positions"]["perdantes"] == 0
    assert a["executions"]["total"] == 1                                             # l'exécution « real » est exclue
