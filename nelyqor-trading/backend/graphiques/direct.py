"""Version 2026.12 — graphiques en VÉRITABLE temps réel (service « graphiques », isolé du moteur).

Le service s'abonne au WebSocket PUBLIC de Bitvavo (aucune clé) :
- canal ``ticker`` pour TOUS les marchés EUR : meilleur prix acheteur / vendeur et dernier prix, à chaque changement ;
- canal ``candles`` (1 min, 5 min, 15 min, 1 h, 4 h, 1 j) pour les marchés CONSULTÉS dans l'application (demande
  déposée par l'API à l'ouverture d'un graphique, valable 15 min) et les plus échangés : la bougie EN FORMATION et les
  dernières bougies clôturées, telles que Bitvavo les publie (aucune bougie reconstituée).

Il écrit, au plus une fois par seconde et par marché, ``<racine>/<marché>/direct.json`` (écriture atomique), que
l'API relit en LECTURE SEULE et pousse vers l'application par WebSocket. Le moteur ne lit jamais ces fichiers.

PATCH 18 (courbes) — pour les marchés CONSULTÉS uniquement (au plus 20) :
- canal ``trades`` : chaque transaction publique (prix, quantité, heure exacte), conservée 20 min dans
  ``transactions.json`` ; à l'abonnement, les 1000 dernières transactions sont rattrapées par l'API REST publique
  (dédoublonnées par identifiant). ``couverture_ms`` = instant à partir duquel la liste est COMPLÈTE : avant, aucune
  transaction n'est supposée (la courbe utilise alors les bougies 1 min réelles) ;
- bougies 1 min et 5 min des dernières 24 h (``recentes.json``) : rattrapage REST puis bougies clôturées reçues en
  direct. Rien n'est interpolé : entre deux transactions, le prix est celui de la dernière transaction.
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
TRANSACTIONS_DUREE_MS = 20 * 60_000   # fenêtre conservée (la plus longue période tracée en transactions : 15 min)
TRANSACTIONS_MAX = 6000               # borne mémoire / disque par marché
MAX_MARCHES_TRANSACTIONS = 20         # marchés suivis transaction par transaction (consultés récemment)
RECENTES = {"1m": 1440, "5m": 300}    # 24 h de bougies 1 min et 5 min (+ marge : début de la période couvert)


def _transaction(r: Any) -> list[Any] | None:
    """Transaction publique Bitvavo (WebSocket ``trade`` ou REST ``/trades``) -> [ts, prix, quantité, id]."""
    try:
        t, px, q = int(r["timestamp"]), float(r["price"]), float(r["amount"])
    except (TypeError, ValueError, KeyError):
        return None
    if t <= 0 or px <= 0 or q <= 0:
        return None
    return [t, px, q, str(r.get("id") or f"{t}:{px}:{q}")]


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
        # PATCH 18 : transactions et bougies récentes des marchés consultés
        self.transactions: dict[str, list[list[Any]]] = {}
        self.couverture: dict[str, int | None] = {}
        self.recentes: dict[str, dict[str, list[list[float]]]] = {}
        self.sales_tx: set[str] = set()
        self.sales_rec: set[str] = set()
        self.essais_rattrapage: dict[str, int] = {}   # PATCH 30 : dernier essai de rattrapage des bougies récentes

    def a_rattraper(self, now_ms: int, delai_ms: int = 120_000) -> list[str]:
        """PATCH 30 — marchés suivis dont les bougies 5 min récentes ne couvrent pas 24 h (rattrapage jamais fait ou en
        échec) : nouvel essai au plus toutes les ``delai_ms``. Avant, un rattrapage en échec n'était jamais retenté et
        la courbe 24 h restait réduite aux dernières bougies du flux (ligne droite)."""
        out = []
        for m in sorted(self.transactions):
            serie = self.recentes.get(m, {}).get("5m") or []
            couvert = bool(serie) and int(serie[0][0]) <= now_ms - 86_400_000 + DUREES_MS["5m"]
            if not couvert and now_ms - self.essais_rattrapage.get(m, -10**15) >= delai_ms:
                self.essais_rattrapage[m] = now_ms
                out.append(m)
        return out

    # ------------------------------------------------------------ transactions (PATCH 18)
    def suivre_transactions(self, m: str) -> None:
        """Début du suivi (abonnement envoyé) : la liste n'est complète qu'à partir de maintenant, ou du rattrapage."""
        self.transactions[m] = []
        self.couverture[m] = self.horloge()
        self.recentes.setdefault(m, {})
        self.sales_tx.add(m)

    def arreter_transactions(self, m: str) -> None:
        self.transactions.pop(m, None)
        self.couverture.pop(m, None)
        self.sales_tx.add(m)                            # fichier réécrit « non suivi » : l'API ne s'y fie plus

    def _ajouter_tx(self, m: str, rows: list[list[Any]]) -> None:
        liste = self.transactions.get(m)
        if liste is None:
            return
        vus = {x[3] for x in liste}
        neuves = [x for x in rows if x[3] not in vus]
        if not neuves:
            return
        liste.extend(neuves)
        liste.sort(key=lambda x: x[0])
        self._elaguer(m)
        self.sales_tx.add(m)

    def _elaguer(self, m: str) -> None:
        liste = self.transactions[m]
        seuil = self.horloge() - TRANSACTIONS_DUREE_MS
        i = 0
        while i < len(liste) - 1 and liste[i + 1][0] <= seuil:   # garde la dernière AVANT le seuil (prix de départ)
            i += 1
        i = max(i, len(liste) - TRANSACTIONS_MAX)
        if i > 0:
            del liste[:i]
            c = self.couverture.get(m)
            self.couverture[m] = max(c or 0, int(liste[0][0]))   # plus rien n'est connu avant la première gardée

    def rattraper(self, m: str, trades: list[Any], bougies: dict[str, list[Any]]) -> None:
        """Rattrapage REST après l'abonnement : 1000 dernières transactions + bougies 1 min / 5 min des 24 h."""
        if m in self.transactions:
            rows = [x for x in (_transaction(r) for r in trades or []) if x is not None]
            self.rejetes += len(trades or []) - len(rows)
            liste = self.transactions[m]
            if rows:
                if liste and max(r[0] for r in rows) < liste[0][0]:
                    pass                                  # aucun recouvrement : trou possible, rattrapage ignoré
                else:
                    self._ajouter_tx(m, rows)
                    self.couverture[m] = min(int(self.couverture[m] or rows[0][0]), min(int(r[0]) for r in rows))
                    self._elaguer(m)
            self.sales_tx.add(m)
        now = self.horloge()
        for iv, n in RECENTES.items():
            serie = self.recentes.setdefault(m, {}).setdefault(iv, [])
            par_ts = {int(b[0]): b for b in serie}
            for r in bougies.get(iv) or []:
                b = _bougie(r)
                if b is None or int(b[0]) % DUREES_MS[iv]:
                    self.rejetes += 1
                    continue
                if int(b[0]) + DUREES_MS[iv] <= now:      # clôturées uniquement
                    par_ts[int(b[0])] = b
            serie[:] = [par_ts[t] for t in sorted(par_ts)][-n:]
        self.sales_rec.add(m)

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
        elif ev == "trade":
            x = _transaction(msg)
            if x is None:
                self.rejetes += 1
                return
            self._ajouter_tx(m, [x])
            p = self.prix.setdefault(m, {})
            if x[0] >= int(p.get("tx_ms") or 0):
                p["tx_ms"], p["tx_prix"] = x[0], x[1]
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
                    if serie and iv in RECENTES and m in self.recentes:   # la précédente est désormais clôturée
                        rec = self.recentes[m].setdefault(iv, [])
                        if not rec or int(serie[-1][0]) > int(rec[-1][0]):
                            rec.append(serie[-1])
                            del rec[:-RECENTES[iv]]
                            self.sales_rec.add(m)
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
        for m in sorted(self.sales_tx):
            suivi = m in self.transactions
            _ecrire_atomique(self.racine / m / "transactions.json", {
                "marche": m, "suivi": suivi, "couverture_ms": self.couverture.get(m),
                "transactions": [x[:3] for x in self.transactions.get(m, [])], "ecrit_ms": self.horloge(),
                "source": "WebSocket public Bitvavo, canal trades (+ rattrapage REST GET /{marché}/trades)"})
            n += 1
        self.sales_tx.clear()
        for m in sorted(self.sales_rec):
            _ecrire_atomique(self.racine / m / "recentes.json", {
                "marche": m, **{iv: self.recentes.get(m, {}).get(iv, []) for iv in RECENTES},
                "ecrit_ms": self.horloge()})
            n += 1
        self.sales_rec.clear()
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
        self.transactions: set[str] = set()

    def transactions_a_changer(self, demandes: list[str]) -> tuple[list[str], list[str]]:
        """PATCH 18 — canal trades : seulement les marchés CONSULTÉS (borné) ; désabonnement à l'expiration."""
        voulus = set(demandes[:MAX_MARCHES_TRANSACTIONS])
        ajout = sorted(voulus - self.transactions)
        retrait = sorted(self.transactions - voulus)
        self.transactions = voulus
        return ajout, retrait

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
    rattrapages: set[asyncio.Task[None]] = set()   # PATCH 18 : rattrapages REST en cours (annulés à la coupure)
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
            for m in list(d.transactions):            # reconnexion : transactions manquées pendant la coupure
                d.arreter_transactions(m)
            async with websockets.connect(url, ping_interval=20, ping_timeout=10, max_queue=4096) as ws:
                for i in range(0, len(tous), 100):
                    await ws.send(json.dumps({"action": "subscribe",
                                              "channels": [{"name": "ticker", "markets": tous[i:i + 100]}]}))

                async def abonner(ab: Abonnements = ab) -> None:
                    dem = demandes_recentes(dossier_demandes, int(time.time() * 1000))
                    neufs = ab.nouveaux(dem)
                    if neufs:
                        await ws.send(json.dumps({"action": "subscribe", "channels": [
                            {"name": "candles", "interval": list(INTERVALLES), "markets": neufs}]}))
                    ajout, retrait = ab.transactions_a_changer(dem)
                    if retrait:
                        await ws.send(json.dumps({"action": "unsubscribe",
                                                  "channels": [{"name": "trades", "markets": retrait}]}))
                        for m in retrait:
                            d.arreter_transactions(m)
                    if ajout:
                        for m in ajout:
                            d.suivre_transactions(m)
                        await ws.send(json.dumps({"action": "subscribe",
                                                  "channels": [{"name": "trades", "markets": ajout}]}))
                        for m in ajout:                   # rattrapage APRÈS l'abonnement : recouvrement garanti
                            d.essais_rattrapage[m] = int(time.time() * 1000)
                            rattrapages.add(asyncio.create_task(rattraper(m)))
                    for m in d.a_rattraper(int(time.time() * 1000)):   # PATCH 30 : rattrapage en échec retenté
                        if m not in ajout:
                            rattrapages.add(asyncio.create_task(rattraper(m)))

                async def rattraper(m: str) -> None:
                    try:
                        # PATCH 30 : transactions et bougies rattrapées indépendamment (l'échec de l'une ne prive
                        # plus la courbe 24 h de ses bougies 5 min)
                        try:
                            tr = await rest.public_trades(m, limit=1000)
                        except Exception:  # noqa: BLE001
                            tr = []
                        bg = {iv: await rest.candles(m, iv, limit=n) for iv, n in RECENTES.items()}
                        d.rattraper(m, tr, bg)
                    except Exception as e:  # noqa: BLE001 — la liste reste complète depuis l'abonnement
                        log.warning("graphiques en direct : rattrapage en échec",
                                    extra={"data": {"market": m, "err": type(e).__name__}})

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
                    for r in rattrapages:
                        r.cancel()
                    rattrapages.clear()
        except Exception as e:  # noqa: BLE001 — reconnexion sur toute erreur
            log.warning("graphiques en direct : WebSocket coupé", extra={"data": {"err": type(e).__name__}})
        await asyncio.sleep(attente)
        attente = min(60.0, attente * 2)
