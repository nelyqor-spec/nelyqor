"""PATCH 16 — moteur d'essai indépendant : bras isolés (méthode × 100 € / 500 €), mêmes composants que le moteur
principal, causalité, reprise après arrêt brutal, départage non alphabétique, minimum protégeable, charge."""
from __future__ import annotations

import random
import time
from decimal import Decimal as D
from pathlib import Path

import numpy as np
import pandas as pd

from backend.essai.moteur import (
    ClassementParScore,
    ContexteCausal,
    Instantane,
    Livre,
    MoteurEssai,
    ParametresBras,
    Signal,
    departage,
    instantanes_historiques,
)
from backend.market_data.models import MarketInfo

B = 15 * 60_000
T0 = 1_760_000_400_000 // B * B


def marches(n: int) -> list[MarketInfo]:
    return [MarketInfo.from_bitvavo({
        "market": f"C{i:02d}-EUR", "status": "trading", "base": f"C{i:02d}", "quote": "EUR", "pricePrecision": 6,
        "minOrderInBaseAsset": "0.01", "minOrderInQuoteAsset": "5", "maxOrderInQuoteAsset": "1000000",
        "quantityDecimals": 4, "notionalDecimals": 2, "orderTypes": ["market", "limit", "stopLoss"]}) for i in range(n)]


def bougies(n_marches: int, n: int, graine: int = 3) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(graine)
    out = {}
    for i in range(n_marches):
        c = 10 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        idx = pd.Index(T0 + np.arange(n) * B, name="ts")
        out[f"C{i:02d}-EUR"] = pd.DataFrame({"open": c, "high": c * 1.002, "low": c * 0.998, "close": c,
                                             "volume": 1000.0}, index=idx)
    return out


class Elan:
    """Méthode de test : la crypto de plus forte hausse sur 4 bougies (si > 0), stop à −5 %."""

    def __init__(self, nom: str = "elan", ecart_stop: float = 0.05) -> None:
        self.nom, self.ecart_stop = nom, ecart_stop
        self.vus: list[tuple[int, int, int]] = []

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        out = []
        for m, df in ctx.bougies.items():
            if len(df) < 5 or m not in ctx.livres:
                continue
            self.vus.append((ctx.t_ms, int(df.index.max()), int(df["recu_ms"].max())))
            r = float(df["close"].iloc[-1] / df["close"].iloc[-5] - 1)
            if r > 0:
                bid = ctx.livres[m].bid
                out.append(Signal(m, r, 60, bid * D(str(1 - self.ecart_stop)), "élan 4 bougies"))
        return out


class Jamais:
    nom = "cash"

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        return []


class Panne:
    nom = "panne"

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        raise RuntimeError("méthode défaillante")


class Horloge:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> int:
        return self.t


async def rejouer(moteur: MoteurEssai, horloge: Horloge, insts: list[Instantane]) -> None:
    for inst in insts:
        horloge.t = inst.t_ms
        await moteur.cycle(inst)


def _moteur(tmp: Path, methodes, n=6, **kw) -> tuple[MoteurEssai, Horloge]:
    h = Horloge()
    return MoteurEssai(tmp, methodes, marches(n), h, **kw), h


async def test_bras_independants_et_temoin_cash(tmp_path):
    insts = list(instantanes_historiques(bougies(6, 120)))
    mo, h = _moteur(tmp_path, [Elan(), Jamais()])
    await rejouer(mo, h, insts)
    assert set(mo.bras) == {"elan_100", "elan_500", "cash_100", "cash_500"}
    fichiers = {b.db.path if hasattr(b.db, "path") else b.dossier for b in mo.bras.values()}
    assert len(fichiers) == 4                                         # une base par bras
    for nom in ("cash_100", "cash_500"):
        b = mo.bras[nom]
        assert b.db.one("SELECT COUNT(*) n FROM fills")["n"] == 0
        assert b.bilan.valeur == b.capital                           # le cash ne bouge pas
    e1, e5 = mo.bras["elan_100"], mo.bras["elan_500"]
    assert e1.bilan.achats > 0 and e5.bilan.achats > 0
    # 10 % de la valeur : montants différents selon le capital, trésoreries indépendantes
    m1 = {r["amount_quote"] for r in e1.db.q("SELECT amount_quote FROM intents WHERE side='buy'")}
    m5 = {r["amount_quote"] for r in e5.db.q("SELECT amount_quote FROM intents WHERE side='buy'")}
    assert m1 != m5
    # chaque exécution remonte à une intention ; chaque achat accepté à sa décision
    for b in (e1, e5):
        assert b.db.one("SELECT COUNT(*) n FROM fills WHERE intent_id NOT IN (SELECT id FROM intents)")["n"] == 0
        assert all('"intent_id"' in r["details"] for r in b.db.q(
            "SELECT details FROM decisions WHERE action='acheter' AND accepted=1"))
        # trésorerie du simulateur = registre reconstruit des exécutions
        led = b._registre()
        assert abs(b.sim.available.get("EUR", D(0)) + b.sim.in_order.get("EUR", D(0))
                   - led.s.cash["EUR"]) < D("0.01")
    mo.fermer()


async def test_un_bras_en_panne_n_affecte_pas_les_autres(tmp_path):
    insts = list(instantanes_historiques(bougies(6, 80)))
    seul, h1 = _moteur(tmp_path / "a", [Elan()])
    await rejouer(seul, h1, insts)
    avec, h2 = _moteur(tmp_path / "b", [Panne(), Elan()])
    await rejouer(avec, h2, insts)
    assert avec.bras["panne_100"].bilan.erreurs == len(insts)
    for nom in ("elan_100", "elan_500"):
        assert avec.bras[nom].bilan.dict() == seul.bras[nom].bilan.dict()
    seul.fermer()
    avec.fermer()


async def test_contexte_causal_ne_voit_ni_le_futur_ni_le_non_recu(tmp_path):
    d = bougies(4, 60)
    # la bougie de 10 h 00 n'est reçue que 40 minutes après sa clôture : invisible avant
    retard = d["C01-EUR"].copy()
    retard["recu_ms"] = retard.index.to_numpy() + B
    ts_tard = int(retard.index[30])
    retard.loc[ts_tard, "recu_ms"] = ts_tard + B + 40 * 60_000
    d["C01-EUR"] = retard
    meth = Elan()
    mo, h = _moteur(tmp_path, [meth], n=4, capitaux=(100,))
    await rejouer(mo, h, list(instantanes_historiques(d)))
    vus = mo.bras["elan_100"].methode.vus                     # copie PROPRE au bras (isolation)
    assert vus and not meth.vus
    for t, ts_max, recu_max in vus:
        assert ts_max + B <= t and recu_max <= t
    mo.fermer()


async def test_invariance_au_futur(tmp_path):
    d = bougies(5, 100)
    coupe = int(next(iter(d.values())).index[70])
    tronque = {m: df[df.index <= coupe] for m, df in d.items()}
    a, ha = _moteur(tmp_path / "a", [Elan()], n=5)
    await rejouer(a, ha, list(instantanes_historiques(d)))
    b, hb = _moteur(tmp_path / "b", [Elan()], n=5)
    await rejouer(b, hb, list(instantanes_historiques(tronque)))
    lim = coupe + B
    for nom in a.bras:
        q = "SELECT market, side, amount, price FROM fills WHERE ts<=? ORDER BY ts, market, side"
        assert [tuple(r) for r in a.bras[nom].db.q(q, (lim,))] == [tuple(r) for r in b.bras[nom].db.q(q, (lim,))]
    a.fermer()
    b.fermer()


async def test_reprise_apres_arret_brutal(tmp_path):
    insts = list(instantanes_historiques(bougies(6, 120)))
    mo, h = _moteur(tmp_path, [Elan()])
    await rejouer(mo, h, insts[:60])
    avant = {n: (b._registre().s.cash["EUR"], b.db.one("SELECT COUNT(*) n FROM fills")["n"], b.meta())
             for n, b in mo.bras.items()}
    for b in mo.bras.values():
        b.db.close()                                                  # arrêt brutal : aucun nettoyage
    mo2, h2 = _moteur(tmp_path, [Elan()])
    h2.t = insts[59].t_ms
    for n, b in mo2.bras.items():
        cash, nf, meta = avant[n]
        assert b._registre().s.cash["EUR"] == cash and b.db.one("SELECT COUNT(*) n FROM fills")["n"] == nf
        assert b.meta() == meta                                       # stops mémorisés intacts
        led = b._registre()
        for sym, p in led.s.positions.items():                       # simulateur reconstruit = registre
            if p.qty > 0:
                assert b.sim.available.get(sym) == p.qty
    await rejouer(mo2, h2, insts[60:])
    for b in mo2.bras.values():
        # aucune intention resoumise, aucune exécution orpheline, stops jamais abaissés
        assert b.db.one("SELECT COUNT(*) n FROM fills WHERE intent_id NOT IN (SELECT id FROM intents)")["n"] == 0
        led = b._registre()
        assert all(p.qty >= 0 for p in led.s.positions.values())
        # position détenue : son stop ACTIF est au niveau mémorisé (reposé après reprise, jamais plus bas)
        for mk, md in b.meta().items():
            actif = b.db.one("SELECT json_extract(details,'$.trigger') t FROM intents WHERE market=? AND "
                             "order_type='stopLoss' AND status='awaitingTrigger' ORDER BY ts DESC", (mk,))
            assert actif is not None and D(actif["t"]) >= D(md["stop"]) * D("0.999")
    mo2.fermer()


def test_departage_deterministe_non_alphabetique():
    cl = ClassementParScore()
    sig = [Signal(f"C{i:02d}-EUR", 1.0, 60, D(1)) for i in range(8)]
    ctx = ContexteCausal(T0, 15, {}, {}, {}, D(100), D(100))
    ref = [s.marche for s in cl.classer(ctx, sig)]
    rng = random.Random(1)
    for _ in range(100):                                              # 100 permutations : même ordre
        p = sig[:]
        rng.shuffle(p)
        assert [s.marche for s in cl.classer(ctx, p)] == ref
    alpha = sorted(s.marche for s in sig)
    differe = sum(1 for k in range(50)
                  if [s.marche for s in cl.classer(ContexteCausal(T0 + k * B, 15, {}, {}, {}, D(1), D(1)), sig)]
                  != alpha)
    assert differe >= 45                                              # pas l'ordre alphabétique
    assert departage(T0, "A") == departage(T0, "A") != departage(T0 + B, "A")


async def test_abstention_si_minimum_protegeable_non_atteint(tmp_path):
    insts = list(instantanes_historiques(bougies(4, 80)))
    meth = Elan("large", ecart_stop=0.5)                              # stop à −50 % : 10 € ne suffisent pas
    # plafond de perte de la protection indépendante élargi pour ce test (sinon il resserre le stop à −8 %)
    mo, h = _moteur(tmp_path, [meth], n=4, params=ParametresBras(perte_max_protection=D("0.6")))
    await rejouer(mo, h, insts)
    b100, b500 = mo.bras["large_100"], mo.bras["large_500"]
    assert b100.bilan.achats == 0 and b100.bilan.abstentions.get("minimum protégeable non atteint", 0) > 0
    assert b500.bilan.achats > 0                                      # 50 € : protégeable
    mo.fermer()


async def test_charge_30_60_100_marches(tmp_path):
    mesures = {}
    for n in (30, 60, 100):
        insts = list(instantanes_historiques(bougies(n, 40)))[-5:]
        mo, h = _moteur(tmp_path / str(n), [Elan(), Jamais()], n=n,
                        params=ParametresBras(max_positions=1))
        t0 = time.perf_counter()
        await rejouer(mo, h, insts)
        mesures[n] = (time.perf_counter() - t0) / len(insts)
        assert all(b.bilan.erreurs == 0 for b in mo.bras.values())
        mo.fermer()
    assert mesures[100] < 10.0, mesures                              # 4 bras, 100 marchés : < 10 s par cycle


def test_aucun_import_par_le_moteur_principal():
    racine = Path(__file__).resolve().parents[1] / "backend"
    for f in [racine / "runner.py", *(racine / "api").rglob("*.py")]:
        assert "essai" not in "".join(ln for ln in f.read_text(encoding="utf-8").splitlines(True)
                                      if ln.lstrip().startswith(("import", "from"))), f


def test_mode_reel_inaccessible():
    src = (Path(__file__).resolve().parents[1] / "backend/essai/moteur.py").read_text(encoding="utf-8")
    assert '"simulation"' in src and '"real"' not in src and "BitvavoRest" not in src
    assert isinstance(Livre(D(1), D(1), D(1), 0), Livre)
