"""Notifications de TRANSACTIONS EXÉCUTÉES (achat, vente), en simulation comme en réel.

Principe (aucune influence sur la stratégie, les ordres, l'historique ou le capital) :
- la SEULE source est la table `fills` (exécutions réellement enregistrées). Une analyse, un signal ou un ordre non
  exécuté ne produit jamais de notification ;
- un ordre exécuté en plusieurs morceaux donne UNE notification, quand l'ordre est terminé (statut final) ;
- un curseur persistant (rowid du dernier fill traité, par mode) et une clé de déduplication par ordre empêchent tout
  doublon, y compris après un redémarrage. Au premier démarrage, le curseur est placé à la fin de l'historique :
  les transactions passées ne sont jamais renvoyées ;
- le résultat net d'une vente est celui de la comptabilité (coût moyen pondéré, frais d'achat ET de vente compris),
  obtenu par le même rejeu chronologique que le moteur (`Ledger`), sur une copie : rien n'est écrit ;
- toute erreur est journalisée et avalée : une notification ne bloque ni ne fait échouer le cycle du moteur.

Confidentialité (le contenu passe par le serveur ntfy) : uniquement la cryptomonnaie, le montant de la transaction
et le résultat net de la vente ; jamais le capital total, le solde, un identifiant d'ordre ou de compte.
`NELYQOR_NTFY_TRANSACTIONS` : `details` (défaut), `sans_montants` (type et cryptomonnaie seulement) ou `off`.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..accounting.ledger import ExternalFlow, Fill, Ledger
from ..core.logging import get_logger
from ..core.num import ZERO, D

log = get_logger("notify.transactions")

FINAL_STATES = {"filled", "canceled", "canceledAuction", "canceledSelfTradePrevention", "canceledIOC", "canceledFOK",
                "canceledMarketProtection", "canceledPostOnly", "expired", "rejected"}
CURSOR_KEY = "notif_transactions_curseur_{mode}"
SENT_KEY = "notif_transactions_envoyees_{mode}"  # ordres déjà notifiés (les 500 derniers)
MODES = ("simulation", "real")
# un ordre resté partiellement exécuté plus longtemps que ceci est notifié quand même (ce qui est exécuté)
PARTIAL_GRACE_MS = 6 * 3600 * 1000


@dataclass
class TradeNotice:
    key: str          # déduplication : un ordre = une notification
    mode: str
    side: str
    asset: str
    title: str
    body: str


def setting() -> str:
    v = os.environ.get("NELYQOR_NTFY_TRANSACTIONS", "details").strip().lower()
    return v if v in ("details", "sans_montants", "off") else "details"


def eur(x: Decimal) -> str:
    """1234.5 -> « 1 234,50 € » (format français, 2 décimales)."""
    q = x.quantize(Decimal("0.01"))
    sign = "-" if q < 0 else ""
    whole, frac = f"{abs(q):.2f}".split(".")
    groups: list[str] = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{sign}{' '.join(groups)},{frac} €"


def _signed(x: Decimal) -> str:
    return ("+" if x > 0 else "") + eur(x)


def _realized_by_fill(db: Any, mode: str, initial_eur: Decimal, wanted: set[str]) -> dict[str, Decimal] | None:
    """Résultat réalisé (EUR, frais compris) de chaque fill demandé, par rejeu chronologique identique au moteur."""
    led = Ledger(initial_eur)
    events: list[tuple[int, int, Any]] = []
    for f in db.q("SELECT * FROM fills WHERE mode=?", (mode,)):
        events.append((int(f["ts"]), 1, Fill(f["ts"], f["market"], f["side"], D(f["amount"]), D(f["price"]),
                                             D(f["fee"]), f["fee_currency"],
                                             D(f["fee_eur"]) if f["fee_eur"] else None, f["id"])))
    for fl in db.q("SELECT * FROM external_flows WHERE mode=? AND identified=1", (mode,)):
        events.append((int(fl["ts"]), 0, ExternalFlow(fl["ts"], fl["kind"], fl["symbol"], D(fl["amount"]),
                                                      D(fl["value_eur"]))))
    out: dict[str, Decimal] = {}
    try:
        for _, kind, ev in sorted(events, key=lambda e: (e[0], e[1])):
            if kind == 1:
                before = led.s.realized_eur
                led.apply_fill(ev)
                if ev.id in wanted:
                    out[ev.id] = led.s.realized_eur - before
            else:
                led.apply_flow(ev)
    except Exception as e:  # noqa: BLE001 — résultat indisponible : la notification part sans lui
        log.warning("résultat de vente non calculable", extra={"data": {"err": type(e).__name__}})
        return None
    return out


def _label(mode: str) -> tuple[str, str]:
    if mode == "real":
        return "REEL", "ARGENT RÉEL"
    return "SIMULATION", "SIMULATION — argent fictif"


def build_notice(db: Any, mode: str, group: str, fills: list[Any], initial_eur: Decimal,
                 detail: str = "details") -> TradeNotice | None:
    side = fills[0]["side"]
    market = fills[0]["market"]
    asset, quote = market.split("-")
    if quote != "EUR":
        detail = "sans_montants"  # montants en EUR non fiables hors paire EUR : jamais d'approximation
    gross = sum((D(f["amount"]) * D(f["price"]) for f in fills), ZERO)
    qty = sum((D(f["amount"]) for f in fills), ZERO)
    fee_q = sum((D(f["fee_eur"] or "0") for f in fills if f["fee_currency"] == quote), ZERO)
    short, long_ = _label(mode)
    verb = "Achat" if side == "buy" else "Vente"
    title = f"Nelyqor {short} : {verb.lower()} {asset}"
    if detail == "sans_montants":
        body = f"[{long_}] {verb} {asset} exécuté. Montants dans l'application (Capital)."
        return TradeNotice(f"transaction-{mode}-{group}", mode, side, asset, title, body)
    avg = gross / qty if qty > 0 else ZERO
    if side == "buy":
        invested = gross + fee_q
        body = (f"[{long_}] Achat {asset} : {eur(invested)} investis (frais {eur(fee_q)} compris), "
                f"prix moyen {eur(avg)}.")
    else:
        recovered = gross - fee_q
        realized = _realized_by_fill(db, mode, initial_eur, {f["id"] for f in fills})
        if realized is not None and all(f["id"] in realized for f in fills):
            pnl = sum(realized.values(), ZERO)
            cost = recovered - pnl
            pct = f" ({'+' if pnl > 0 else ''}{(pnl / cost * 100):.1f} %)".replace(".", ",") if cost > 0 else ""
            res = f"Résultat net : {_signed(pnl)}{pct}, frais d'achat et de vente déduits."
        else:
            res = "Résultat net : non calculable, voir l'application."
        body = f"[{long_}] Vente {asset} : {eur(recovered)} récupérés (frais {eur(fee_q)} déduits). {res}"
    return TradeNotice(f"transaction-{mode}-{group}", mode, side, asset, title, body)


def collect(db: Any, initial_eur: Decimal, now_ms: int, detail: str | None = None) -> list[TradeNotice]:
    """Notifications à envoyer depuis le dernier passage ; avance les curseurs (base du moteur, table kv).
    Lève en cas d'erreur de base : l'appelant (`Engine.notify_transactions`) l'avale."""
    detail = detail or setting()
    out: list[TradeNotice] = []
    for mode in MODES:
        key = CURSOR_KEY.format(mode=mode)
        cur = db.kv_get(key, None)
        top = db.one("SELECT COALESCE(MAX(rowid),0) m FROM fills WHERE mode=?", (mode,))
        top_id = int(top["m"]) if top else 0
        if cur is None:  # premier démarrage : l'historique n'est JAMAIS renvoyé
            db.kv_set(key, top_id, now_ms)
            continue
        cur = int(cur)
        rows = db.q("SELECT rowid AS rid, * FROM fills WHERE mode=? AND rowid>? ORDER BY rowid", (mode, cur))
        if not rows:
            continue
        groups: dict[str, list[Any]] = {}
        for r in rows:
            groups.setdefault(r["intent_id"] or f"fill-{r['id']}", []).append(r)
        hold_from: int | None = None  # plus petit rowid d'un ordre encore en cours : le curseur s'arrête avant
        sent: list[str] = list(db.kv_get(SENT_KEY.format(mode=mode), []) or [])
        newly: list[str] = []
        for g, frs in groups.items():
            if g in sent:
                continue  # déjà notifié (curseur retenu par un autre ordre en cours) : jamais de doublon
            done = True
            if not g.startswith("fill-"):
                it = db.one("SELECT status FROM intents WHERE id=?", (g,))
                fresh = now_ms - max(int(f["ts"]) for f in frs) < PARTIAL_GRACE_MS
                done = it is None or it["status"] in FINAL_STATES or not fresh
            if not done:
                lo = min(int(f["rid"]) for f in frs)
                hold_from = lo if hold_from is None else min(hold_from, lo)
                continue
            if detail != "off":
                # TOUS les fills de l'ordre (y compris ceux déjà vus avant un arrêt) : montant complet
                allf = (db.q("SELECT rowid AS rid, * FROM fills WHERE mode=? AND intent_id=? ORDER BY rowid",
                             (mode, g)) if not g.startswith("fill-") else frs)
                n = build_notice(db, mode, g, allf, initial_eur if mode == "simulation" else ZERO, detail)
                if n is not None:
                    out.append(n)
            newly.append(g)
        if newly:
            db.kv_set(SENT_KEY.format(mode=mode), (sent + newly)[-500:], now_ms)
        new_cur = (hold_from - 1) if hold_from is not None else int(rows[-1]["rid"])
        if new_cur > cur:
            db.kv_set(key, new_cur, now_ms)
    return out
