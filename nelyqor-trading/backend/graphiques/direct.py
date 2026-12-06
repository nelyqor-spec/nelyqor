"""Version 2026.12 — graphiques en VÉRITABLE temps réel (service « graphiques », isolé du moteur).

Le service s'abonne au WebSocket PUBLIC de Bitvavo (aucune clé) :
- canal ``ticker`` pour TOUS les marchés EUR : meilleur prix acheteur / vendeur et dernier prix, à chaque changement ;
- canal ``candles`` (1 min, 5 min, 15 min, 1 h, 4 h, 1 j) pour les marchés CONSULTÉS dans l'application (demande
  déposée par l'API à l'ouverture d'un graphique, valable 15 min) et les plus échangés : la bougie EN FORMATION et les
  dernières bougies clôturées, telles que Bitvavo les publie (aucune bougie reconstituée).

Il écrit, au plus une fois par seconde et par marché, ``<racine>/<marché>/direct.json`` (écriture atomique), que
l'API relit en LECTURE SEULE et pousse vers l'application par WebSocket. Le moteur ne lit jamais ces fichiers.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from ..core.logging import get_logger
from .magasin import MARCHE_RE, _ecrire_atomique

log = get_logger("graphiques.direct")
INTERVALLES = ("1m", "5m", "15m", "1h", "4h", "1d")
DUREES_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
GARDER = 5                       # bougies conservées par intervalle (la bougie en formation + 4 clôturées)
DEMANDE_VALIDE_MS = 15 * 60_000  # un graphique consulté reste en direct 15 min après la dernière ouverture
MAX_BOUGIES_MARCHES = 60         # borne du nombre de marchés abonnés aux bougies
SOURCE = "WebSocket public Bitvavo (canaux ticker et candles, aucune clé)"


def _bougie(r: Any) -> list[float] | None:
    try:
        b = [int(r[0]), *(float(x) for x in r[1:6])]
    except (TypeError, ValueError, IndexError):
        return None
    _, o, h, lo, c, v = b
    if min(o, h, lo, c) <= 0 or v < 0 or h < max(o, c) or lo > min(o, c):
        return None                                   # incohérente : rejetée, jamais corrigée
    return b


class Direct:
    """État en mémoire + écriture throttlée. Toute la logique est synchrone et testable sans réseau."""

    def __init__(self, racine: str | Path, horloge: Any = None) -> None:
        self.racine = Path(racine)
        self.horloge = horloge or (lambda: int(time.time() * 1000))
        self.prix: dict[str, dict[str, Any]] = {}
        self.bougies: dict[str, dict[str, list[list[float]]]] = {}
        self.sales: set[str] = set()
        self.messages = 0
        self.rejetes = 0
        self.ecritures = 0

    # ------------------------------------------------------------ réception
    def recevoir(self, msg: dict[str, Any]) -> None:
        ev, m = msg.get("event"), msg.get("market")
        if not isinstance(m, str) or not MARCHE_RE.match(m):
            return
        now = self.horloge()
        if ev == "ticker":
            p = self.prix.setdefault(m, {})
            for cle, champ in (("bid", "bestBid"), ("ask", "bestAsk"), ("dernier", "lastPrice")):
                if champ in msg:
                    try:
                        v = float(msg[champ])
                    except (TypeError, ValueError):
                        continue
                    if v > 0:
                        p[cle] = v
            if p.get("bid") and p.get("ask") and p["ask"] < p["bid"]:
                self.prix.pop(m, None)                  # carnet croisé : prix refusé
                self.rejetes += 1
                return
            p["recu_ms"] = now
        elif ev == "candle":
            iv = msg.get("interval")
            if iv not in DUREES_MS:
                return
            serie = self.bougies.setdefault(m, {}).setdefault(iv, [])
            for r in msg.get("candle") or []:
                b = _bougie(r)
                if b is None or int(b[0]) % DUREES_MS[iv]:
                    self.rejetes += 1
                    continue
                if serie and int(serie[-1][0]) == int(b[0]):
                    serie[-1] = b                       # bougie en formation mise à jour
                elif not serie or int(b[0]) > int(serie[-1][0]):
                    serie.append(b)
                del serie[:-GARDER]
            self.prix.setdefault(m, {})["bougie_ms"] = now
        else:
            return
        self.messages += 1
        self.sales.add(m)

    # ------------------------------------------------------------ écriture (≤ 1 fois par seconde et par marché)
    def ecrire(self) -> int:
        n = 0
        for m in sorted(self.sales):
            p = self.prix.get(m, {})
            _ecrire_atomique(self.racine / m / "direct.json", {
                "marche": m, "prix": {k: p.get(k) for k in ("bid", "ask", "dernier")},
                "prix_ms": p.get("recu_ms"), "bougies_ms": p.get("bougie_ms"),
                "bougies": self.bougies.get(m, {}), "source": SOURCE, "ecrit_ms": self.horloge()})
            n += 1
        self.sales.clear()
        self.ecritures += n
        return n


def demandes_recentes(dossier: Path, now_ms: int) -> list[str]:
    """Marchés dont un graphique a été ouvert récemment (fichiers déposés par l'API ; lecture seule ici)."""
    if not dossier.exists():
        return []
    out = []
    for p in dossier.iterdir():
        try:
            if MARCHE_RE.match(p.name) and now_ms - p.stat().st_mtime * 1000 <= DEMANDE_VALIDE_MS:
                out.append(p.name)
        except OSError:
            continue
    return sorted(out)


def lire(racine: str | Path, marche: str) -> dict[str, Any] | None:
    """Lecture par l'API (lecture seule). None si aucun flux en direct n'a encore été écrit pour ce marché."""
    if not MARCHE_RE.match(marche):
        raise ValueError("marché invalide")
    p = Path(racine) / marche / "direct.json"
    try:
        return dict(json.loads(p.read_text()))
    except (OSError, ValueError):
        return None


def message_client(d: dict[str, Any] | None, unite: str, now_ms: int) -> dict[str, Any]:
    """Message poussé à l'application : prix en direct, bougies de l'unité affichée, âges mesurés (jamais inventés)."""
    if d is None:
        return {"type": "direct", "disponible": False, "note": "flux en direct pas encore reçu pour ce marché"}
    prix = d.get("prix") or {}
    pm, bm = d.get("prix_ms"), d.get("bougies_ms")
    return {"type": "direct", "disponible": True, "marche": d.get("marche"), "unite": unite,
            "prix": prix.get("dernier") or prix.get("bid"), "bid": prix.get("bid"), "ask": prix.get("ask"),
            "prix_ms": pm, "age_prix_ms": None if pm is None else max(0, now_ms - int(pm)),
            "bougies": (d.get("bougies") or {}).get(unite, []), "bougies_ms": bm,
            "age_bougies_ms": None if bm is None else max(0, now_ms - int(bm)), "source": d.get("source")}


class Abonnements:
    """Ensemble des marchés abonnés aux bougies : consultés récemment d'abord, puis les plus échangés (borné)."""

    def __init__(self, liquides: list[str], n_liquides: int = 20) -> None:
        self.liquides = liquides[:n_liquides]
        self.actifs: set[str] = set()

    def nouveaux(self, demandes: list[str]) -> list[str]:
        voulus = list(dict.fromkeys(demandes + self.liquides))
        neufs = [m for m in voulus if m not in self.actifs][:max(0, MAX_BOUGIES_MARCHES - len(self.actifs))]
        self.actifs.update(neufs)
        return neufs


async def executer(url: str, rest: Any, racine: str | Path, dossier_demandes: Path,
                   arret: asyncio.Event | None = None) -> None:  # pragma: no cover - réseau réel
    """Boucle de production : connexion, abonnements (ticker de tous les marchés EUR, bougies des marchés consultés
    et liquides), réabonnement après coupure, écriture ≤ 1 fois par seconde et par marché."""
    import websockets

    d = Direct(racine)
    arret = arret or asyncio.Event()
    attente = 1.0
    while not arret.is_set():
        try:
            infos = [x for x in await rest.markets() if x.get("quote") == "EUR" and x.get("status") == "trading"
                     and MARCHE_RE.match(x.get("market", ""))]
            tous = [x["market"] for x in infos]
            try:
                vols = {t["market"]: float(t.get("volumeQuote") or 0) for t in await rest.ticker_24h()}
            except Exception:  # noqa: BLE001
                vols = {}
            ab = Abonnements(sorted(tous, key=lambda m: -vols.get(m, 0.0)))
            async with websockets.connect(url, ping_interval=20, ping_timeout=10, max_queue=4096) as ws:
                for i in range(0, len(tous), 100):
                    await ws.send(json.dumps({"action": "subscribe",
                                              "channels": [{"name": "ticker", "markets": tous[i:i + 100]}]}))

                async def abonner(ab: Abonnements = ab) -> None:
                    neufs = ab.nouveaux(demandes_recentes(dossier_demandes, int(time.time() * 1000)))
                    if neufs:
                        await ws.send(json.dumps({"action": "subscribe", "channels": [
                            {"name": "candles", "interval": list(INTERVALLES), "markets": neufs}]}))

                await abonner()
                attente = 1.0

                async def ecrivain() -> None:
                    while True:
                        await asyncio.sleep(1.0)
                        d.ecrire()
                        await abonner()

                tache = asyncio.create_task(ecrivain())
                try:
                    async for brut in ws:
                        try:
                            d.recevoir(json.loads(brut))
                        except ValueError:
                            d.rejetes += 1
                finally:
                    tache.cancel()
        except Exception as e:  # noqa: BLE001 — reconnexion sur toute erreur
            log.warning("graphiques en direct : WebSocket coupé", extra={"data": {"err": type(e).__name__}})
        await asyncio.sleep(attente)
        attente = min(60.0, attente * 2)
