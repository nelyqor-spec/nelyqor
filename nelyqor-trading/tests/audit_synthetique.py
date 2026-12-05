"""Export d'audit SYNTHÉTIQUE (tests de scripts/analyse_audit.py) : chiffres connus à l'avance."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

H = 3_600_000
T0 = 1_764_000_000_000


def ecrire(chemin: Path) -> Path:
    fills = []

    def f(i: int, ts: int, mk: str, side: str, a: float, p: float, fee: float) -> None:
        fills.append({"id": f"f{i}", "intent_id": f"i{i}", "exchange_order_id": None, "ts": ts, "market": mk, "side": side,
                      "amount": str(a), "price": str(p), "fee_eur": str(fee), "mode": "simulation"})

    f(1, T0, "ETH-EUR", "buy", 0.01, 2000, 0.05)
    f(2, T0 + 2 * H, "ETH-EUR", "sell", 0.01, 1995, 0.05)          # perdante : −0,05 brut, −0,15 net
    f(3, T0 + 3 * H, "ETH-EUR", "buy", 0.01, 2010, 0.05)           # rachat 1 h après la vente
    f(4, T0 + 4 * H, "ETH-EUR", "sell", 0.01, 2050, 0.05)          # gagnante : +0,40 brut, +0,30 net
    f(5, T0 + 4 * H + 60_000, "SOL-EUR", "buy", 1, 100, 0.25)
    f(6, T0 + 4 * H + 90_000, "SOL-EUR", "buy", 1, 100, 0.25)      # second ordre d'achat 30 s après
    candles = [{"market": "ETH-EUR", "interval": "1h", "ts": T0 + k * H, "open": "2000", "high": "2060", "low": "1980",
                "close": "2000", "volume": "1"} for k in range(-10, 40)]
    d = {"format": "nelyqor-audit-1", "fills": fills, "candles": candles,
         "intents": [{"id": f"i{i}", "ts": T0, "mode": "simulation", "market": "ETH-EUR", "side": "buy",
                      "order_type": "market", "strategy": "momentum", "status": "filled"} for i in range(1, 7)],
         "equity_snapshots": [{"ts": T0, "mode": "simulation", "equity_eur": "500", "cash_eur": "500", "positions_eur": "0"}],
         "apprentissage": [{"id": "a1", "source": "adaptatif", "cle": "rebond|lateral", "marche": "ETH-EUR", "ts": T0,
                            "resultat": -0.004, "details": "{}"}],
         "kv": {"engine_heartbeat": {"v": {"mode": "simulation"}},
                "haute_frequence": {"v": {"adaptatif": {
                    "marches": {"ETH-EUR": {"statut": "analysé", "raisons": ["cfg", "espérance nette insuffisante face aux coûts"]}},
                    "portefeuilles": {"500": {"especes": 500, "positions": {}}}}}}}}
    chemin.write_bytes(gzip.compress(json.dumps(d).encode()))
    return chemin
