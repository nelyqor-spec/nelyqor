"""PATCH 23 (complément) — Étude de RÉACTIVITÉ sur TRANSACTIONS PUBLIQUES RÉELLES Bitvavo (laboratoire).

Question : réagir à chaque transaction (événementiel) plutôt qu'à intervalle fixe (1 s, 5 s, 15 s, 60 s) détecte-t-il
plus tôt les mouvements de quelques secondes, et cela produit-il un meilleur résultat NET après frais ?

Matière : transactions publiques RÉELLES (`/{marché}/trades`, aucune clé, poids 5, pagination par `end`). Elles sont
rejouées dans l'ordre chronologique dans le VRAI détecteur du moteur (`backend.analyse.reactif.Reacteur`), sans aucune
modification de ses seuils. Aucune donnée future : à l'instant t, seules les transactions horodatées ≤ t sont connues.

Configurations :
- evenementiel : la détection est évaluée à CHAQUE transaction reçue (comportement du moteur) ;
- 1_s, 5_s, 15_s, 60_s : la même détection n'est évaluée qu'aux frontières de 1, 5, 15 ou 60 secondes.

Règle de transaction PRÉ-ENREGISTRÉE (laboratoire, aucune optimisation, identique pour toutes les configurations) :
- entrée sur détection « hausse » ; décision effective 250 ms après la détection (objectif médian de latence interne) ;
  prix d'entrée = première transaction réelle à/après cet instant, + glissement 0,10 % + demi-écart 0,05 % ;
- sortie à la première de : stop −1,0 %, détection « baisse », durée 5 min ; prix = première transaction réelle à/après
  la décision (+ 250 ms), − glissement et demi-écart ; frais preneur 0,25 % par ordre ;
- une position à la fois par marché ; pas de nouvel achat dans les 10 min suivant un achat (anti-enchaînement).
Cette règle ne représente PAS le moteur (qui décide avec ses stratégies et sa garde statistique) : elle mesure la valeur
brute du déclencheur selon la fréquence d'évaluation.

Mesures : déclenchements, délai de détection par rapport à l'événementiel, mouvements rapides (|variation 10 s| ≥ 1 %)
détectés dans les 10 s, transactions, faux signaux (transaction nette < 0), résultat net, perte maximale (cumul),
temps CPU et mémoire. Validation chronologique : premiers 60 % de la période / 40 % suivants (aucun réglage).

  python scripts/etude_reactivite.py --telecharger --markets BTC-EUR,ETH-EUR --jours 7 --out etude_reactivite.json
  python scripts/etude_reactivite.py --synthetique     (test du protocole, aucune conclusion financière)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.analyse.reactif import Reacteur  # noqa: E402

CONFIGS: dict[str, int] = {"evenementiel": 0, "1_s": 1, "5_s": 5, "15_s": 15, "60_s": 60}
LATENCE_MS = 250
FRAIS = 0.0025
GLISSEMENT = 0.001
DEMI_ECART = 0.0005
STOP = -0.01
DUREE_MS = 5 * 60_000
ANTI_ENCHAINEMENT_MS = 10 * 60_000
RAPIDE = 0.01
PART_CHOIX = 0.6
MARCHES = "BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LINK-EUR,AVAX-EUR"


class ReacteurPeriodique(Reacteur):
    """Même détecteur ; la détection n'est évaluée que lorsque `actif` est vrai (frontières de période)."""

    actif = True

    def _detecter(self, mk, e, sec, recu_ms, ts_ms):  # type: ignore[no-untyped-def]
        return super()._detecter(mk, e, sec, recu_ms, ts_ms) if self.actif else None

    def verifier(self, mk: str, t_ms: int) -> dict[str, Any] | None:
        e = self.marches.get(mk)
        if e is None or e.px is None:
            return None
        return super()._detecter(mk, e, t_ms // 1000, t_ms, t_ms)


# --------------------------------------------------------------------------------------------- téléchargement
async def telecharger(marche: str, jours: float, dossier: Path, pause: float, budget_s: float) -> Path:
    from backend.market_data.bitvavo_rest import BitvavoREST
    dossier.mkdir(parents=True, exist_ok=True)
    f = dossier / f"{marche}.npz"
    if f.exists():
        return f
    rest = BitvavoREST()
    fin = int(time.time() * 1000)
    debut = fin - int(jours * 86_400_000)
    vus: set[str] = set()
    ts: list[int] = []
    px: list[float] = []
    q: list[float] = []
    cote: list[int] = []
    curseur, t0, requetes = fin, time.time(), 0
    try:
        while curseur > debut and time.time() - t0 < budget_s:
            # Bitvavo exige moins de 24 h entre start et end : fenêtre glissante d'au plus 23 h sous le curseur
            debut_fenetre = max(debut, curseur - 23 * 3_600_000)
            lot = await rest.public_trades(marche, limit=1000, start=debut_fenetre, end=curseur)
            requetes += 1
            if not lot:
                if debut_fenetre <= debut:
                    break
                curseur = debut_fenetre          # aucune transaction dans cette fenêtre : fenêtre précédente
                continue
            nouveaux = [x for x in lot if x["id"] not in vus]
            for x in nouveaux:
                vus.add(x["id"])
                ts.append(int(x["timestamp"]))
                px.append(float(x["price"]))
                q.append(float(x["amount"]))
                cote.append(1 if x.get("side") == "buy" else -1)
            mini = min(int(x["timestamp"]) for x in lot)
            curseur = mini if nouveaux and mini < curseur else mini - 1
            if pause:
                await asyncio.sleep(pause)
    finally:
        await rest.client.aclose()
    o = np.argsort(np.array(ts, dtype="int64"), kind="stable")
    np.savez_compressed(f, ts=np.array(ts, dtype="int64")[o], px=np.array(px)[o], q=np.array(q)[o],
                        cote=np.array(cote, dtype="int8")[o], debut=debut, fin=fin, complet=curseur <= debut,
                        requetes=requetes)
    print(f"{marche}: {len(ts)} transactions, {requetes} requêtes, couverture complète={curseur <= debut}", flush=True)
    return f


def synthetique(graine: int, jours: float) -> dict[str, np.ndarray]:
    """Marche aléatoire avec sauts occasionnels de quelques secondes (test du protocole uniquement)."""
    r = np.random.default_rng(graine)
    n = int(jours * 86_400 * 2)
    dt = r.exponential(500, n).astype("int64") + 1
    ts = 1_700_000_000_000 + np.cumsum(dt)
    rend = r.normal(0, 0.0003, n)
    sauts = r.random(n) < 2e-5
    for i in np.flatnonzero(sauts):
        rend[i:i + 10] += r.choice([-1, 1]) * 0.002
    return {"ts": ts, "px": 100 * np.exp(np.cumsum(rend)), "q": r.exponential(0.5, n), "cote": np.ones(n, "int8")}


# --------------------------------------------------------------------------------------------- rejeu
def prix_a(ts: np.ndarray, px: np.ndarray, t_ms: int) -> tuple[int, float] | None:
    i = int(np.searchsorted(ts, t_ms, side="left"))
    return (int(ts[i]), float(px[i])) if i < len(ts) else None


def rejouer(mk: str, d: dict[str, np.ndarray], periode_s: int) -> dict[str, Any]:
    """Rejoue les transactions dans le détecteur à la fréquence demandée ; renvoie détections et transactions."""
    ts, px, q = d["ts"], d["px"], d["q"]
    rea = ReacteurPeriodique()
    rea.actif = periode_s == 0
    pas = periode_s * 1000
    detections: list[tuple[int, str, float]] = []
    c0 = time.process_time()
    prochaine = (int(ts[0]) // pas + 1) * pas if pas else 0
    derniere = int(ts[0])
    for i in range(len(ts)):
        t = int(ts[i])
        if pas:
            # frontières écoulées avant cette transaction : la détection voit l'état connu à la frontière
            while prochaine <= t:
                if prochaine - derniere <= 120_000:
                    ev = rea.verifier(mk, prochaine)
                    if ev:
                        detections.append((prochaine, ev["sens"], ev["prix"]))
                    prochaine += pas
                else:   # marché inactif depuis plus de 2 min : rien de nouveau à évaluer jusqu'à cette transaction
                    prochaine = max(prochaine + pas, (t // pas) * pas + pas)
        ev = rea.transaction(mk, t, float(px[i]), float(q[i]), t)
        derniere = t
        if ev:
            detections.append((t, ev["sens"], ev["prix"]))
    cpu = time.process_time() - c0
    return {"detections": detections, "cpu_s": cpu, "transactions_lues": int(len(ts))}


def trader(d: dict[str, np.ndarray], detections: list[tuple[int, str, float]]) -> list[dict[str, Any]]:
    ts, px = d["ts"], d["px"]
    out: list[dict[str, Any]] = []
    libre_a = -10**15
    dernier_achat = -10**15
    baisses = [t for t, s, _ in detections if s == "baisse"]
    j = 0
    for t, sens, _ in detections:
        if t < libre_a:
            continue
        if sens != "hausse" or t - dernier_achat < ANTI_ENCHAINEMENT_MS:
            continue
        e = prix_a(ts, px, t + LATENCE_MS)
        if e is None:
            break
        t_e, p_e = e
        p_entree = p_e * (1 + GLISSEMENT + DEMI_ECART)
        dernier_achat = t
        # sortie : première condition rencontrée
        i0 = int(np.searchsorted(ts, t_e, side="right"))
        i1 = int(np.searchsorted(ts, t_e + DUREE_MS, side="right"))
        fenetre = px[i0:i1]
        sortie_t, motif = t_e + DUREE_MS, "durée"
        stop_idx = np.flatnonzero(fenetre <= p_e * (1 + STOP))
        if len(stop_idx):
            sortie_t, motif = int(ts[i0 + stop_idx[0]]), "stop"
        while j < len(baisses) and baisses[j] <= t_e:
            j += 1
        if j < len(baisses) and baisses[j] < sortie_t:
            sortie_t, motif = baisses[j], "baisse détectée"
        s = prix_a(ts, px, sortie_t + LATENCE_MS)
        if s is None:
            break
        p_sortie = s[1] * (1 - GLISSEMENT - DEMI_ECART)
        net = (p_sortie * (1 - FRAIS)) / (p_entree * (1 + FRAIS)) - 1
        out.append({"t": t, "entree": p_entree, "sortie": p_sortie, "net": net, "motif": motif, "fin": s[0]})
        libre_a = s[0]
    return out


def mouvements_rapides(d: dict[str, np.ndarray]) -> list[int]:
    """Instants (ms) où la variation sur 10 s atteint ±1 % (au plus un par minute)."""
    ts, px = d["ts"], d["px"]
    j = 0
    out: list[int] = []
    for i in range(len(ts)):
        while ts[j] < ts[i] - 10_000:
            j += 1
        if abs(math.log(px[i] / px[j])) >= RAPIDE and (not out or ts[i] - out[-1] > 60_000):
            out.append(int(ts[i]))
    return out


def resumer(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"transactions": 0, "net_total": 0.0, "moyenne": None, "faux_signaux": 0, "perte_max": 0.0}
    r = np.array([x["net"] for x in trades])
    cum = np.cumsum(r)
    pic = np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]
    return {"transactions": len(r), "net_total": float(r.sum()), "moyenne": float(r.mean()),
            "faux_signaux": int((r < 0).sum()), "taux_faux": float((r < 0).mean()),
            "perte_max": float((pic - cum).max()),
            "motifs": {m: sum(1 for x in trades if x["motif"] == m) for m in ("stop", "baisse détectée", "durée")}}


def etudier(donnees: dict[str, dict[str, np.ndarray]]) -> dict[str, Any]:
    res: dict[str, Any] = {"configs": {}, "marches": {}}
    rapides = {mk: mouvements_rapides(d) for mk, d in donnees.items()}
    ref: dict[str, list[int]] = {}
    for nom, per in CONFIGS.items():
        tout: list[dict[str, Any]] = []
        choix: list[dict[str, Any]] = []
        jugement: list[dict[str, Any]] = []
        n_det, cpu, delais, capt, n_rapides = 0, 0.0, [], 0, 0
        for mk, d in donnees.items():
            r = rejouer(mk, d, per)
            dets = r["detections"]
            n_det += len(dets)
            cpu += r["cpu_s"]
            t_dets = np.array([t for t, _, _ in dets], dtype="int64")
            if per == 0:
                ref[mk] = [t for t, _, _ in dets]
            else:
                for t0 in ref.get(mk, []):
                    k = int(np.searchsorted(t_dets, t0, side="left"))
                    if k < len(t_dets) and t_dets[k] - t0 <= 60_000:
                        delais.append((t_dets[k] - t0) / 1000)
            for t0 in rapides[mk]:
                n_rapides += 1
                k = int(np.searchsorted(t_dets, t0 - 10_000, side="left"))
                if k < len(t_dets) and t_dets[k] <= t0 + 10_000:
                    capt += 1
            tr = trader(d, dets)
            tout += tr
            coupe = int(d["ts"][0] + PART_CHOIX * (d["ts"][-1] - d["ts"][0]))
            choix += [x for x in tr if x["t"] < coupe]
            jugement += [x for x in tr if x["t"] >= coupe]
        res["configs"][nom] = {
            "periode_s": per, "declenchements": n_det, "cpu_s": round(cpu, 2),
            "cpu_us_par_transaction": round(cpu / max(1, sum(len(d["ts"]) for d in donnees.values())) * 1e6, 2),
            "delai_vs_evenementiel_s": ({"mediane": float(np.median(delais)), "p95": float(np.percentile(delais, 95)),
                                         "n": len(delais)} if delais else None),
            "mouvements_rapides": n_rapides, "rapides_detectes_10s": capt,
            "total": resumer(tout), "choix": resumer(choix), "jugement": resumer(jugement)}
        print(f"{nom:13s} décl={n_det:6d} rapides {capt}/{n_rapides} trades={len(tout):4d} "
              f"net_total={res['configs'][nom]['total']['net_total']:+.4f} jugement="
              f"{res['configs'][nom]['jugement']['net_total']:+.4f} cpu={cpu:.1f}s", flush=True)
    res["rss_mo"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    res["marches"] = {mk: {"transactions": int(len(d["ts"])), "debut_ms": int(d["ts"][0]), "fin_ms": int(d["ts"][-1]),
                           "mouvements_rapides": len(rapides[mk])} for mk, d in donnees.items()}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--jours", type=float, default=7)
    ap.add_argument("--telecharger", action="store_true")
    ap.add_argument("--pause", type=float, default=0.35, help="pause entre requêtes (poids 5 : ≤ 170 req/min)")
    ap.add_argument("--budget-s", type=float, default=900, help="temps maximal de téléchargement par marché")
    ap.add_argument("--dossier", default=os.environ.get("NELYQOR_TRADES", str(ROOT / "data" / "trades")))
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    donnees: dict[str, dict[str, np.ndarray]] = {}
    meta: dict[str, Any] = {"source": "synthétique (test du protocole, AUCUNE conclusion)" if a.synthetique
                            else "transactions publiques réelles Bitvavo", "jours": a.jours}
    if a.synthetique:
        donnees = {f"SYN{i}": synthetique(i, a.jours) for i in range(2)}
    else:
        for mk in [m.strip() for m in a.markets.split(",") if m.strip()]:
            f = Path(a.dossier) / f"{mk}.npz"
            if a.telecharger:
                f = asyncio.run(telecharger(mk, a.jours, Path(a.dossier), a.pause, a.budget_s))
            if not f.exists():
                print(f"{mk}: aucune donnée", flush=True)
                continue
            z = np.load(f)
            if len(z["ts"]) < 100:
                continue
            donnees[mk] = {k: z[k] for k in ("ts", "px", "q", "cote")}
            meta.setdefault("couverture", {})[mk] = {"complete": bool(z["complet"]), "requetes": int(z["requetes"])}
    if not donnees:
        print("Aucune donnée : étude impossible (aucun résultat inventé).")
        return 2
    res = etudier(donnees)
    res["meta"] = meta
    res["regle"] = {"latence_ms": LATENCE_MS, "frais": FRAIS, "glissement": GLISSEMENT, "demi_ecart": DEMI_ECART,
                    "stop": STOP, "duree_ms": DUREE_MS, "anti_enchainement_ms": ANTI_ENCHAINEMENT_MS}
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps({k: {kk: v[kk] for kk in ("declenchements", "delai_vs_evenementiel_s", "rapides_detectes_10s",
                                               "mouvements_rapides", "cpu_us_par_transaction")}
                      | {"total": v["total"], "jugement": v["jugement"]}
                      for k, v in res["configs"].items()}, ensure_ascii=False, indent=1))
    print("RSS (Mo)", res["rss_mo"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
