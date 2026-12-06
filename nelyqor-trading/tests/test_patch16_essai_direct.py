"""PATCH 16 — service du moteur d'essai en direct, contre un faux Bitvavo PUBLIC en mémoire (mêmes formats) :
cycles complets, 14 bras simultanés, 21 horizons, fraîcheur, carnets refusés, révisions, reprise après arrêt,
vérification indépendante des bases."""
from __future__ import annotations

import json
import math
from decimal import Decimal as D
from typing import Any

from backend.essai.direct import CacheBougies, ServiceEssai
from backend.essai.methodes import Hasard, catalogue
from backend.essai.moteur import SortieStopEtDuree
from backend.essai.verification import verifier_dossier

MIN = 60_000
T0 = 1_765_000_000_000 // (15 * MIN) * (15 * MIN) + 2 * MIN
MARCHES = ("BTC-EUR", "ETH-EUR", "SOL-EUR", "ADA-EUR")
BASES = {"BTC-EUR": 80_000.0, "ETH-EUR": 3_000.0, "SOL-EUR": 150.0, "ADA-EUR": 0.8}


def prix(m: str, minute: int) -> float:
    k = (MARCHES.index(m) if m in MARCHES else sum(map(ord, m)) % 11) + 1
    return BASES.get(m, 10.0 + k) * math.exp(0.02 * math.sin(minute / (97 + 13 * k)) + 0.004 * math.sin(minute / (7.3 * k)))


class FauxBitvavo:
    def __init__(self, horloge: Any, marches: tuple[str, ...] = MARCHES) -> None:
        self.h = horloge
        self.marches = marches
        self.appels: dict[str, int] = {}
        self.mode_livre = "normal"
        self.revision: tuple[str, int] | None = None

    def _compte(self, k: str) -> None:
        self.appels[k] = self.appels.get(k, 0) + 1

    async def markets(self) -> list[dict[str, Any]]:
        self._compte("markets")
        return [{"market": m, "base": m.split("-")[0], "quote": "EUR", "status": "trading", "pricePrecision": 5,
                 "minOrderInBaseAsset": "0.00001", "minOrderInQuoteAsset": "5", "maxOrderInQuoteAsset": "1000000",
                 "quantityDecimals": 8, "notionalDecimals": 2, "orderTypes": ["market", "limit", "stopLoss"]}
                for m in self.marches] + [{"market": "XLM-EUR", "base": "XLM", "quote": "EUR", "status": "trading"}]

    async def candles(self, m: str, iv: str, limit: int = 1440, start: int | None = None,
                      end: int | None = None) -> list[list[Any]]:
        self._compte(f"candles_{iv}")
        pas = MIN if iv == "1m" else 15 * MIN
        now = self.h()
        fin = min(end or now, now) // pas * pas                     # inclut la bougie EN COURS (à exclure)
        debut = max(start or 0, fin - (limit - 1) * pas)
        out = []
        for ts in range(fin, debut - 1, -pas):
            a = ts // MIN
            ps = [prix(m, a + i) for i in range(pas // MIN + 1)]
            c = ps[-1] * (1.01 if self.revision == (m, ts) else 1.0)
            out.append([ts, f"{ps[0]:.6f}", f"{max(ps):.6f}", f"{min(ps) * 0.999:.6f}", f"{c:.6f}", "12.5"])
        return out[:limit]

    async def book(self, m: str, depth: int = 25) -> dict[str, Any]:
        self._compte("book")
        p = prix(m, self.h() // MIN)
        bids = [[f"{p * (1 - 0.0004 * (i + 1)):.6f}", f"{500 / p:.8f}"] for i in range(depth)]
        asks = [[f"{p * (1 + 0.0004 * (i + 1)):.6f}", f"{500 / p:.8f}"] for i in range(depth)]
        if self.mode_livre == "croise":
            bids, asks = asks, bids
        ts = self.h() - (3_600_000 if self.mode_livre == "perime" else 200)
        return {"market": m, "nonce": 1, "bids": bids, "asks": asks, "timestamp": ts}


class Horloge:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> int:
        return self.t


def _service(tmp_path, h, methodes=None):
    rest = FauxBitvavo(h)
    svc = ServiceEssai(tmp_path, rest, horloge=h, univers=MARCHES, methodes=methodes)
    return svc, rest


async def test_cycles_complets_quatorze_bras_et_21_horizons(tmp_path):
    h = Horloge()
    svc, rest = _service(tmp_path, h)
    await svc.demarrer()
    assert len(svc.moteur.bras) == 14 and "XLM-EUR" not in svc.marches
    for _ in range(6):
        h.t += MIN
        await svc.cycle()
    etat = json.loads((tmp_path / "etat.json").read_text())
    assert etat["simulation"] is True and etat["trading_reel"] is False
    assert etat["mesures"]["cycles"] == 6 and etat["mesures"]["erreurs_source"] == 0
    assert len(etat["bras"]) == 14 and all(b["erreurs"] == 0 for b in etat["bras"])
    assert etat["nb_horizons"] == 21 and len(etat["horizons"]["ETH-EUR"]) == 21
    dispo = [v for v in etat["horizons"]["ETH-EUR"].values() if v["rendement"] is not None]
    assert len(dispo) == 21                                    # 1 min -> 24 h : tous calculés en direct
    assert all(v <= 1_000 for v in etat["fraicheur_livres_ms"].values())
    assert etat["mesures"]["memoire_max_mo"] > 0 and etat["mesures"]["decision_ms_p95"] is not None
    assert etat["mesures"]["collecte_ms_p95"] is not None and etat["mesures"]["age_livre_max_ms_p95"] <= 1_000
    analyses = [b for b in etat["bras"] if not b["nom"].startswith("CASH")]
    assert all(1 <= b["evaluations"] <= 6 for b in etat["bras"]) and all(b["signaux"] >= 0 for b in analyses)
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    svc.fermer()


async def test_bougie_en_cours_exclue_premiere_reception_et_revision(tmp_path):
    h = Horloge()
    svc, rest = _service(tmp_path, h, methodes=[])
    await svc.demarrer()
    await svc.cycle()
    cache = CacheBougies(svc.db)
    df = cache.cadre("ETH-EUR", "1m")
    assert int(df.index.max()) + MIN <= h.t                    # jamais la bougie en cours
    assert len(df) >= 1_440
    recu0 = int(df["recu_ms"].iloc[-5])
    h.t += 2 * MIN
    cible = int(df.index[-1])
    rest.revision = ("ETH-EUR", cible)                          # la source révise une bougie déjà reçue
    await svc.cycle()
    df2 = cache.cadre("ETH-EUR", "1m")
    assert int(df2["recu_ms"].loc[int(df.index[-5])]) == recu0  # première réception conservée
    assert int(df2["recu_ms"].loc[cible]) == h.t and svc.mesures["revisions_bougies"] >= 1
    svc.fermer()


async def test_carnet_perime_ou_croise_jamais_utilise_pour_acheter(tmp_path):
    h = Horloge()
    meth = (Hasard(q=1.0, exclure=()), SortieStopEtDuree(60))
    svc, rest = _service(tmp_path, h, methodes=[meth])
    await svc.demarrer()
    rest.mode_livre = "perime"
    h.t = T0 // (15 * MIN) * (15 * MIN) + 15 * MIN + MIN        # juste après une clôture : le témoin veut acheter
    await svc.cycle()
    b = svc.moteur.bras["HASARD_100"]
    assert b.bilan.achats == 0 and b.bilan.abstentions.get("carnet périmé", 0) >= 1
    rest.mode_livre = "croise"
    h.t += MIN
    inst = await svc.cycle()
    assert inst.livres == {}                                    # carnets croisés refusés à la source
    assert b.bilan.achats == 0
    rest.mode_livre = "normal"
    h.t += MIN
    await svc.cycle()
    assert b.bilan.achats == 1                                  # données saines : l'achat a lieu
    svc.fermer()


async def test_reprise_apres_arret_sans_recharger_ni_dupliquer(tmp_path):
    h = Horloge()
    meth = (Hasard(q=1.0, exclure=()), SortieStopEtDuree(240))
    svc, rest = _service(tmp_path, h, methodes=[meth])
    await svc.demarrer()
    h.t = T0 // (15 * MIN) * (15 * MIN) + 15 * MIN + MIN
    await svc.cycle()
    b = svc.moteur.bras["HASARD_500"]
    assert b.bilan.achats == 1
    avant = (b.db.one("SELECT COUNT(*) n FROM fills")["n"], b.meta())
    svc.fermer()                                                # arrêt (les ordres simulés en mémoire sont perdus)
    h.t += MIN
    svc2, rest2 = _service(tmp_path, h, methodes=[meth])
    await svc2.demarrer()
    b2 = svc2.moteur.bras["HASARD_500"]
    assert (b2.db.one("SELECT COUNT(*) n FROM fills")["n"], b2.meta()) == avant
    await svc2.cycle()
    assert rest2.appels.get("candles_1m", 0) <= len(MARCHES) * 2   # incrémental : pas de rechargement complet
    assert b2.bilan.achats == 1                                 # compteur conservé ; position détenue : aucun doublon
    assert b2.db.one("SELECT COUNT(*) n FROM intents WHERE side='buy'")["n"] == 1
    actif = b2.db.one("SELECT COUNT(*) n FROM intents WHERE order_type='stopLoss' AND status='awaitingTrigger'")
    assert actif["n"] == 1                                      # protection reposée une seule fois
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    svc2.fermer()


def test_catalogue_sans_variante_rejetee():
    noms = [m.nom for m, _ in catalogue()]
    assert noms == ["M1", "M2", "MS_court", "MS_pre", "MS_moyen", "HASARD", "CASH"]
    assert D("0.08") > 0


# ------------------------------------------------------------------ version officielle : persistance et surveillance
async def test_compteurs_conserves_apres_redemarrage(tmp_path):
    h = Horloge()
    meth = (Hasard(q=1.0, exclure=()), SortieStopEtDuree(240))
    svc, _ = _service(tmp_path, h, methodes=[meth])
    await svc.demarrer()
    h.t = T0 // (15 * MIN) * (15 * MIN) + 15 * MIN + MIN
    await svc.cycle()
    b = svc.moteur.bras["HASARD_500"]
    avant = (b.bilan.achats, b.bilan.evaluations, b.bilan.signaux, dict(b.bilan.abstentions))
    assert avant[0] == 1 and b.bilan.demarrages == 1
    depuis = b.bilan.depuis_ms
    svc.fermer()
    h.t += MIN
    svc2, _ = _service(tmp_path, h, methodes=[meth])
    await svc2.demarrer()
    b2 = svc2.moteur.bras["HASARD_500"]
    assert (b2.bilan.achats, b2.bilan.evaluations, b2.bilan.signaux, dict(b2.bilan.abstentions)) == avant
    assert b2.bilan.demarrages == 2 and b2.bilan.depuis_ms == depuis      # rien n'est remis à zéro
    await svc2.cycle()
    etat = json.loads((tmp_path / "etat.json").read_text())
    e = next(x for x in etat["bras"] if x["nom"] == "HASARD_500")
    assert e["achats"] == 1 and e["demarrages"] == 2
    svc2.fermer()


class SuiviFaux:
    def __init__(self) -> None:
        self.prix: dict[str, tuple[D, D]] = {}

    def frais(self, m, t, max_ms=2_000):
        return self.prix.get(m)


async def test_surveillance_a_la_seconde_stop_et_suivi_sans_requete_inutile(tmp_path, monkeypatch):
    h = Horloge()
    meth = (Hasard(q=1.0, exclure=()), SortieStopEtDuree(240))
    svc, rest = _service(tmp_path, h, methodes=[meth])
    await svc.demarrer()
    h.t = T0 // (15 * MIN) * (15 * MIN) + 15 * MIN + MIN
    await svc.cycle()
    b = svc.moteur.bras["HASARD_500"]
    (m,) = b.detenus()
    stop0 = D(b.meta()[m]["stop"])
    svc.suivi = SuiviFaux()
    px = prix(m, h.t // MIN)
    # 1) prix WS frais, loin du stop et sans hausse : AUCUN carnet demandé
    svc.suivi.prix[m] = (D(str(px)) * D("0.9995"), D(str(px)) * D("1.0005"))
    livres_avant = rest.appels.get("book", 0)
    h.t += 1_000
    assert await svc.surveiller_une_fois() == 0 and rest.appels.get("book", 0) == livres_avant
    # 2) hausse : le suivi relève le stop dans la seconde (carnet complet lu pour ce seul marché)
    import tests.test_patch16_essai_direct as mod
    base = mod.prix
    monkeypatch.setattr(mod, "prix", lambda mm, a: base(mm, a) * (1.03 if mm == m else 1.0))
    svc.suivi.prix[m] = (D(str(px * 1.03)) * D("0.9995"), D(str(px * 1.03)) * D("1.0005"))
    h.t += 1_000
    assert await svc.surveiller_une_fois() == 1
    assert D(b.meta()[m]["stop"]) > stop0 and b.bilan.relevements_stop >= 1
    # 3) chute sous le stop : exécuté par la SURVEILLANCE, sans attendre le cycle de 60 s
    monkeypatch.setattr(mod, "prix", lambda mm, a: base(mm, a) * (0.80 if mm == m else 1.0))
    svc.suivi.prix[m] = (D(str(px * 0.80)), D(str(px * 0.801)))
    h.t += 1_000
    assert await svc.surveiller_une_fois() == 1
    assert b.bilan.stops_executes == 1 and m not in b.detenus() and m not in b.meta()
    assert svc.mesures["surveillances_ws"] == 2 and b.bilan.surveillances == 2
    pb, _ = verifier_dossier(tmp_path)
    assert pb == []
    svc.fermer()


async def test_surveillance_repli_rest_sans_flux_websocket(tmp_path):
    h = Horloge()
    meth = (Hasard(q=1.0, exclure=()), SortieStopEtDuree(240))
    svc, rest = _service(tmp_path, h, methodes=[meth])
    svc.repli_s = 3600.0
    await svc.demarrer()
    assert await svc.surveiller_une_fois() == 0                       # aucune position : rien à surveiller
    h.t = T0 // (15 * MIN) * (15 * MIN) + 15 * MIN + MIN
    await svc.cycle()
    n = rest.appels.get("book", 0)
    assert await svc.surveiller_une_fois() == 1                       # sans WebSocket : carnet REST du marché détenu
    assert await svc.surveiller_une_fois() == 0                       # puis espacé (repli_s), jamais en rafale
    assert rest.appels["book"] == n + 1 and svc.mesures["surveillances_rest"] == 1
    svc.fermer()
