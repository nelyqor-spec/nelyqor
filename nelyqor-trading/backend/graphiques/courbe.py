"""PATCH 18 — courbes de prix (affichage uniquement) : une période, une résolution adaptée, des points RÉELS.

Lecture seule des fichiers du service « graphiques » (magasin long, ``recentes.json``, ``transactions.json``,
``direct.json``). Le moteur de trading n'est ni lu ni modifié : ses bougies OHLC internes restent inchangées.

Règles (aucune donnée inventée) :
- une bougie clôturée donne UN point : son cours de clôture, à son heure de clôture ;
- une transaction donne UN point : son prix, à son heure exacte (tracé en escalier : entre deux transactions, le
  prix est celui de la dernière, aucun mouvement intermédiaire n'est dessiné) ;
- le prolongement (« queue ») est le dernier prix échangé publié par Bitvavo (ticker), à son heure de réception ;
- la référence (ligne pointillée) est le prix au DÉBUT de la période : le dernier point connu à cet instant ;
- un trou dans les données reste un trou : la réponse donne la plage réellement couverte.
"""
from __future__ import annotations

import json
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from .magasin import MARCHE_RE, UNITES_MS

J = 86_400_000
# période -> (durée en ms, ou None = tout l'historique ; résolution)
PERIODES: dict[str, tuple[int | None, str]] = {
    "1m": (60_000, "transactions"), "5m": (300_000, "transactions"), "15m": (900_000, "transactions"),
    "1h": (3_600_000, "1m"), "4h": (14_400_000, "1m"), "24h": (J, "5m"), "7j": (7 * J, "15m"),
    "30j": (30 * J, "1h"), "90j": (90 * J, "4h"), "1a": (365 * J, "1d"), "tout": (None, "1d"),
}
PAS_MS = {"1m": 60_000, "5m": 300_000, **UNITES_MS}
LIBELLES = {"transactions": "chaque transaction", "1m": "bougies 1 min", "5m": "bougies 5 min",
            "15m": "bougies 15 min", "1h": "bougies 1 h", "4h": "bougies 4 h", "1d": "bougies 1 jour"}
MAX_POINTS_TRANSACTIONS = 5000

# Mémoire BORNÉE en octets (moins récemment utilisés évincés) : l'API est limitée à 300 Mo ; un fichier annuel de
# bougies 15 min pèse ~1,6 Mo sur disque (~3,5 Mo une fois lu). Budget : 6 Mo de fichiers (≈ 15 Mo en mémoire).
CACHE_OCTETS_MAX = 6_000_000
_CACHE_JSON: OrderedDict[str, tuple[tuple[int, int], Any]] = OrderedDict()
_cache_octets = [0]


def _json(p: Path) -> Any:
    """Lecture JSON mémorisée tant que le fichier ne change pas (plusieurs utilisateurs : une seule lecture)."""
    try:
        st = p.stat()
    except OSError:
        return None
    cle, k = (st.st_mtime_ns, st.st_size), str(p)
    c = _CACHE_JSON.get(k)
    if c and c[0] == cle:
        _CACHE_JSON.move_to_end(k)
        return c[1]
    try:
        v = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if c:
        _cache_octets[0] -= c[0][1]
        del _CACHE_JSON[k]
    if st.st_size <= CACHE_OCTETS_MAX // 2:
        _CACHE_JSON[k] = (cle, v)
        _cache_octets[0] += st.st_size
        while _cache_octets[0] > CACHE_OCTETS_MAX and _CACHE_JSON:
            _, (ancienne, _v) = _CACHE_JSON.popitem(last=False)
            _cache_octets[0] -= ancienne[1]
    return v


def _bougies_magasin(racine: Path, marche: str, unite: str, debut: int | None) -> list[list[float]]:
    d = racine / marche / unite
    if not d.exists():
        return []
    out: list[list[float]] = []
    for an in sorted((int(p.stem) for p in d.glob("*.json") if p.stem.isdigit()), reverse=True):
        bs = _json(d / f"{an}.json") or []
        out = bs + out
        if debut is not None and bs and bs[0][0] <= debut - PAS_MS[unite]:
            break
    return out


def construire(racine: str | Path, marche: str, periode: str, now_ms: int | None = None) -> dict[str, Any]:
    if not MARCHE_RE.match(marche) or periode not in PERIODES:
        raise ValueError("paramètre invalide")
    racine = Path(racine)
    now = now_ms or int(time.time() * 1000)
    duree, res = PERIODES[periode]
    debut = None if duree is None else now - duree
    direct = _json(racine / marche / "direct.json") or {}
    prix = direct.get("prix") or {}
    # 1) bougies de la résolution (ou 1 min pour la partie non couverte par les transactions)
    u = "1m" if res == "transactions" else res
    if u in ("1m", "5m"):
        fermees = list((_json(racine / marche / "recentes.json") or {}).get(u) or [])
    else:
        fermees = _bougies_magasin(racine, marche, u, debut)
    par_ts = {int(b[0]): b for b in fermees}
    for b in (direct.get("bougies") or {}).get(u) or []:          # bougies reçues en direct (même source)
        if int(b[0]) + PAS_MS[u] <= now:
            par_ts[int(b[0])] = b
    pts: list[list[float]] = [[int(t) + PAS_MS[u], float(par_ts[t][4])] for t in sorted(par_ts)]
    # PATCH 30 — défaut constaté (cas PORTAL-EUR, 24 h « en ligne droite ») : les bougies 1 min / 5 min récentes
    # n'existent que pour un marché CONSULTÉ et après un rattrapage REST réussi. Sans elles, la période ne contenait que
    # les ≤ 5 bougies du flux en direct et le dernier prix : une ligne presque droite sur 24 h, présentée comme
    # « bougies 5 min ». Repli : la partie NON couverte est complétée par les bougies RÉELLES plus longues du magasin
    # (15 min, sinon 1 h), clôturées, jamais interpolées ; la réponse le signale (« repli »).
    repli = None
    if u in ("1m", "5m") and debut is not None and (not pts or pts[0][0] > debut + PAS_MS[u]):
        limite = pts[0][0] - PAS_MS[u] if pts else now
        for u2 in ("15m", "1h"):
            longues = [b for b in _bougies_magasin(racine, marche, u2, debut) if int(b[0]) + PAS_MS[u2] <= limite]
            if longues:
                avant = [[int(b[0]) + PAS_MS[u2], float(b[4])] for b in longues]
                pts = avant + pts
                repli = {"unite": u2, "jusqu_ms": avant[-1][0], "libelle": LIBELLES[u2],
                         "note": f"début de période en {LIBELLES[u2]} (bougies {LIBELLES[u].split(' ', 1)[1]} récentes "
                                 "pas encore téléchargées) ; aucun point interpolé"}
                break
    # 2) transactions (périodes courtes) : remplacent les bougies là où la liste est COMPLÈTE
    tx_info = None
    if res == "transactions":
        tx = _json(racine / marche / "transactions.json") or {}
        couv = tx.get("couverture_ms")
        if tx.get("suivi") and couv is not None:
            liste = [[int(x[0]), float(x[1])] for x in tx.get("transactions") or []]
            liste = liste[-MAX_POINTS_TRANSACTIONS:]
            if liste:
                couv = max(int(couv), liste[0][0]) if len(liste) == MAX_POINTS_TRANSACTIONS else int(couv)
            pts = [p for p in pts if p[0] < couv] + [p for p in liste if p[0] >= couv]
            tx_info = {"couverture_ms": int(couv), "n": sum(1 for p in liste if debut is None or p[0] > debut)}
    # 3) dernier prix échangé (ticker) : le point le plus récent, à son heure de réception
    # (renvoyé À PART, « queue » : son heure est celle de RÉCEPTION, pas celle de l'échange ; l'application ne s'en
    # sert que pour prolonger la courbe, jamais pour ordonner les transactions reçues ensuite)
    dernier, dernier_ms = prix.get("dernier"), direct.get("prix_ms")
    queue = None
    if dernier and dernier_ms and int(dernier_ms) <= now + 5_000 and (not pts or int(dernier_ms) >= pts[-1][0]):
        queue = [int(dernier_ms), float(dernier)]
    if not pts and queue:
        pts = [queue]
    if not pts:
        return {"marche": marche, "periode": periode, "disponible": False, "points": [], "resolution": res,
                "note": "historique pas encore reçu : téléchargement prioritaire demandé au service des graphiques."}
    # 4) fenêtre : le prix au début de la période (dernier point connu à cet instant) puis les points de la période
    if debut is not None:
        avant = [p for p in pts if p[0] <= debut]
        dans = [p for p in pts if p[0] > debut]
        base_pt = [debut, avant[-1][1]] if avant else None
        pts = ([base_pt] if base_pt else []) + dans
    if not pts:
        return {"marche": marche, "periode": periode, "disponible": False, "points": [], "resolution": res,
                "note": "aucune donnée sur cette période."}
    base = pts[0][1]
    der = queue[1] if queue and queue[0] >= pts[-1][0] else pts[-1][1]
    debut_reel = pts[0][0]
    complet = debut is None or debut_reel <= debut
    # données en retard : la dernière donnée reçue est trop ancienne pour être le cours actuel (signalé, jamais masqué)
    derniere = queue[0] if queue else pts[-1][0]
    retard = now - int(derniere)
    seuil = max(5 * 60_000, 3 * PAS_MS[u])
    return {
        "marche": marche, "periode": periode, "disponible": True, "points": pts, "resolution": res,
        "resolution_libelle": LIBELLES[res], "trace": "escalier" if res == "transactions" else "ligne",
        "unite_direct": u, "pas_ms": PAS_MS[u], "duree_ms": duree,
        "debut_ms": debut if debut is not None else debut_reel, "fin_ms": now, "now_ms": now,
        "couverture_complete": complet, "debut_donnees_ms": debut_reel,
        "base": base, "dernier": der, "dernier_ms": queue[0] if queue else pts[-1][0], "queue": queue,
        "variation_eur": der - base, "variation_pct": (der / base - 1) * 100 if base else None,
        "transactions": tx_info, "prix_ms": dernier_ms, "repli": repli,
        "points_reels": len(pts),
        "en_retard": retard > seuil, "retard_ms": max(0, retard),
        "source": "Bitvavo (API publique et WebSocket public) — prix en euros, aucun point interpolé",
    }


def transactions_depuis(racine: str | Path, marche: str, depuis_ms: int) -> tuple[list[list[float]], int | None]:
    """Transactions postérieures à `depuis_ms` (flux en direct) et couverture ; ([], None) si non suivies."""
    tx = _json(Path(racine) / marche / "transactions.json") or {}
    if not tx.get("suivi"):
        return [], None
    return [[int(x[0]), float(x[1])] for x in tx.get("transactions") or [] if int(x[0]) > depuis_ms], \
        tx.get("couverture_ms")
