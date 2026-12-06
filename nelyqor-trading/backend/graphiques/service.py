"""PATCH 15b — service « graphiques » (conteneur `graphiques`) : téléchargement des historiques LONGS, ISOLÉ du moteur.

- Bougies 1 j, 4 h et 1 h depuis la PREMIÈRE cotation de chaque marché EUR ; bougies 15 min sur 180 jours.
- API PUBLIQUE de Bitvavo uniquement (aucune clé, aucun secret), avec pause entre requêtes et budget de poids.
- Réseau propre : aucun accès au moteur, à sa base, aux commandes ni à l'affichage ; une panne ou une lenteur de ce
  service n'a AUCUN effet sur le trading (le moteur ne lit jamais ces données).
- Priorité aux marchés demandés depuis l'application (fichiers déposés par l'API dans /demandes), puis aux autres.
- Bougie non clôturée jamais enregistrée ; bougie incohérente rejetée ; aucun trou comblé.

  python -m backend.graphiques.service [--une-fois] [--marches BTC-EUR,ETH-EUR]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..core.logging import get_logger
from .magasin import MARCHE_RE, SOURCE, UNITES_MS, Magasin

log = get_logger("graphiques")
LIMITE = 1440
PROFONDEUR_15M_J = 180
ORDRE = ("1d", "4h", "1h", "15m")
RESERVE_QUOTA_IP = 400   # PATCH 17 (P0) : cède le quota IP de Bitvavo au moteur principal


async def remplir(rest: Any, mag: Magasin, marche: str, unite: str, now: int, budget_req: int = 60,
                  pause_s: float = 0.1, interrompre: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Mise à jour incrémentale (vers le présent) puis remontée vers la première cotation. Reprenable.
    PATCH 17 (P0) : `interrompre()` est consulté avant chaque requête (une demande prioritaire est arrivée) ; l'état
    déjà téléchargé est enregistré et la suite reprend au cycle suivant."""
    pas = UNITES_MS[unite]
    meta = mag.meta(marche)
    m = meta.setdefault("unites", {}).setdefault(unite, {})
    premiere, derniere = mag.bornes(marche, unite)
    req = 0
    plancher = now - PROFONDEUR_15M_J * 86_400_000 if unite == "15m" else None
    cotation = (meta.get("unites", {}).get("1d") or {}).get("premiere_cotation_ms")
    # 1) vers le présent
    curseur = (derniere + pas) if derniere is not None else (now // pas * pas - LIMITE * pas)
    while curseur + pas <= now and req < budget_req and not (interrompre and interrompre()):
        fin = min(curseur + LIMITE * pas, now // pas * pas + pas)
        r = mag.ajouter(marche, unite, await rest.candles(marche, unite, limit=LIMITE, start=curseur, end=fin), now)
        m["rejetees"] = int(m.get("rejetees", 0)) + r["rejetees"]
        req += 1
        curseur = fin
        await asyncio.sleep(pause_s)
    premiere, derniere = mag.bornes(marche, unite)
    # 2) vers la première cotation
    while not m.get("historique_complet") and premiere is not None and req < budget_req \
            and not (interrompre and interrompre()):
        if plancher is not None and premiere <= plancher:
            m["historique_complet"], m["limite"] = True, f"{PROFONDEUR_15M_J} jours (volume de données)"
            break
        if unite != "1d" and cotation is not None and premiere <= cotation:
            m["historique_complet"] = True
            break
        debut = premiere - LIMITE * pas
        rows = await rest.candles(marche, unite, limit=LIMITE, start=debut, end=premiere)
        req += 1
        r = mag.ajouter(marche, unite, rows, now)
        m["rejetees"] = int(m.get("rejetees", 0)) + r["rejetees"]
        p2, _ = mag.bornes(marche, unite)
        if not rows or p2 == premiere:
            if unite == "1d" or cotation is None or debut <= cotation:
                m["historique_complet"] = True       # aucune bougie plus ancienne chez Bitvavo
            else:
                m["trou_ms"] = [debut, premiere]     # fenêtre vide avant la cotation connue : trou signalé
                premiere = debut
                continue
        premiere = p2
        await asyncio.sleep(pause_s)
    premiere, derniere = mag.bornes(marche, unite)
    if unite == "1d" and m.get("historique_complet") and premiere is not None:
        m["premiere_cotation_ms"] = premiere
    m.update({"premiere_ms": premiere, "derniere_ms": derniere, "maj_ms": int(time.time() * 1000)})
    meta["source"] = SOURCE
    mag.ecrire_meta(marche, meta)
    return {"requetes": req, **m}


def demandes(dossier: Path, mag: Magasin) -> list[str]:
    """Marchés demandés depuis l'application et pas encore servis depuis la demande (le dossier est en lecture seule)."""
    if not dossier.exists():
        return []
    out = []
    for p in sorted(dossier.iterdir(), key=lambda x: -x.stat().st_mtime):
        if MARCHE_RE.match(p.name) and p.stat().st_mtime * 1000 > int(mag.meta(p.name).get("demande_servie_ms", 0)):
            out.append(p.name)
    return out[:20]


async def servir_demandes(rest: Any, mag: Magasin, dossier_demandes: Path, deja: set[str]) -> int:
    """PATCH 17 (P0) — demandes prioritaires servies AUSSITÔT (vérifiées avant chaque requête du cycle) : une passe
    RAPIDE (une requête par unité : les 1440 dernières bougies, de quoi afficher le graphique en quelques secondes),
    puis l'historique complet de ce marché (lui-même interrompu par une demande plus récente). Avant : demandes lues
    seulement au DÉBUT d'un cycle qui pouvait durer 15 min."""
    n = 0
    while True:
        neufs = [mk for mk in demandes(dossier_demandes, mag) if mk not in deja]
        if not neufs:
            return n
        deja.update(neufs)
        nouvelle = _nouvelle_demande(dossier_demandes, mag, deja)
        for budget, interrompre in ((1, None), (60, nouvelle)):   # passe rapide de TOUS, puis historique complet
            for mk in neufs:
                for u in ORDRE:
                    try:
                        await remplir(rest, mag, mk, u, int(time.time() * 1000), budget_req=budget,
                                      interrompre=interrompre)
                    except Exception as e:  # noqa: BLE001 — un marché en échec n'arrête pas le service
                        log.warning("graphique : téléchargement en échec", extra={"data": {
                            "market": mk, "unite": u, "err": type(e).__name__}})
        for mk in neufs:
            meta = mag.meta(mk)
            meta["demande_servie_ms"] = int(time.time() * 1000)
            mag.ecrire_meta(mk, meta)
        n += len(neufs)


def _nouvelle_demande(dossier: Path, mag: Magasin, deja: set[str]) -> Callable[[], bool]:
    """Vrai dès qu'un marché demandé n'a pas encore été servi (consultation bornée : au plus une fois par 0,5 s)."""
    etat = {"t": 0.0, "v": False}

    def f() -> bool:
        if time.monotonic() - etat["t"] >= 0.5:
            etat["t"], etat["v"] = time.monotonic(), any(mk not in deja for mk in demandes(dossier, mag))
        return bool(etat["v"])
    return f


async def cycle(rest: Any, mag: Magasin, dossier_demandes: Path, marches: list[str] | None, budget_s: float) -> None:
    t0 = time.monotonic()
    if marches is None:
        tous = [m["market"] for m in await rest.markets() if m.get("quote") == "EUR" and MARCHE_RE.match(m["market"])]
    else:
        tous = marches
    vus: set[str] = set()
    for mk in tous:
        await servir_demandes(rest, mag, dossier_demandes, vus)   # priorité absolue, vérifiée avant chaque marché
        if mk in vus or time.monotonic() - t0 > budget_s:
            continue
        vus.add(mk)
        nouvelle = _nouvelle_demande(dossier_demandes, mag, vus)
        for u in ORDRE:
            if nouvelle():
                await servir_demandes(rest, mag, dossier_demandes, vus)
                nouvelle = _nouvelle_demande(dossier_demandes, mag, vus)
            try:
                await remplir(rest, mag, mk, u, int(time.time() * 1000), interrompre=nouvelle)
            except Exception as e:  # noqa: BLE001 — un marché en échec n'arrête pas le service
                log.warning("graphique : téléchargement en échec", extra={"data": {"market": mk, "unite": u,
                                                                                   "err": type(e).__name__}})
        meta = mag.meta(mk)
        meta["demande_servie_ms"] = int(time.time() * 1000)
        mag.ecrire_meta(mk, meta)
    await servir_demandes(rest, mag, dossier_demandes, vus)


def main() -> None:
    from ..market_data.bitvavo_rest import BitvavoREST

    ap = argparse.ArgumentParser()
    ap.add_argument("--une-fois", action="store_true")
    ap.add_argument("--marches", default="")
    a = ap.parse_args()
    mag = Magasin(os.environ.get("NELYQOR_GRAPHIQUES_DIR", "/graphiques"))
    dem = Path(os.environ.get("NELYQOR_GRAPHIQUES_DEMANDES", "/demandes"))
    intervalle = max(60, int(os.environ.get("NELYQOR_GRAPHIQUES_INTERVALLE_S", "300")))
    marches = a.marches.split(",") if a.marches else None

    async def boucle() -> None:
        rest = BitvavoREST(os.environ.get("NELYQOR_GRAPHIQUES_BITVAVO_URL", "https://api.bitvavo.com/v2"))  # PUBLIC
        # PATCH 17 (P0) : la limite de Bitvavo (1000 / min) est PAR ADRESSE IP, partagée avec le moteur principal ; ce
        # service s'arrête dès qu'il reste moins de 400 unités, pour laisser la priorité au moteur (réserve : 100)
        rest.budget.reserve = RESERVE_QUOTA_IP
        direct = None
        url_ws = os.environ.get("NELYQOR_GRAPHIQUES_WS_URL", "wss://ws.bitvavo.com/v2/")
        if not a.une_fois and url_ws and os.environ.get("NELYQOR_GRAPHIQUES_DIRECT", "1") != "0":
            # V2026.12 : temps réel (ticker de tous les marchés EUR, bougies en formation des graphiques consultés)
            from .direct import executer
            direct = asyncio.create_task(executer(url_ws, rest, mag.racine, dem))
        try:
            while True:
                try:
                    await cycle(rest, mag, dem, marches, budget_s=intervalle * 3)
                except Exception as e:  # noqa: BLE001
                    log.warning("graphiques : cycle en échec", extra={"data": {"err": type(e).__name__}})
                if a.une_fois:
                    return
                for _ in range(intervalle):  # réveil anticipé si une nouvelle demande arrive
                    await asyncio.sleep(1)
                    if demandes(dem, mag):
                        break
        finally:
            if direct is not None:
                direct.cancel()
            await rest.client.aclose()

    asyncio.run(boucle())


if __name__ == "__main__":
    main()
