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
    for k in ("passkeys", "used_command_nonces", "profil_strategie", "push_token_x"):
        db.kv_set(k, {"x": k})
    db.close()
    avant = (tmp_path / "e.db").read_bytes()
    r = subprocess.run([sys.executable, "-", ], input=(ROOT / "scripts/export_audit.py").read_bytes(), capture_output=True,
                       env={**os.environ, "NELYQOR_DB_PATH": str(tmp_path / "e.db")}, timeout=60)
    assert r.returncode == 0, r.stderr
    d = json.loads(gzip.decompress(r.stdout))
    texte = json.dumps(d)
    assert d["fills"][0]["id"] == "f1" and "profil_strategie" in d["kv"]
    for interdit in ("passkeys", "used_command_nonces", "push_token_x", "203.0.113.9", "control_commands", '"signature"'):
        assert interdit not in texte, interdit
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
    assert p["net_total"] == 0.15 and p["profit_factor"] == 2.0
    i = a["indices"]
    assert i["achats_doublons_moins_2min"] == 1 and i["rachats_moins_de_6h"] == 1 and i["gain_latent_rendu_puis_perte"] == 1
    assert "espérance nette insuffisante" in (tmp_path / "r.md").read_text()
