#!/usr/bin/env python3
"""FAUX Bitvavo PUBLIC pour la vérification de déploiement (scripts/deploy_check.sh) — données SYNTHÉTIQUES.

Aucun point d'accès privé : pas de clé, pas d'ordre, pas de solde. Sert /v2/time, /v2/markets, /v2/ticker/book,
/v2/ticker/24h, /v2/{marché}/candles et /v2/{marché}/book, comme le Bitvavo public, pour que le moteur tourne en SIMULATION dans
une pile Docker isolée d'internet. Pilotage du test (réseau interne de la pile uniquement) :
    POST /control/mode/<normal|stale|error|hang|ratelimit|incoherent|fige>
    (fige : carnets strictement identiques à chaque lecture, comme un cache figé ; normal : la taille au meilleur
    prix évolue chaque seconde, comme sur un vrai marché)
      normal : réponses fraîches ; stale : carnet horodaté 1 h dans le passé (données PÉRIMÉES) ;
      error  : HTTP 503 ; hang : aucune réponse (délai d'attente du client) ;
      ratelimit  : HTTP 429 (errorCode 105, limite de requêtes) — phase 7 ;
      incoherent : données INCOHÉRENTES (carnet croisé, prix nul/négatif/NaN, horodatage futur, volumes
                   absurdes, bougies désordonnées et dupliquées) — phase 7.
    GET  /control/stats  : compteurs de requêtes par chemin.
    POST /ntfy/<sujet>   : FAUX serveur ntfy (phase 7) : enregistre l'alerte (titre, corps) ;
    GET  /control/alerts : alertes reçues.
Usage : python scripts/deploy_fake_bitvavo.py [port]
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# monté en lecture seule dans le conteneur de test (non livré dans l'image de production) : code dans /app
sys.path.insert(0, "/app" if Path("/app/backend").is_dir() else str(Path(__file__).resolve().parents[1]))

from backend.research.synthetic import synthetic_candles  # noqa: E402

MARKET = {"status": "trading", "quote": "EUR", "pricePrecision": 5, "minOrderInBaseAsset": "0.0001",
          "minOrderInQuoteAsset": "5", "maxOrderInQuoteAsset": "1000000", "quantityDecimals": 8,
          "notionalDecimals": 2, "orderTypes": ["market", "limit", "stopLoss", "stopLossLimit"]}
MARKETS = [{**MARKET, "market": f"{b}-EUR", "base": b} for b in ("BTC", "ETH", "SOL")]
N = 600
_START = int(time.time() * 1000) // 3_600_000 * 3_600_000 - (N - 1) * 3_600_000
DF = {m["market"]: synthetic_candles(N, 3 + k, start_ms=_START, p0=[50000.0, 3000.0, 150.0][k])
      for k, m in enumerate(MARKETS)}
STATE: dict[str, Any] = {"mode": "normal", "stats": {}, "alerts": []}
INCOHERENT_BOOK = [("NaN", "NaN"), ("-5", "-4"), ("0", "0")]  # carnets incohérents, en plus d'un carnet croisé
LOCK = threading.Lock()


def _px(m: str) -> float:
    return float(DF[m]["close"].iloc[-1])


class H(BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:  # journal discret
        pass

    def _send(self, code: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/ntfy/"):
            n = min(int(self.headers.get("Content-Length") or 0), 65536)
            body = self.rfile.read(n).decode("utf-8", "replace")
            with LOCK:
                STATE["alerts"].append({"ts": int(time.time() * 1000), "topic": self.path.split("/", 2)[2],
                                        "title": self.headers.get("Title", ""), "body": body})
            return self._send(200, {"ok": True})
        if self.path.startswith("/control/mode/"):
            mode = self.path.rsplit("/", 1)[1]
            if mode in ("normal", "stale", "error", "hang", "ratelimit", "incoherent", "fige"):
                STATE["mode"] = mode
                return self._send(200, {"mode": mode})
        self._send(404, {"error": "inconnu"})

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        with LOCK:
            STATE["stats"][path] = STATE["stats"].get(path, 0) + 1
        if path == "/control/stats":
            return self._send(200, {"mode": STATE["mode"], "stats": STATE["stats"]})
        if path == "/control/alerts":
            return self._send(200, STATE["alerts"])
        if path == "/health":
            return self._send(200, {"ok": True})
        mode = STATE["mode"]
        if mode == "hang":
            time.sleep(120)
            return None
        if mode == "error":
            return self._send(503, {"error": "indisponible (simulé)"})
        if mode == "ratelimit":
            return self._send(429, {"errorCode": 105, "error": "limite de requêtes dépassée (simulé)"})
        if mode == "incoherent":
            return self._incoherent(path)
        now = int(time.time() * 1000)
        ts = now - 3_600_000 if mode == "stale" else now
        if path == "/v2/time":
            return self._send(200, {"time": now})
        if path == "/v2/markets":
            return self._send(200, MARKETS)
        if path == "/v2/ticker/book":
            size = "2" if mode == "fige" else str(1 + (now // 1000) % 97)  # un vrai carnet change sans cesse
            return self._send(200, [{"market": m["market"], "bid": f"{_px(m['market']) * 0.9999:.2f}", "bidSize": size,
                                     "ask": f"{_px(m['market']) * 1.0001:.2f}", "askSize": "2", "timestamp": ts}
                                    for m in MARKETS])
        if path == "/v2/ticker/24h":
            return self._send(200, [{"market": m["market"], "last": f"{_px(m['market']):.2f}", "volumeQuote": "5000000",
                                     "timestamp": ts} for m in MARKETS])
        parts = path.split("/")
        if len(parts) == 4 and parts[3] == "book" and parts[2] in DF:   # PATCH 16 : carnet (moteur d'essai)
            p = _px(parts[2])
            lv = [(f"{p * (1 - 0.0002 * (i + 1)):.2f}", f"{p * (1 + 0.0002 * (i + 1)):.2f}") for i in range(25)]
            return self._send(200, {"market": parts[2], "nonce": now, "timestamp": ts,
                                    "bids": [[b, f"{1000 / p:.8f}"] for b, _ in lv],
                                    "asks": [[a, f"{1000 / p:.8f}"] for _, a in lv]})
        if len(parts) == 4 and parts[3] == "candles" and parts[2] in DF:
            d = DF[parts[2]]
            return self._send(200, [[int(t), f"{r.open:.2f}", f"{r.high:.2f}", f"{r.low:.2f}", f"{r.close:.2f}",
                                     f"{r.volume:.4f}"] for t, r in d.iloc[::-1].iterrows()])
        self._send(404, {"errorCode": 110, "error": "point d'accès non servi par le faux Bitvavo"})


    def _incoherent(self, path: str) -> None:
        now = int(time.time() * 1000)
        if path == "/v2/time":
            return self._send(200, {"time": now})
        if path == "/v2/markets":
            return self._send(200, MARKETS)
        if path == "/v2/ticker/book":
            out = []
            for k, m in enumerate(MARKETS):
                p = _px(m["market"])
                if k == 0:  # carnet CROISÉ (meilleure offre d'achat > meilleure offre de vente), daté du futur
                    out.append({"market": m["market"], "bid": f"{p * 1.05:.2f}", "bidSize": "2", "ask": f"{p:.2f}",
                                "askSize": "2", "timestamp": now + 3_600_000})
                else:
                    bid, ask = INCOHERENT_BOOK[k % len(INCOHERENT_BOOK)]
                    out.append({"market": m["market"], "bid": bid, "bidSize": "-1", "ask": ask, "askSize": "abc",
                                "timestamp": "pas-une-date"})
            return self._send(200, out)
        if path == "/v2/ticker/24h":
            return self._send(200, [{"market": m["market"], "last": "-1", "volumeQuote": "1e400", "timestamp": now}
                                    for m in MARKETS])
        parts = path.split("/")
        if len(parts) == 4 and parts[3] == "candles" and parts[2] in DF:
            d = DF[parts[2]].iloc[-50:]
            rows = [[int(t), f"{r.open:.2f}", f"{r.low:.2f}", f"{r.high:.2f}", f"{-r.close:.2f}", "-1"]  # haut < bas
                    for t, r in d.iterrows()]
            return self._send(200, rows + rows[:5])  # ordre croissant (Bitvavo : décroissant) ET doublons
        return self._send(404, {"errorCode": 110, "error": "point d'accès non servi par le faux Bitvavo"})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    print(f"faux Bitvavo public (synthétique) sur :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()  # noqa: S104 — réseau interne de la pile de test
