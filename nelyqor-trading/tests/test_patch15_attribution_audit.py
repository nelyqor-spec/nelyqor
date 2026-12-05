"""Une notification ou une décision voisine ne prouve pas le motif d'un fill."""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

from backend.storage.db import Database

ROOT = Path(__file__).resolve().parents[1]


def fixture(tmp_path):
    p = tmp_path / "audit_fixture.db"
    db = Database(p)
    for k, market, mode, code, typ in (
        ("a", "AAA-EUR", "simulation", "recuperation", "market"),
        ("b", "BBB-EUR", "simulation", "do-not-export-this-string", "market"),
        ("c", "CCC-EUR", "simulation", "stop", "stopLoss"),
        ("d", "DDD-EUR", "real", "liquidation", "market"),
        ("e", "EEE-EUR", "simulation", "recuperation", "market"),
        ("f", "FFF-EUR", "simulation", "sortie", "market"),
    ):
        details = json.dumps({"purpose": code, "token": "SYNTH_TOKEN", "trigger": "12345"})
        db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,status,details) VALUES(?,2,?,?,"
                "'sell',?,'filled',?)", (k, mode, "ZZZ-EUR" if k == "e" else market, typ, details))
        db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
                "VALUES(?,NULL,1,?,'buy','1','10','0.02','EUR','0.02',?)", (k + "0", market, mode))
        db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,mode) "
                "VALUES(?,?,3,?,'sell','1','9','0.02','EUR','0.02',?)", (k + "1", k, market, mode))
        db.exec("INSERT INTO decisions(id,ts,mode,market,action,accepted,reasons,details,hypothetical) "
                "VALUES(?,2,?,?,'vendre',1,'[\"motif voisin non authentifié\"]','{}',0)", (k + "d", mode, market))
    db.close()
    return p


def export(p):
    avant = p.read_bytes()
    r = subprocess.run([sys.executable, "-"], input=(ROOT / "scripts/export_audit.py").read_bytes(),
                       env={**os.environ, "NELYQOR_DB_PATH": str(p)}, capture_output=True, timeout=30, check=True)
    assert p.read_bytes() == avant
    return json.loads(gzip.decompress(r.stdout))


def test_exporte_seulement_des_motifs_connus_simulation(tmp_path):
    d = export(fixture(tmp_path))
    actual = {x["id"]: x["motif_intention"] for x in d["intents"] if "motif_intention" in x}
    assert actual == {"a": "recuperation", "c": "stop", "e": "recuperation", "f": "sortie"}
    text = json.dumps(d)
    assert "SYNTH_TOKEN" not in text and "do-not-export-this-string" not in text
    assert all("details" not in x for x in d["intents"])


def test_analyse_lie_le_fill_et_ignore_les_decisions_voisines(tmp_path):
    d = export(fixture(tmp_path))
    src = tmp_path / "audit.json"
    src.write_text(json.dumps(d))
    subprocess.run([sys.executable, str(ROOT / "scripts/analyse_audit.py"), str(src), str(tmp_path / "r.md"),
                    "--mode", "simulation"], capture_output=True, text=True, timeout=60, check=True)
    r = json.loads((tmp_path / "r.json").read_text())
    lines = {x["marche"]: x for x in r["positions_detail"]}
    assert lines["AAA-EUR"]["raison_vente"] == "sortie de récupération"
    assert lines["CCC-EUR"]["raison_vente"] == "ordre stop exécuté"
    assert lines["BBB-EUR"]["raison_vente"] == "non documentée"
    assert lines["EEE-EUR"]["preuve_raison_vente"] == "intention de vente non confirmée"
    assert lines["FFF-EUR"]["raison_vente"] == "sortie au marché (sous-motif non documenté)"
    assert sum(x["net"] for x in lines.values()) == -5.2
    assert "motif voisin non authentifié" not in json.dumps(r)
