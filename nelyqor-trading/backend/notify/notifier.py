"""Notifications critiques uniquement, dédupliquées et limitées.

Canaux optionnels (configurés par le propriétaire, aucun par défaut) :
- Telegram : jeton du bot dans secrets/telegram_bot_token, TELEGRAM_CHAT_ID dans .env ;
- ntfy (phase 7, gratuit, application iPhone « ntfy ») : URL complète du sujet dans secrets/ntfy_url
  (ex. https://ntfy.sh/<sujet aléatoire>). Le NOM DU SUJET est le secret : quiconque le connaît lit les messages.
  Par défaut, seuls le type d'alerte et un renvoi vers la PWA sont envoyés (aucun montant, aucun marché) ;
  NELYQOR_NTFY_DETAILS=true envoie le texte complet.
Un disque plein ne doit pas faire taire les alertes (phase 7) : l'envoi précède l'écriture en base, la
déduplication est aussi tenue en mémoire, et un échec d'écriture du journal des notifications est toléré.

Transactions exécutées (`notify_trade`, backend/notify/transactions.py) : canal à part, qui ne peut jamais retarder
ni évincer une alerte critique. Il a son propre quota (TRADE_MAX_PER_DAY) et passe APRÈS les alertes dans une file à
priorité ; il n'occupe jamais plus de la moitié de la file. Les montants ne partent que vers une URL ntfy en HTTPS."""
from __future__ import annotations

import itertools
import os
import queue
import threading
import unicodedata
from typing import Any

import httpx

from ..core.clock import new_id
from ..core.logging import get_logger
from ..storage.db import Database

log = get_logger("notify")

CRITICAL_KINDS = {"panne_prolongee", "ordre_inconnu", "securite", "perte_inhabituelle", "krach", "arret_protection",
                  "flux_non_identifie", "incident", "disque"}
NTFY_TITLES = {"panne_prolongee": "Moteur en panne", "ordre_inconnu": "Ordre inconnu", "securite": "Sécurité",
               "perte_inhabituelle": "Perte inhabituelle", "krach": "Krach", "arret_protection": "Protection",
               "flux_non_identifie": "Flux non identifié", "incident": "Incident", "disque": "Disque"}
# Quota séparé (contre-expertise phase 7, D2) : une rafale d'alertes « disque » ne doit jamais consommer le quota
# des alertes de sécurité (ordre inconnu, incident, protection…).
LOW_PRIORITY_KINDS = {"disque"}
TRADE_KIND = "transaction"
TRADE_MAX_PER_DAY = 200
PRIO_ALERT, PRIO_TRADE = 0, 1


def _cls(kind: str) -> str:
    return "trade" if kind == TRADE_KIND else "low" if kind in LOW_PRIORITY_KINDS else "crit"


def _ascii(s: str) -> str:
    """En-têtes HTTP : ASCII seulement (accents retirés)."""
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


class Notifier:
    def __init__(self, db: Database, now_ms: Any, telegram_token: str | None = None, telegram_chat: str | None = None,
                 dedup_window_ms: int = 6 * 3600 * 1000, max_per_day: int = 20, ntfy_url: str | None = None,
                 ntfy_details: bool | None = None, background: bool = False) -> None:
        self.db, self._now = db, now_ms
        self.token, self.chat = telegram_token, telegram_chat
        self.ntfy_url = ntfy_url or None
        self.ntfy_details = (os.environ.get("NELYQOR_NTFY_DETAILS", "false").lower() == "true"
                             if ntfy_details is None else ntfy_details)
        self.window, self.max_per_day = dedup_window_ms, max_per_day
        self._recent: dict[str, int] = {}  # déduplication en mémoire (base pleine ou illisible)
        self._sent_mem: list[tuple[int, str]] = []  # (horodatage, classe : crit | low | trade)
        # Clôture phase 7 (remarque 1) : en production, les envois HTTP (jusqu'à 10 s par canal) partent d'un fil
        # d'envoi dédié : la boucle asyncio du moteur et la vigie ne sont plus jamais bloquées par une alerte.
        self.background = background
        self._q: queue.PriorityQueue[tuple[int, int, tuple[Any, ...]]] = queue.PriorityQueue(maxsize=100)
        self._seq = itertools.count()
        self._worker: threading.Thread | None = None
        self.dropped = 0

    def _seen(self, key: str, now: int) -> bool:
        if now - self._recent.get(key, -self.window - 1) <= self.window:
            return True
        try:
            return self.db.one("SELECT 1 FROM notifications WHERE dedup_key=? AND ts>?", (key, now - self.window)) is not None
        except Exception:  # noqa: BLE001 — base indisponible : la mémoire suffit
            return False

    def _sent_today(self, now: int, cls: str) -> int:
        """Envois des dernières 24 h dans la MÊME classe (critique, basse priorité, transaction)."""
        self._sent_mem = [x for x in self._sent_mem if x[0] > now - 86_400_000]
        mem = sum(1 for _, c in self._sent_mem if c == cls)
        try:
            rows = self.db.q("SELECT kind, COUNT(*) n FROM notifications WHERE ts>? AND sent=1 GROUP BY kind",
                             (now - 86_400_000,))
            n = sum(int(r["n"]) for r in rows if _cls(r["kind"]) == cls)
            return max(n, mem)
        except Exception:  # noqa: BLE001
            return mem

    def notify(self, kind: str, message: str, severity: str = "critique", dedup_key: str | None = None) -> bool:
        if kind not in CRITICAL_KINDS:
            return False  # pas de bruit : bilans consultables dans l'application
        key = dedup_key or kind
        now = self._now()
        if self._seen(key, now):
            return False
        self._recent[key] = now
        sent = 0
        cls = _cls(kind)
        if self._sent_today(now, cls) < self.max_per_day:
            if self.background and (self.ntfy_url or (self.token and self.chat)):
                sent = int(self._enqueue(PRIO_ALERT, ("alerte", kind, message)))  # 1 = envoi LANCÉ (quota)
            else:
                sent = int(self._telegram(message) | self._ntfy(kind, message))
            if sent:
                self._sent_mem.append((now, cls))
        log.warning("notification critique", extra={"data": {"kind": kind, "sent": sent}})
        try:
            self.db.exec("INSERT INTO notifications(id,ts,severity,kind,dedup_key,message,sent) VALUES(?,?,?,?,?,?,?)",
                         (new_id(), now, severity, kind, key, message, sent))
        except Exception as e:  # noqa: BLE001 — disque plein : l'alerte est déjà partie, la base n'est pas en cause
            log.error("journal des notifications non écrit", extra={"data": {"kind": kind, "err": type(e).__name__}})
        return True

    def notify_trade(self, notice: Any) -> bool:
        """Transaction exécutée (TradeNotice). Jamais bloquant, jamais d'exception vers le moteur."""
        try:
            now = self._now()
            if self._seen(notice.key, now):
                return False
            self._recent[notice.key] = now
            sent = 0
            if self._sent_today(now, "trade") < TRADE_MAX_PER_DAY and (self.ntfy_url or (self.token and self.chat)):
                if self.background:
                    sent = int(self._enqueue(PRIO_TRADE, ("transaction", notice)))
                else:
                    sent = int(self._telegram(notice.body) | self._ntfy_trade(notice))
                if sent:
                    self._sent_mem.append((now, "trade"))
            try:
                self.db.exec("INSERT INTO notifications(id,ts,severity,kind,dedup_key,message,sent) "
                             "VALUES(?,?,?,?,?,?,?)", (new_id(), now, "info", TRADE_KIND, notice.key, notice.body, sent))
            except Exception as e:  # noqa: BLE001 — journal non écrit (disque) : sans conséquence pour l'envoi
                log.warning("journal des notifications non écrit", extra={"data": {"err": type(e).__name__}})
            return bool(sent)
        except Exception:  # noqa: BLE001
            log.exception("notification de transaction")
            return False

    def _enqueue(self, prio: int, item: tuple[Any, ...]) -> bool:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._drain, name="notifier", daemon=True)
            self._worker.start()
        if prio == PRIO_TRADE and self._q.qsize() >= self._q.maxsize // 2:
            self.dropped += 1  # la moitié de la file reste TOUJOURS libre pour les alertes critiques
            log.warning("file des alertes chargée : notification de transaction non envoyée")
            return False
        try:
            self._q.put_nowait((prio, next(self._seq), item))
            return True
        except queue.Full:  # canal bloqué depuis longtemps : jamais d'attente côté moteur
            self.dropped += 1
            log.error("file des alertes pleine : alerte non envoyée", extra={"data": {"kind": item[0]}})
            return False

    def _drain(self) -> None:  # fil d'envoi : n'accède jamais à la base (connexion SQLite du moteur)
        while True:
            _, _, item = self._q.get()
            try:
                if item[0] == "transaction":
                    self._telegram(item[1].body)
                    self._ntfy_trade(item[1])
                else:
                    self._telegram(item[2])
                    self._ntfy(item[1], item[2])
            except Exception:  # noqa: BLE001
                log.exception("envoi d'alerte")
            finally:
                self._q.task_done()

    def flush(self, timeout: float = 30.0) -> bool:
        """Attend la fin des envois en file (arrêt propre, tests). Vrai si la file est vide."""
        end = threading.Event()

        def wait() -> None:
            self._q.join()
            end.set()
        threading.Thread(target=wait, daemon=True).start()
        return end.wait(timeout)

    def _telegram(self, message: str) -> bool:
        if not (self.token and self.chat):
            return False
        try:
            httpx.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                       json={"chat_id": self.chat, "text": f"[Nelyqor] {message}"}, timeout=10)
            return True
        except httpx.HTTPError as e:
            log.warning("échec Telegram", extra={"data": {"err": type(e).__name__}})
            return False

    def _ntfy(self, kind: str, message: str) -> bool:
        if not self.ntfy_url:
            return False
        body = message if self.ntfy_details else f"Alerte critique « {kind} » : détails dans la PWA (Incidents)."
        try:
            r = httpx.post(self.ntfy_url, content=body.encode(), timeout=10,
                           headers={"Title": _ascii(f"Nelyqor : {NTFY_TITLES.get(kind, kind)}"),
                                    "Priority": "high", "Tags": "warning"})
            if r.status_code >= 400:
                log.warning("échec ntfy", extra={"data": {"status": r.status_code}})
                return False
            return True
        except httpx.HTTPError as e:
            log.warning("échec ntfy", extra={"data": {"err": type(e).__name__}})
            return False

    def _ntfy_trade(self, notice: Any) -> bool:
        if not self.ntfy_url:
            return False
        if not self.ntfy_url.startswith("https://"):
            log.warning("ntfy sans HTTPS : transaction non envoyée (montants jamais en clair sur le réseau)")
            return False
        real = notice.mode == "real"
        try:
            r = httpx.post(self.ntfy_url, content=notice.body.encode(), timeout=10,
                           headers={"Title": _ascii(notice.title), "Priority": "high" if real else "default",
                                    "Tags": "rotating_light,moneybag" if real else "test_tube"})
            if r.status_code >= 400:
                log.warning("échec ntfy (transaction)", extra={"data": {"status": r.status_code}})
                return False
            return True
        except httpx.HTTPError as e:
            log.warning("échec ntfy (transaction)", extra={"data": {"err": type(e).__name__}})
            return False
