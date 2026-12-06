"""PATCH 16 — moteur d'essai, bout en bout : achat, surveillance, modification de la protection, vente, réentrée,
stop exécuté ; vente partielle (reliquat conservé et protégé) ; ordre UNKNOWN isolé dans son bras ; comptabilité des
exécutions et des frais vérifiée indépendamment."""
from __future__ import annotations

import json
from decimal import Decimal as D
from types import MappingProxyType

from backend.essai.moteur import ContexteCausal, Instantane, Livre, MoteurEssai, PositionVue, Signal, Sortie
from backend.essai.verification import verifier_dossier
from backend.market_data.bitvavo_rest import OrderStatusUnknown
from tests.test_patch16_moteur_essai import Horloge, marches

M = "C00-EUR"
T = 1_765_000_000_000


class Script:
    nom = "script"

    def __init__(self) -> None:
        self.achats: set[int] = set()

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        if ctx.t_ms in self.achats:
            return [Signal(M, 1.0, 60, ctx.livres[M].bid * D("0.95"), "script")]
        return []


class SortieScript:
    def __init__(self) -> None:
        self.ventes: set[int] = set()

    def evaluer(self, ctx: ContexteCausal, position: PositionVue) -> Sortie:
        return Sortie(ctx.t_ms in self.ventes, raison="script")


def inst(t: int, px: str, bids=None) -> Instantane:
    p = D(px)
    lv = Livre(p * D("0.9995"), p * D("1.0005"), D(20_000), t, tuple(bids or ()), ())
    return Instantane(t, MappingProxyType({M: lv}), MappingProxyType({}), 15)


def stops(b) -> list[tuple[str, str, D]]:
    return [(r["status"], r["amount"], D(json.loads(r["details"])["trigger"])) for r in b.db.q(
        "SELECT status, amount, details FROM intents WHERE order_type='stopLoss' ORDER BY ts, rowid")]


async def test_achat_surveillance_relevement_vente_reentree_stop(tmp_path):
    h = Horloge()
    meth, so = Script(), SortieScript()
    meth.achats = {T + 1, T + 5}
    so.ventes = {T + 4}
    mo = MoteurEssai(tmp_path / "bras", [(meth, so)], marches(1), h, capitaux=(500,))
    b = mo.bras["script_500"]

    async def pas(t, px, **k):
        h.t = t
        await mo.cycle(inst(t, px, **k))

    await pas(T + 1, "10")                                    # 1. achat + stop natif posé
    assert b.bilan.achats == 1 and b.positions(b._registre())[M].quantite > 0
    s1 = stops(b)
    assert len(s1) == 1 and s1[0][0] == "awaitingTrigger" and s1[0][2] == D("9.49525")  # −5 % du bid
    await pas(T + 2, "10")                                    # 2. surveillance : rien ne change
    assert stops(b) == s1 and b.bilan.relevements_stop == 0
    await pas(T + 3, "11")                                    # 3. hausse : protection RELEVÉE (suivi), même ordre
    s3 = stops(b)
    assert len(s3) == 1 and s3[0][2] > s1[0][2] and b.bilan.relevements_stop >= 1
    await pas(T + 4, "11")                                    # 4. vente : stop annulé d'abord, trésorerie créditée
    assert b.bilan.ventes == 1 and M not in b.positions(b._registre())
    assert [x[0] for x in stops(b)] == ["canceled"] and M not in b.meta()
    tres = b._registre().s.cash["EUR"]
    assert tres > D(500)                                      # gain sur ce trajet, frais déduits
    await pas(T + 5, "11")                                    # 5. réentrée
    assert b.bilan.achats == 2 and stops(b)[-1][0] == "awaitingTrigger"
    await pas(T + 6, "9")                                     # 6. chute : le STOP s'exécute chez l'échange simulé
    assert b.bilan.stops_executes == 1 and M not in b.positions(b._registre()) and M not in b.meta()
    assert b._sorties()[M] == T + 6
    # comptabilité : trésorerie = capital − achats − frais + ventes ; frais = 0,25 % du notionnel de chaque exécution
    fills = b.db.q("SELECT side, amount, price, fee FROM fills ORDER BY ts")
    attendu = D(500)
    for f in fills:
        notionnel = D(f["amount"]) * D(f["price"])
        assert abs(D(f["fee"]) - notionnel * D("0.0025")) < D("0.0001")
        attendu += (-notionnel if f["side"] == "buy" else notionnel) - D(f["fee"])
    assert abs(b._registre().s.cash["EUR"] - attendu) < D("0.000001")
    assert {f["side"] for f in fills} == {"buy", "sell"} and len({(f["side"], f["price"]) for f in fills}) >= 4
    # chaque achat et chaque vente acceptés sont reliés à leur intention
    for r in b.db.q("SELECT details FROM decisions WHERE action IN ('acheter','vendre') AND accepted=1"):
        assert "intent_id" in json.loads(r["details"])
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    mo.fermer()


async def test_vente_partielle_reliquat_conserve_et_protege(tmp_path):
    h = Horloge()
    meth, so = Script(), SortieScript()
    meth.achats, so.ventes = {T + 1}, {T + 2}
    mo = MoteurEssai(tmp_path / "bras", [(meth, so)], marches(1), h, capitaux=(500,))
    b = mo.bras["script_500"]
    h.t = T + 1
    await mo.cycle(inst(T + 1, "10"))
    q0 = b.positions(b._registre())[M].quantite
    h.t = T + 2                                               # carnet acheteur MINCE : 40 % seulement exécutables
    await mo.cycle(inst(T + 2, "10", bids=[(D("9.99"), (q0 * D("0.4")).quantize(D("0.0001")))]))
    reste = b.positions(b._registre())[M].quantite
    assert D(0) < reste < q0 and b.bilan.ventes_partielles == 1
    assert M in b.meta() and D(b.meta()[M]["stop"]) > 0       # méta et stop gardés pour le reliquat
    vendu = sum(D(r["amount"]) for r in b.db.q("SELECT amount FROM fills WHERE side='sell'"))
    assert vendu + reste == q0                                # seule la quantité EXÉCUTÉE est comptée
    h.t = T + 3
    so.ventes = set()
    await mo.cycle(inst(T + 3, "10"))
    actifs = [x for x in stops(b) if x[0] == "awaitingTrigger"]
    assert len(actifs) == 1 and D(actifs[0][1]) == b._registre().s.positions["C00"].qty   # stop sur le reliquat
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    mo.fermer()


async def test_unknown_isole_dans_son_bras_jamais_resoumis(tmp_path):
    h = Horloge()
    meth = Script()
    meth.achats = {T + 1, T + 2, T + 3}
    mo = MoteurEssai(tmp_path / "bras", [(meth, SortieScript())], marches(1), h)
    b1, b5 = mo.bras["script_100"], mo.bras["script_500"]

    async def boom(*a, **k):
        raise OrderStatusUnknown("réseau")

    vrai = b1.sim.get_order
    b1.sim.fail_next, b1.sim.get_order = "timeout_after_accept", boom
    for t in (T + 1, T + 2, T + 3):
        h.t = t
        await mo.cycle(inst(t, "10"))
    assert b1.sim.create_calls == 1 and b1.bilan.pause        # jamais resoumis, entrées suspendues
    assert b1.db.one("SELECT status FROM intents WHERE side='buy'")["status"] == "UNKNOWN"
    assert b5.bilan.achats == 1 and not b5.bilan.pause         # l'autre portefeuille n'est pas touché
    b1.sim.get_order = vrai                                    # l'échange répond : l'achat est retrouvé UNE fois
    h.t = T + 4
    await mo.cycle(inst(T + 4, "10"))
    assert b1.db.one("SELECT status FROM intents WHERE side='buy'")["status"] == "filled"
    assert b1.db.one("SELECT COUNT(*) n FROM intents WHERE side='buy'")["n"] == 1
    assert b1.meta()[M]["reconstituee"] is True               # protection indépendante reconstituée
    assert any(x[0] == "awaitingTrigger" for x in stops(b1))
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    mo.fermer()
