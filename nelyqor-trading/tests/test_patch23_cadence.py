"""PATCH 23 (refonte) — décision CONTINUE : preuves reproductibles.

1. Séries glissantes : bougie en formation jamais lue, trous comblés sans invention, agrégation exacte, raccord sans
   recouvrement, aucune donnée future (ajouter des bougies postérieures ne change rien jusqu'à l'ancrage).
2. Le moteur de décision lit le SIGNAL sur la série glissante et garde la GARDE statistique sur l'historique horaire.
3. Moteur complet (horloge simulée, minute par minute) : trois cryptos dont le mouvement commence à 10:03, 10:17 et 10:42
   sont achetées à trois moments différents de l'heure, chacune dès la clôture de la bougie 5 min suivante — et non
   toutes ensemble à 11:00 comme avec l'ancienne cadence horaire (même scénario, même moteur, cadence « horaire »).
Données SYNTHÉTIQUES : ces tests prouvent la capacité de décider à n'importe quelle minute, pas une rentabilité.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.market_data import glissantes as GL
from backend.portfolio.decision import Proposal
from backend.runner import Engine
from backend.storage.db import Database
from tests.conftest import BTC_RAW
from tests.test_resilience import STATE_KEY

M = 60_000
P5 = 300_000
H = 3_600_000


def _rows(t0: int, n: int, p0: float = 100.0, pas: int = P5) -> list[list[Any]]:
    return [[t0 + i * pas, p0 + i, p0 + i + 0.5, p0 + i - 0.5, p0 + i + 0.2, 1.0] for i in range(n)]


# ------------------------------------------------------------------------------------------- 1. séries glissantes
def test_tampon_exclut_la_bougie_en_formation_et_compte_les_revisions():
    t = GL.TamponCourt()
    t0 = 10 * H
    rows = _rows(t0, 4)
    assert t.integrer(rows, t0 + 3 * P5 + 10) == 3          # la 4e bougie (en cours) est exclue
    assert t.fin_ms() == t0 + 3 * P5
    rev = [list(r) for r in rows]
    rev[2][4] = 999.0
    assert t.integrer(rev, t0 + 4 * P5) == 2 and t.revisions == 1   # 1 révision + la bougie désormais clôturée
    assert t.manquantes(t0 + 4 * P5 + 1) == 0 and t.manquantes(t0 + 6 * P5 + 1) == 2


def test_grille_comble_les_trous_sans_inventer_de_volume():
    t0 = 0
    b = {t0: (1, 2, 0.5, 1.5, 3.0), t0 + 2 * P5: (1.6, 1.7, 1.4, 1.5, 2.0)}
    g = GL.grille(b, P5)
    assert len(g) == 3
    trou = g.iloc[1]
    assert trou["close"] == 1.5 and trou["open"] == trou["high"] == trou["low"] == 1.5 and trou["volume"] == 0


def test_barres_glissantes_agregation_exacte_et_ancrage_sur_la_derniere_bougie():
    t0 = 10 * H + 25 * M                                       # ancrage hors heure pleine
    court = GL.grille({r[0]: tuple(map(float, r[1:])) for r in _rows(t0, 30)}, P5)
    gl = GL.barres_glissantes(court)
    assert len(gl) == 2                                        # 30 // 12
    dern = court.iloc[-12:]
    b = gl.iloc[-1]
    assert int(gl.index[-1]) + H == int(court.index[-1]) + P5  # se termine à la clôture de la dernière bougie 5 min
    assert b["open"] == dern["open"].iloc[0] and b["close"] == dern["close"].iloc[-1]
    assert b["high"] == dern["high"].max() and b["low"] == dern["low"].min() and b["volume"] == dern["volume"].sum()
    assert (int(gl.index[-1]) // M) % 60 != 0                  # bougie d'une heure qui ne commence PAS à l'heure pleine


def test_serie_raccordee_sans_recouvrement_ni_donnee_future():
    ancrage = 500 * H + 35 * M
    horaire = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0},
                           index=pd.Index(np.arange(0, 500 * H, H, dtype="int64")))
    n = 12 * 30
    t0 = ancrage - n * P5
    court = GL.grille({r[0]: tuple(map(float, r[1:])) for r in _rows(t0, n)}, P5)
    s = GL.serie_glissante(horaire, court)
    assert s is not None and s.index.is_monotonic_increasing and int(s.index[-1]) + H == ancrage
    fins = s.index.to_numpy(dtype="int64") + H
    assert (np.diff(s.index.to_numpy()) > 0).all() and (fins[:-1] <= s.index.to_numpy()[1:] + 59 * M).all()
    # aucune donnée future : des bougies postérieures à l'ancrage ne modifient pas la série tronquée à l'ancrage
    plus = GL.grille({r[0]: tuple(map(float, r[1:])) for r in _rows(t0, n + 7)}, P5)
    s2 = GL.serie_glissante(horaire, plus.iloc[:n])
    pd.testing.assert_frame_equal(s, s2)


def test_horizons_courts_bougies_clotures_seulement_10_min_construites():
    t0 = 10 * H
    court = GL.grille({r[0]: tuple(map(float, r[1:])) for r in _rows(t0, 7)}, P5)   # 35 min connues
    hz = GL.horizons(court)
    assert {"5m", "10m", "15m", "30m"} <= set(hz) and "1h" not in hz                  # l'heure n'est pas complète
    assert hz["10m"]["fin_ms"] == t0 + 30 * M and hz["30m"]["fin_ms"] == t0 + 30 * M
    assert hz["5m"]["fin_ms"] == t0 + 35 * M


# ------------------------------------------------------------- 2. signal sur la série glissante, garde sur l'horaire
def test_decision_lit_le_signal_sur_la_serie_glissante_et_la_garde_sur_l_horaire(tmp_path):
    from backend.portfolio.decision import DecisionEngine
    from backend.strategies.base import Signals, Strategy

    vus: list[int] = []

    class Sonde(Strategy):
        name = "sonde"

        def __init__(self) -> None:
            self.p = {"max_bars": 5}

        def signals(self, df: pd.DataFrame) -> Signals:
            vus.append(len(df))
            n = len(df)
            e = np.zeros(n, dtype=bool)
            e[-1] = float(df["close"].iloc[-1]) > 150          # signal seulement si la série de décision a monté
            return Signals(e, np.zeros(n, dtype=bool), np.ones(n), 5)

    from backend.core.config import HardLimits
    from backend.market_data.models import MarketInfo
    from backend.market_data.universe import MarketState

    info = MarketInfo.from_bitvavo(BTC_RAW)
    st = MarketState(info=info)
    st.best_bid, st.best_ask, st.last_price = Decimal("100"), Decimal("100.1"), Decimal("100")
    dec = DecisionEngine([Sonde()], HardLimits.load(), Decimal("0.0025"), Decimal("0.0015"))
    idx = pd.Index(np.arange(0, 400 * H, H, dtype="int64"))
    hist = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 10.0}, index=idx)
    gl = hist.copy()
    gl.iloc[-1, gl.columns.get_loc("close")] = 160.0
    args = (info, st, hist, Decimal(500), Decimal(500), Decimal(0), None, Decimal(10000))
    sans = dec.evaluate_entry(*args)
    assert sans[0].strategy == "-"                              # horaire seul : aucun signal
    avec = dec.evaluate_entry(*args, df_signal=gl)
    assert avec[0].strategy == "sonde" and avec[0].action == "attendre"
    # la garde est calculée sur l'historique horaire (cycles passés : aucun -> refus statistique explicite)
    assert any("cycles complets" in r for r in avec[0].reasons)
    n_appels = len(vus)
    dec.evaluate_entry(*args, df_signal=gl)                     # même série : signaux relus en cache, pas recalculés
    assert len(vus) == n_appels


# ---------------------------------------------------------------- 3. moteur complet minute par minute (preuve)
JOUR = 1_770_000_000_000 // (24 * H) * (24 * H) + 24 * H      # minuit UTC
DEBUT_MOUVEMENT = {"BTC-EUR": 10 * 60 + 3, "ETH-EUR": 10 * 60 + 17, "SOL-EUR": 10 * 60 + 42}   # minute UTC du jour
HIST_H = 400


class MarcheMinute:
    """Faux Bitvavo public : un chemin de prix à la minute par marché ; bougies 1 h et 5 min agrégées depuis ce chemin,
    servies JUSQU'À l'instant présent seulement (le moteur exclut lui-même la bougie en cours)."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.t0 = JOUR - HIST_H * H
        n = (JOUR + 24 * H - self.t0) // M
        rng = np.random.default_rng(5)
        self.px: dict[str, np.ndarray] = {}
        for k, (mk, debut) in enumerate(DEBUT_MOUVEMENT.items()):
            p = 100.0 * (1 + k) * np.exp(np.cumsum(rng.normal(0, 0.0004, n)))
            i0 = (JOUR + debut * M - self.t0) // M
            p[i0:] *= 1.06                                           # mouvement haussier qui démarre à cette minute
            self.px[mk] = p
        self.markets_raw = [{**BTC_RAW, "market": mk, "base": mk.split("-")[0]} for mk in DEBUT_MOUVEMENT]
        self.requetes: dict[str, int] = {"1h": 0, "5m": 0}
        self.force: dict[str, float] = {}     # prix imposé (mouvement de quelques secondes injecté par le test)

    def _i(self) -> int:
        return (self.clock.now_ms() - self.t0) // M

    async def time(self) -> int:
        return int(self.clock.now_ms())

    async def markets(self) -> list[dict[str, Any]]:
        return self.markets_raw

    async def ticker_book(self) -> list[dict[str, Any]]:
        out = []
        for mk, p in self.px.items():
            x = self.force.get(mk, float(p[self._i()]))
            out.append({"market": mk, "bid": f"{x * 0.9999:.5f}", "bidSize": "50", "ask": f"{x * 1.0001:.5f}",
                        "askSize": "50", "timestamp": self.clock.now_ms()})
        return out

    async def ticker_24h(self) -> list[dict[str, Any]]:
        return [{"market": mk, "last": f"{float(p[self._i()]):.5f}", "volumeQuote": "5000000"} for mk, p in self.px.items()]

    async def candles(self, market: str, interval: str, limit: int = 500, start: int | None = None,
                      end: int | None = None, **k: Any) -> list[list[Any]]:
        self.requetes[interval] = self.requetes.get(interval, 0) + 1
        pas = {"1h": H, "5m": P5, "1m": M}.get(interval, P5)
        n = pas // M
        p = self.px[market][: self._i() + 1]                         # rien après l'instant présent
        k_ = len(p) // n * n + (n if len(p) % n else 0)
        out = []
        for j in range(0, k_, n):
            seg = p[j: j + n]
            ts = self.t0 + j * M
            if (start is not None and ts < start) or (end is not None and ts >= end):
                continue
            out.append([ts, f"{seg[0]:.6f}", f"{seg.max():.6f}", f"{seg.min():.6f}", f"{seg[-1]:.6f}", "1000"])
        return out[-limit:]


def _moteur(tmp_path, cadence: str) -> tuple[Engine, FakeClock, MarcheMinute]:
    clock = FakeClock(JOUR + 9 * H + 50 * M)
    s = Settings(db_path=tmp_path / f"{cadence}.db", role="engine", real_trading_server_flag=False,
                 secrets_dir=tmp_path, cadence_decision=cadence)
    db = Database(s.db_path)
    rest = MarcheMinute(clock)
    eng = Engine(s, db, rest, clock, state_key=STATE_KEY)
    eng.start()
    seuils = {mk: float(rest.px[mk][(JOUR + (d - 1) * M - rest.t0) // M]) * 1.03 for mk, d in DEBUT_MOUVEMENT.items()}

    def entree(info, st, df, *a, df_signal=None, **k):          # garde statistique remplacée : SEULE la cadence est testée
        dfs = df_signal if df_signal is not None else df
        if float(dfs["close"].iloc[-1]) > seuils[info.market]:
            return [Proposal(info.market, "acheter", "sonde", amount_quote=Decimal("10"),
                             reasons=["mouvement détecté sur la série de décision"])]
        return [Proposal(info.market, "attendre", "-", reasons=["aucun signal d'entrée"])]

    eng.decider.evaluate_entry = entree   # type: ignore[method-assign]
    return eng, clock, rest


async def _derouler(eng: Engine, clock: FakeClock, jusqua_min: int) -> dict[str, int]:
    achats: dict[str, int] = {}
    while clock.now_ms() < JOUR + jusqua_min * M:
        await eng.step()
        for r in eng.db.q("SELECT market, MIN(ts) t FROM fills WHERE side='buy' AND mode='simulation' GROUP BY market"):
            achats.setdefault(r["market"], int(r["t"]))
        clock.advance(M)
    return achats


def _hhmm(ts: int) -> str:
    m = ts // M % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


async def test_moteur_achete_a_toute_minute_sans_synchronisation(tmp_path):
    eng, clock, rest = _moteur(tmp_path / "g", "glissante")
    achats = await _derouler(eng, clock, 11 * 60 + 5)
    assert set(achats) == set(DEBUT_MOUVEMENT), achats
    heures = {mk: _hhmm(t) for mk, t in achats.items()}
    for mk, debut in DEBUT_MOUVEMENT.items():
        delai = (achats[mk] - (JOUR + debut * M)) // M
        # décision au plus tard à la clôture de la bougie 5 min suivant le mouvement (+ la minute du cycle)
        assert 0 < delai <= 7, (mk, heures)
    assert len(set(heures.values())) == 3                       # trois minutes différentes : aucune synchronisation
    assert all(t < JOUR + 11 * H for t in achats.values())      # toutes AVANT la clôture horaire de 11:00
    j = eng.db.kv_get("journal_cadence_simulation")
    assert sum(j["achats_par_minute"]) == 3 and j["achats_par_minute"][0] == 0
    d = [x for x in j["decisions"] if x["acceptee"]]
    assert all(x["serie"] == "glissante" and x["ancrage_ms"] and x["age_donnees_s"] < 400 for x in d)
    assert rest.requetes["5m"] > 0
    exp = eng.db.kv_get("robot_explication")
    assert exp["horaires"]["prochaine_bougie_libelle"] == "Prochaine bougie 5 min"


async def test_meme_scenario_en_cadence_horaire_achats_groupes_a_l_heure_pleine(tmp_path):
    eng, clock, _ = _moteur(tmp_path / "h", "horaire")
    achats = await _derouler(eng, clock, 11 * 60 + 5)
    assert set(achats) == set(DEBUT_MOUVEMENT), achats
    assert {_hhmm(t) for t in achats.values()} <= {"11:00", "11:01"}   # tous ensemble, après la clôture de 11:00


def test_creneau_sans_transaction_confirme_et_relectures_bornees():
    t = GL.TamponCourt()
    t0 = 10 * H
    t.integrer(_rows(t0, 3), t0 + 3 * P5 + 40_000)                 # 3 bougies, créneau confirmé jusqu'à t0+15 min
    assert t.fin_ms() == t0 + 3 * P5 and not t.a_relire(t0 + 3 * P5 + 50_000)
    maintenant = t0 + 4 * P5 + 5_000                                 # nouveau créneau clôturé il y a 5 s
    assert t.a_relire(maintenant)
    t.integrer([], maintenant)                                       # aucune bougie : trop tôt pour confirmer
    assert t.a_relire(maintenant + 60_000)
    t.integrer([], maintenant + 60_000)                              # 2e lecture : créneau sans transaction confirmé
    assert not t.a_relire(maintenant + 120_000) and t.fin_ms() == t0 + 4 * P5
    g = t.frame()
    assert len(g) == 4 and g["volume"].iloc[-1] == 0 and g["close"].iloc[-1] == g["close"].iloc[-2]
    # bougie publiée en retard pour ce créneau : remplace le créneau comblé (révision), jamais de doublon
    t.integrer(_rows(t0, 4), t0 + 5 * P5)
    assert len(t.frame()) == 4 and t.frame()["volume"].iloc[-1] == 1.0


def test_signal_sur_1500_bougies_identique_a_3000():
    """Les fenêtres les plus longues des stratégies actives tiennent dans BARRES_SIGNAL : la dernière bougie donne le
    même signal d'entrée et de sortie que sur l'historique complet (aucune perte d'information, 2× moins de calcul)."""
    from backend.core.config import load_strategy_params
    from backend.portfolio.decision import BARRES_SIGNAL
    from backend.research.synthetic import synthetic_candles
    from backend.strategies.base import build_strategies

    strs = build_strategies(load_strategy_params())
    for seed in (1, 4):
        df = synthetic_candles(3000, seed, start_ms=0)
        for fin in (2700, 2850, 3000):
            d = df.iloc[:fin]
            for s in strs:
                a, b = s.signals(d), s.signals(d.iloc[-BARRES_SIGNAL:])
                assert bool(a.entry[-1]) == bool(b.entry[-1]) and bool(a.exit[-1]) == bool(b.exit[-1]), (s.name, fin)


# ------------------------------------------- 4. réactivité en temps réel : mouvement de quelques secondes (complément)
from backend.analyse import reactif as R  # noqa: E402


def test_detecteur_ignore_le_bruit_et_signale_un_mouvement_rapide():
    r = R.Reacteur()
    t = 1_000_000_000
    rng = np.random.default_rng(1)
    px = 100.0
    evs = []
    for i in range(600):                                        # 10 min de bruit (±0,02 % par seconde)
        px *= 1 + rng.normal(0, 0.0002)
        evs.append(r.transaction("X-EUR", t + i * 1000, px, 1.0, t + i * 1000 + 30))
    assert not any(evs)                                         # aucun faux signal sur le bruit
    for k in range(1, 6):                                       # +2 % en 5 secondes
        ev = r.transaction("X-EUR", t + 600_000 + k * 1000, px * (1 + 0.004 * k), 1.0, t + 600_000 + k * 1000 + 30)
        if ev:
            break
    assert ev is not None and ev["sens"] == "hausse" and ev["motif"] == "mouvement rapide (10 s)"
    recu = ev["recu_ms"]                                        # anti-rebond : au plus 1 déclenchement par seconde
    assert r.transaction("X-EUR", recu - 30 + 500, px * 1.03, 1.0, recu + 500) is None


async def _preparer_reactif(tmp_path, reactivite: str):
    eng, clock, rest = _moteur(tmp_path, "glissante")
    eng.reactivite = reactivite
    seuils = {}
    achats = await _derouler(eng, clock, 9 * 60 + 58)            # historique chargé, aucun achat (pas de mouvement)
    assert not achats
    for mk in DEBUT_MOUVEMENT:                                  # minutes 1 min réelles du flux (chargées au démarrage)
        eng.hf.etat(mk).charger_historique(await rest.candles(mk, "1m", limit=300))
    mk = "ETH-EUR"
    base = float(rest.px[mk][rest._i()])
    seuils[mk] = base * 1.01

    def entree(info, st, df, *a, df_signal=None, **k):
        dfs = df_signal if df_signal is not None else df
        if info.market == mk and float(dfs["close"].iloc[-1]) > seuils[mk]:
            return [Proposal(mk, "acheter", "sonde", amount_quote=Decimal("10"), details={"stop": base * 0.97},
                             reasons=["mouvement détecté sur la série de décision"])]
        return [Proposal(info.market, "attendre", "-", reasons=["aucun signal d'entrée"])]
    eng.decider.evaluate_entry = entree   # type: ignore[method-assign]
    return eng, clock, rest, mk, base


def _trade(eng, clock, mk, px):
    eng.hf_transaction(mk, clock.now_ms() - 40, px, 0.5, "buy")    # horodatage échange 40 ms avant réception


async def _mouvement_de_quelques_secondes(eng, clock, rest, mk, base):
    """10:00:00 -> 10:02:20 : calme ; 10:02:20 -> 10:02:25 : +2 % ; retour au prix initial à 10:02:40."""
    while clock.now_ms() < JOUR + 10 * H + 140_000:
        _trade(eng, clock, mk, base)
        clock.advance(1000)
        if clock.now_ms() % 5_000 == 0:                         # boucle principale : toutes les 5 s (production)
            await eng.step()
    for k in range(1, 6):
        rest.force[mk] = base * (1 + 0.004 * k)
        _trade(eng, clock, mk, base * (1 + 0.004 * k))
        await eng.traiter_reactif()            # consommateur réveillé par l'événement (boucle_reactive en production)
        clock.advance(1000)
    for _ in range(15):
        _trade(eng, clock, mk, base * 1.02)
        clock.advance(1000)
    rest.force[mk] = base
    while clock.now_ms() < JOUR + 10 * H + 16 * M:              # retour au calme jusqu'après la clôture de 10:15
        _trade(eng, clock, mk, base)
        clock.advance(1000)
        if clock.now_ms() % 5_000 == 0:
            await eng.step()
            await eng.traiter_reactif()


async def test_mouvement_de_quelques_secondes_saisi_par_la_reactivite(tmp_path):
    eng, clock, rest, mk, base = await _preparer_reactif(tmp_path, "evenementielle")
    await _mouvement_de_quelques_secondes(eng, clock, rest, mk, base)
    r = eng.db.one("SELECT MIN(ts) t FROM fills WHERE side='buy' AND market=?", (mk,))
    assert r["t"] is not None
    assert JOUR + 10 * H + 140_000 < r["t"] <= JOUR + 10 * H + 146_000          # pendant le mouvement (10:02:2x)
    j = [x for x in eng._journal_reactif if x["resultat"] == "achat accepté"]
    assert j and j[0]["serie"] == "formation" and j[0]["motif"] == "mouvement rapide (10 s)"
    d = eng.db.one("SELECT details FROM decisions WHERE market=? AND accepted=1 AND action='acheter'", (mk,))
    assert '"reevaluation_immediate": true' in d["details"]
    eng.publier_reactivite()
    rv = eng.db.kv_get("reactivite")
    assert rv["latence_interne_ms"]["mediane"] < 250 and rv["latence_interne_ms"]["p95"] < 1000
    assert rv["latence_reseau_ms"]["mediane"] == 40 and rv["latence_ordre_ms"]["n"] >= 1
    # anti-enchaînement : un nouveau mouvement dans les 10 min ne déclenche aucun second achat
    n_achats = eng.db.one("SELECT COUNT(*) n FROM fills WHERE side='buy' AND market=?", (mk,))["n"]
    assert n_achats == 1


async def test_sans_reactivite_le_meme_mouvement_est_manque(tmp_path):
    eng, clock, rest, mk, base = await _preparer_reactif(tmp_path, "arret")
    await _mouvement_de_quelques_secondes(eng, clock, rest, mk, base)
    r = eng.db.one("SELECT MIN(ts) t FROM fills WHERE side='buy' AND market=?", (mk,))
    assert r["t"] is None          # clôture 1 min / 5 min après le retour du prix : le mouvement n'est plus visible


async def test_position_detenue_vendue_des_la_chute_sous_le_stop(tmp_path):
    eng, clock, rest, mk, base = await _preparer_reactif(tmp_path, "evenementielle")
    await _mouvement_de_quelques_secondes(eng, clock, rest, mk, base)
    assert mk in eng.held_positions("simulation")
    stop = float(eng.held_positions("simulation")[mk].stop)
    assert 0 < stop < base
    t_chute = clock.now_ms()
    rest.force[mk] = stop * 0.98
    # carnet WebSocket public (synchronisé) : seule source de prix entre deux relevés REST, comme en production
    from backend.market_data import ws_feed as W
    from tests.test_phase8_ws_feed import Snap
    px = stop * 0.98
    f = W.PublicBookFeed("wss://ws.bitvavo.com/v2/", Snap(bid=f"{px:.5f}", ask=f"{px * 1.0002:.5f}"), clock.now_ms)
    f.set_markets([mk])
    f.connected = True
    await f.resync(f.markets[mk])
    f.last_msg_ms = clock.now_ms()
    eng.ws_feed = f
    _trade(eng, clock, mk, px)
    eng.marquer_changements()                     # position détenue dont le prix a bougé -> priorité
    await eng.traiter_reactif()
    v = eng.db.one("SELECT MIN(ts) t FROM fills WHERE side='sell' AND market=?", (mk,))
    assert v["t"] is not None and v["t"] - t_chute < 1000                     # vendue dans la seconde
    assert any(x["resultat"] == "vente acceptée" for x in eng._journal_reactif)


def test_compose_transmet_les_interrupteurs_de_retour_au_moteur() -> None:
    """Le retour à l'ancien comportement par .env doit atteindre le conteneur du moteur (défauts = nouveau moteur)."""
    from pathlib import Path

    import yaml
    c = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose.yaml").read_text())
    env = c["services"]["engine"]["environment"]
    assert env["NELYQOR_CADENCE_DECISION"] == "${NELYQOR_CADENCE_DECISION:-glissante}"
    assert env["NELYQOR_REACTIVITE"] == "${NELYQOR_REACTIVITE:-evenementielle}"
    assert env["NELYQOR_REAL_TRADING_ALLOWED"] == "${NELYQOR_REAL_TRADING_ALLOWED:-false}"
