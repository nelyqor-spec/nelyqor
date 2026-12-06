"""Échange simulé au format des réponses Bitvavo (paper trading et tests). CE N'EST PAS BITVAVO.

Hypothèses de simulation (prudentes, documentées) :
- frais en EUR (devise de cotation), taker sur tout remplissage immédiat, maker sur ordre au repos ;
- réservation (« onHold ») d'un achat limité = montant x prix x (1 + frais taker), comme dans les exemples
  de réponse des SDK officiels ; un achat au marché en `amountQuote` dépense au plus `amountQuote` frais inclus ;
- les remplissages balayent la profondeur du carnet (glissement réel du carnet simulé) ;
- un ordre limité au repos n'est rempli que si le prix TRAVERSE strictement sa limite (pas au toucher),
  et seulement pour une fraction `rest_fill_fraction` du volume échangé à ce prix ;
- `postOnly` qui croiserait le carnet est annulé (canceledPostOnly) ;
- ordres conditionnels de vente (stopLoss, stopLossLimit, takeProfit, takeProfitLimit) : statut
  `awaitingTrigger`, quantité de base RÉSERVÉE dès la pose (hypothèse prudente : une vente au marché
  ne peut pas utiliser ces jetons) ; déclenchement selon `triggerReference` ; un stopLoss déclenché balaie
  le carnet (glissement possible, aucun prix garanti) ; un stopLossLimit devient un ordre limité qui peut
  ne JAMAIS être exécuté si le prix traverse sa limite ;
- modification en place (`update_order`, PUT /order) des ordres conditionnels non déclenchés ;
- injection de pannes : timeout avant/après acceptation, refus, timeout pendant une modification.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..core.num import ZERO, D, fmt
from ..market_data.bitvavo_rest import BitvavoError, OrderStatusUnknown
from ..market_data.models import MarketInfo, OrderBook

CONDITIONAL = {"stopLoss", "stopLossLimit", "takeProfit", "takeProfitLimit"}
LIVE = {"new", "partiallyFilled", "awaitingTrigger"}
# PATCH 13 — stop DÉCLENCHÉ dont la valeur d'exécution est sous le minimum du marché : la documentation officielle de
# Bitvavo (create-order, errors, order-lifecycle) ne dit PAS si le minimum est revérifié au déclenchement. Hypothèse
# PRUDENTE du simulateur : la vente n'a pas lieu (ordre annulé), la position reste détenue et NON protégée. Ainsi la
# simulation ne promet jamais une sortie que l'échange pourrait refuser.
STOP_SOUS_MINIMUM_EXECUTE = False


@dataclass
class SimOrder:
    order_id: str
    client_order_id: str | None
    market: str
    side: str
    order_type: str
    amount: Decimal | None
    amount_quote: Decimal | None
    price: Decimal | None
    post_only: bool
    status: str = "new"
    filled_amount: Decimal = ZERO
    filled_quote: Decimal = ZERO
    fee_paid: Decimal = ZERO
    fills: list[dict[str, Any]] = field(default_factory=list)
    created: int = 0
    updated: int = 0
    reserved_quote: Decimal = ZERO
    reserved_base: Decimal = ZERO
    trigger_amount: Decimal | None = None
    trigger_reference: str = "lastTrade"
    triggered: bool = False
    restatement: str | None = None  # motif d'annulation (comme `restatementReason` de Bitvavo)

    def to_api(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "orderId": self.order_id, "market": self.market, "side": self.side, "orderType": self.order_type,
            "status": self.status, "filledAmount": fmt(self.filled_amount), "filledAmountQuote": fmt(self.filled_quote),
            "feePaid": fmt(self.fee_paid), "feeCurrency": "EUR", "fills": list(self.fills), "created": self.created,
            "updated": self.updated or self.created, "postOnly": self.post_only,
            "onHold": fmt(self.reserved_quote if self.side == "buy" else self.reserved_base),
            "onHoldCurrency": "EUR" if self.side == "buy" else self.market.split("-")[0],
            "selfTradePrevention": "decrementAndCancel", "visible": True, "timeInForce": "GTC",
        }
        if self.restatement:
            d["restatementReason"] = self.restatement
        if self.client_order_id:
            d["clientOrderId"] = self.client_order_id
        if self.amount is not None:
            d["amount"] = fmt(self.amount)
            d["amountRemaining"] = fmt(self.amount - self.filled_amount)
        if self.amount_quote is not None:
            d["amountQuote"] = fmt(self.amount_quote)
        if self.price is not None:
            d["price"] = fmt(self.price)
        if self.trigger_amount is not None:
            d.update({"triggerAmount": fmt(self.trigger_amount), "triggerType": "price",
                      "triggerReference": self.trigger_reference})
        return d


class SimulatedExchange:
    def __init__(self, markets: list[MarketInfo], balances: dict[str, Decimal], maker_fee: Decimal = D("0.0015"),
                 taker_fee: Decimal = D("0.0025"), now_ms: Any = None, rest_fill_fraction: Decimal = D("0.5")) -> None:
        self.markets = {m.market: m for m in markets}
        self.available: dict[str, Decimal] = {k: D(v) for k, v in balances.items()}
        self.in_order: dict[str, Decimal] = {}
        self.books: dict[str, OrderBook] = {}
        self.last_trade: dict[str, Decimal] = {}
        self.orders: dict[str, SimOrder] = {}
        self.by_client: dict[str, str] = {}
        self.maker_fee, self.taker_fee = maker_fee, taker_fee
        self._now = now_ms or (lambda: 0)
        self.rest_fill_fraction = rest_fill_fraction
        self.fail_next: str | None = None  # "timeout_after_accept" | "timeout_before_accept" | "reject"
        self.fail_next_update: str | None = None  # "timeout_before" | "timeout_after" | "reject"
        self.fail_next_cancel: str | None = None  # "timeout_after"
        self.create_calls = 0
        self.update_calls = 0
        self.withdraw_called = False
        self.deposits: list[dict[str, Any]] = []
        self.withdrawals: list[dict[str, Any]] = []

    # --- helpers
    def set_book(self, market: str, bids: list[tuple[Any, Any]], asks: list[tuple[Any, Any]], nonce: int = 1) -> None:
        ob = OrderBook(market)
        ob.load_snapshot({"nonce": nonce, "bids": [[str(p), str(a)] for p, a in bids],
                          "asks": [[str(p), str(a)] for p, a in asks]}, self._now())
        self.books[market] = ob

    def _bal(self, sym: str) -> Decimal:
        return self.available.get(sym, ZERO)

    def _move(self, sym: str, delta: Decimal) -> None:
        self.available[sym] = self._bal(sym) + delta
        if self.available[sym] < -D("1e-12"):
            raise AssertionError(f"solde négatif {sym}")

    def _reserve(self, sym: str, amt: Decimal) -> None:
        self._move(sym, -amt)
        self.in_order[sym] = self.in_order.get(sym, ZERO) + amt

    def _release(self, sym: str, amt: Decimal) -> None:
        self.in_order[sym] = self.in_order.get(sym, ZERO) - amt
        self._move(sym, amt)

    def _fill(self, o: SimOrder, amount: Decimal, price: Decimal, taker: bool) -> None:
        m = self.markets[o.market]
        rate = self.taker_fee if taker else self.maker_fee
        quote = amount * price
        fee = quote * rate
        if o.side == "buy":
            cost = quote + fee
            from_res = min(o.reserved_quote, cost)
            o.reserved_quote -= from_res
            self.in_order[m.quote] = self.in_order.get(m.quote, ZERO) - from_res
            if cost > from_res:
                self._move(m.quote, -(cost - from_res))
            self._move(m.base, amount)
        else:
            from_res = min(o.reserved_base, amount)
            o.reserved_base -= from_res
            self.in_order[m.base] = self.in_order.get(m.base, ZERO) - from_res
            if amount > from_res:
                self._move(m.base, -(amount - from_res))
            self._move(m.quote, quote - fee)
        o.filled_amount += amount
        o.filled_quote += quote
        o.fee_paid += fee
        o.updated = self._now()
        self.last_trade[o.market] = price
        o.fills.append({"id": str(uuid.uuid4()), "timestamp": self._now(), "amount": fmt(amount), "price": fmt(price),
                        "taker": taker, "fee": fmt(fee), "feeCurrency": m.quote, "settled": True})

    def _sweep(self, o: SimOrder, limit: Decimal | None) -> None:
        ob = self.books.get(o.market)
        if ob is None:
            return
        m = self.markets[o.market]
        levels = ob.levels("asks" if o.side == "buy" else "bids", 1000)
        for price, avail in levels:
            if limit is not None and ((o.side == "buy" and price > limit) or (o.side == "sell" and price < limit)):
                break
            if o.amount is not None:
                remaining = o.amount - o.filled_amount
            else:
                assert o.amount_quote is not None
                remaining = m.round_amount((o.amount_quote - o.filled_quote * (1 + self.taker_fee)) /
                                           (price * (1 + self.taker_fee)))
            take = m.round_amount(min(avail, remaining))
            if take <= 0:
                break
            self._fill(o, take, price, taker=True)
            book = ob.asks if o.side == "buy" else ob.bids
            book[price] = avail - take
            if book[price] <= 0:
                del book[price]

    def _plan_achat_quote(self, m: MarketInfo, ob: OrderBook, budget: Decimal
                         ) -> list[tuple[Decimal, Decimal]]:
        """Remplissages exacts du carnet papier courant, sans mutation ni arrondi de budget vers le haut."""
        plan: list[tuple[Decimal, Decimal]] = []
        gross = ZERO
        for prix, profondeur in ob.levels("asks", 1000):
            restant = (budget - gross * (1 + self.taker_fee)) / (prix * (1 + self.taker_fee))
            qty = m.round_amount(min(profondeur, restant))
            if qty <= 0:
                break
            plan.append((prix, qty))
            gross += prix * qty
        return plan

    # --- API compatible BitvavoREST
    async def get_markets(self) -> list[dict[str, Any]]:
        return [m.raw or {"market": m.market, "status": m.status} for m in self.markets.values()]

    async def balance(self) -> list[dict[str, Any]]:
        syms = set(self.available) | set(self.in_order)
        return [{"symbol": s, "available": fmt(self._bal(s)), "inOrder": fmt(self.in_order.get(s, ZERO))} for s in sorted(syms)]

    async def account(self) -> dict[str, Any]:
        return {"fees": {"tier": 0, "volume": "0", "maker": fmt(self.maker_fee), "taker": fmt(self.taker_fee)}}

    async def market_fees(self, market: str) -> dict[str, Any]:
        return {"market": market, "maker": fmt(self.maker_fee), "taker": fmt(self.taker_fee), "tier": 0}

    async def deposit_history(self, start: int | None = None) -> list[dict[str, Any]]:
        return list(self.deposits)

    async def withdrawal_history(self, start: int | None = None) -> list[dict[str, Any]]:
        return list(self.withdrawals)

    async def create_order(self, body: dict[str, Any], *, stop_papier: Decimal | None = None) -> dict[str, Any]:
        self.create_calls += 1
        mode, self.fail_next = self.fail_next, None
        if mode == "timeout_before_accept":
            raise OrderStatusUnknown("timeout simulé avant acceptation")
        if mode == "reject":
            raise BitvavoError(400, 216, "Insufficient balance (simulé)")
        if "operatorId" not in body:
            raise BitvavoError(400, 203, "operatorId manquant")
        m = self.markets.get(body["market"])
        if m is None or not m.is_trading:
            raise BitvavoError(400, 205, "market not available")
        cid = body.get("clientOrderId")
        if cid and cid in self.by_client:
            raise BitvavoError(400, 207, "clientOrderId déjà utilisé")
        side, otype = body["side"], body["orderType"]
        if otype not in m.order_types:
            raise BitvavoError(400, 205, f"orderType {otype} indisponible")
        amount = D(body["amount"]) if "amount" in body else None
        amount_q = D(body["amountQuote"]) if "amountQuote" in body else None
        price = D(body["price"]) if "price" in body else None
        trigger = D(body["triggerAmount"]) if "triggerAmount" in body else None
        if otype in CONDITIONAL and trigger is None:
            raise BitvavoError(400, 203, "triggerAmount manquant")
        post_only = bool(body.get("postOnly", False))
        ob = self.books.get(m.market)
        ref = price if price is not None else trigger if trigger is not None else (
            (ob.best_ask() if side == "buy" else ob.best_bid()) if ob else None)
        if ref is None:
            raise BitvavoError(400, 205, "pas de prix de référence")
        notional = amount_q if amount_q is not None else (amount or ZERO) * ref
        if notional < m.min_order_quote or (amount is not None and amount < m.min_order_base):
            raise BitvavoError(400, 217, "Minimum order size not met")
        plan = None
        if stop_papier is not None:
            if side != "buy" or otype != "market" or amount_q is None or amount is not None or ob is None:
                raise BitvavoError(400, 203, "précontrôle papier réservé aux achats au marché en euros")
            bid = ob.best_bid()
            if m.quote != "EUR" or not stop_papier.is_finite() or stop_papier <= 0:
                raise BitvavoError(400, 203, "précontrôle papier : stop ou devise non admissible")
            if not m.supports("stopLoss"):
                raise BitvavoError(400, 203, "précontrôle papier : stopLoss indisponible sur ce marché")
            stop = m.round_price(stop_papier, up=True)
            plan = self._plan_achat_quote(m, ob, amount_q)
            qty = sum((q for _, q in plan), ZERO)
            brut = sum((p * q for p, q in plan), ZERO)
            if brut < m.min_order_quote or qty < m.min_order_base:
                raise BitvavoError(400, 217, "précontrôle papier : quantité ou valeur achetable sous minimum")
            if bid is None or stop >= bid or qty * stop < m.min_order_quote * D("1.01"):
                raise BitvavoError(400, 217, "précontrôle papier : minimum au stop non atteint ou stop déjà franchi")
        o = SimOrder(str(uuid.uuid4()), cid, m.market, side, otype, amount, amount_q, price, post_only,
                     created=self._now(), trigger_amount=trigger,
                     trigger_reference=body.get("triggerReference", "lastTrade"))
        if side == "buy":
            need = (amount_q if amount_q is not None else notional * (1 + self.taker_fee))
            if self._bal(m.quote) < need:
                raise BitvavoError(400, 216, "Insufficient balance")
            o.reserved_quote = need
            self._reserve(m.quote, need)
        else:
            need_b = amount if amount is not None else (amount_q or ZERO) / ref
            if self._bal(m.base) < need_b:
                raise BitvavoError(400, 216, "Insufficient balance")
            o.reserved_base = need_b
            self._reserve(m.base, need_b)
        self.orders[o.order_id] = o
        if cid:
            self.by_client[cid] = o.order_id
        if otype == "market":
            if plan is None:
                self._sweep(o, None)
            else:
                assert ob is not None
                for p, q in plan:
                    self._fill(o, q, p, taker=True)
                    ob.asks[p] -= q
                    if ob.asks[p] <= 0:
                        del ob.asks[p]
            self._finish_or_cancel_remaining(o, final=True)
        elif otype == "limit":
            self._place_limit(o)
        else:
            o.status = "awaitingTrigger"
        if mode == "timeout_after_accept":
            raise OrderStatusUnknown("timeout simulé après acceptation")
        return o.to_api()

    def _place_limit(self, o: SimOrder) -> None:
        ob = self.books.get(o.market)
        price = o.price
        crosses = ob is not None and price is not None and (
            (o.side == "buy" and ob.best_ask() is not None and price >= ob.best_ask())  # type: ignore[operator]
            or (o.side == "sell" and ob.best_bid() is not None and price <= ob.best_bid()))  # type: ignore[operator]
        if o.post_only and crosses:
            o.status = "canceledPostOnly"
            self._release_all(o)
            return
        if crosses:
            self._sweep(o, price)
        self._finish_or_cancel_remaining(o, final=False)

    def _release_all(self, o: SimOrder) -> None:
        m = self.markets[o.market]
        if o.reserved_quote > 0:
            self._release(m.quote, o.reserved_quote)
            o.reserved_quote = ZERO
        if o.reserved_base > 0:
            self._release(m.base, o.reserved_base)
            o.reserved_base = ZERO

    def _finish_or_cancel_remaining(self, o: SimOrder, final: bool) -> None:
        done = (o.amount is not None and o.filled_amount >= o.amount) or (
            o.amount_quote is not None and o.filled_quote * (1 + self.taker_fee) >= o.amount_quote * D("0.999"))
        if done:
            o.status = "filled"
            self._release_all(o)
        elif final:
            o.status = "filled" if o.filled_amount > 0 else "canceledMarketProtection"
            self._release_all(o)
        else:
            o.status = "partiallyFilled" if o.filled_amount > 0 else "new"

    async def get_order(self, market: str, order_id: str | None = None, client_order_id: str | None = None
                        ) -> dict[str, Any]:
        oid = order_id or (self.by_client.get(client_order_id) if client_order_id else None)
        if not oid or oid not in self.orders:
            raise BitvavoError(404, 240, "No order found")
        return self.orders[oid].to_api()

    async def open_orders(self, market: str | None = None) -> list[dict[str, Any]]:
        return [o.to_api() for o in self.orders.values() if o.status in LIVE and (market is None or o.market == market)]

    async def update_order(self, body: dict[str, Any]) -> dict[str, Any]:
        self.update_calls += 1
        mode, self.fail_next_update = self.fail_next_update, None
        if mode == "timeout_before":
            raise OrderStatusUnknown("timeout simulé avant application de la modification")
        if mode == "reject":
            raise BitvavoError(400, 233, "Order cannot be updated (simulé)")
        o = self.orders.get(body.get("orderId", ""))
        if o is None:
            raise BitvavoError(404, 240, "No order found")
        if o.status not in LIVE or (o.order_type in CONDITIONAL and o.triggered):
            raise BitvavoError(400, 233, f"Order cannot be updated (status {o.status})")
        if "triggerAmount" in body:
            o.trigger_amount = D(body["triggerAmount"])
        if "price" in body:
            o.price = D(body["price"])
        o.updated = self._now()
        if mode == "timeout_after":
            raise OrderStatusUnknown("timeout simulé après application de la modification")
        return o.to_api()

    async def cancel_order(self, market: str, order_id: str, operator_id: int) -> dict[str, Any]:
        o = self.orders.get(order_id)
        if o is None:
            raise BitvavoError(404, 240, "No order found")
        if o.status not in LIVE:
            raise BitvavoError(400, 240, f"Order already {o.status}")
        o.status = "canceled"
        self._release_all(o)
        mode, self.fail_next_cancel = self.fail_next_cancel, None
        if mode == "timeout_after":
            raise OrderStatusUnknown("timeout simulé après annulation")
        return {"orderId": order_id}

    async def trades(self, market: str, limit: int = 500, start: int | None = None) -> list[dict[str, Any]]:
        out = []
        for o in self.orders.values():
            if o.market != market:
                continue
            for f in o.fills:
                out.append({**f, "orderId": o.order_id, "clientOrderId": o.client_order_id, "market": market,
                            "side": o.side})
        return out[-limit:]

    async def withdraw(self, *a: Any, **k: Any) -> None:  # pragma: no cover - doit rester inaccessible
        self.withdraw_called = True
        raise PermissionError("Retraits interdits")

    def _ref_price(self, market: str, ref: str) -> Decimal | None:
        ob = self.books.get(market)
        bid = ob.best_bid() if ob else None
        ask = ob.best_ask() if ob else None
        if ref == "bestBid":
            return bid
        if ref == "bestAsk":
            return ask
        if ref == "midPrice":
            return (bid + ask) / 2 if bid is not None and ask is not None else None
        return self.last_trade.get(market)

    def check_triggers(self, market: str) -> list[str]:
        """Déclenche les ordres conditionnels du marché selon le prix de référence courant."""
        fired = []
        for o in list(self.orders.values()):
            if o.market != market or o.status != "awaitingTrigger" or o.trigger_amount is None:
                continue
            ref = self._ref_price(market, o.trigger_reference)
            if ref is None:
                continue
            stop_like = o.order_type.startswith("stopLoss")
            hit = (ref <= o.trigger_amount) if (stop_like and o.side == "sell") or (not stop_like and o.side == "buy") \
                else (ref >= o.trigger_amount)
            if not hit:
                continue
            o.triggered = True
            fired.append(o.order_id)
            m = self.markets.get(market)
            reste = (o.amount - o.filled_amount) if o.amount is not None else None
            px = self._ref_price(market, "bestBid" if o.side == "sell" else "bestAsk") or ref
            if (not STOP_SOUS_MINIMUM_EXECUTE and m is not None and reste is not None
                    and (reste < m.min_order_base or reste * px < m.min_order_quote)):
                o.status, o.restatement = "canceled", "belowMinimumAtTrigger (hypothèse prudente du simulateur)"
                o.updated = self._now()
                self._release_all(o)
                continue
            if o.order_type in ("stopLoss", "takeProfit"):
                self._sweep(o, None)
                self._finish_or_cancel_remaining(o, final=True)
            else:
                self._place_limit(o)
        return fired

    def on_book(self, market: str) -> list[str]:
        """PATCH 1 : exécution des ordres limités AU REPOS quand le carnet les traverse. Le moteur ne fournit au
        simulateur que le meilleur prix (pas le flux des transactions) : sans cette règle, un achat limité papier
        n'était JAMAIS rempli puis expirait (15 min). Règle PESSIMISTE : achat rempli seulement quand le meilleur ASK
        atteint le prix limite (un vendeur accepte notre prix), vente quand le meilleur BID l'atteint ; quantité bornée
        par la taille affichée ; prix = prix limite, frais « maker »."""
        ob = self.books.get(market)
        if ob is None:
            return []
        done = []
        for o in list(self.orders.values()):
            if o.market != market or o.status not in ("new", "partiallyFilled") or o.price is None or o.amount is None:
                continue
            if o.side == "buy":
                best = ob.best_ask()
                ok = best is not None and best <= o.price
                size = ob.asks.get(best) if ok and best is not None else None
            else:
                best = ob.best_bid()
                ok = best is not None and best >= o.price
                size = ob.bids.get(best) if ok and best is not None else None
            if not ok:
                continue
            rem = o.amount - o.filled_amount
            take = self.markets[market].round_amount(min(rem, size) if size else rem)
            if take > 0:
                self._fill(o, take, o.price, taker=False)
                self._finish_or_cancel_remaining(o, final=False)
                done.append(o.order_id)
        return done

    def on_trade(self, market: str, price: Decimal, volume: Decimal) -> None:
        """Simule un trade de marché : remplit les ordres limités au repos traversés strictement,
        puis évalue les déclenchements (référence lastTrade)."""
        self.last_trade[market] = price
        for o in list(self.orders.values()):
            if o.market != market or o.status not in ("new", "partiallyFilled") or o.price is None:
                continue
            if (o.side == "buy" and price < o.price) or (o.side == "sell" and price > o.price):
                assert o.amount is not None
                rem = o.amount - o.filled_amount
                take = self.markets[market].round_amount(min(rem, volume * self.rest_fill_fraction))
                if take > 0:
                    self._fill(o, take, o.price, taker=False)
                    self._finish_or_cancel_remaining(o, final=False)
        self.check_triggers(market)

    def external_deposit(self, sym: str, amount: Decimal) -> None:
        self._move(sym, amount)
