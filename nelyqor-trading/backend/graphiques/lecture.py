"""PATCH 15b — lecture des graphiques par l'API (magasin en LECTURE SEULE ; seule écriture : un fichier de demande vide)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .magasin import MARCHE_RE, SOURCE, UNITES_MS, Magasin
from .niveaux import supports_resistances

N_MAX = 1500


def demander(dossier: Path, marche: str) -> bool:
    """Dépose une demande de téléchargement prioritaire (nom = marché validé, contenu vide)."""
    if not MARCHE_RE.match(marche):
        return False
    try:
        dossier.mkdir(parents=True, exist_ok=True)
        (dossier / marche).touch()
        return True
    except OSError:
        return False


def servir(mag: Magasin, dossier_demandes: Path, marche: str, unite: str, fin: int | None = None, n: int = 300,
           now_ms: int | None = None) -> dict[str, Any]:
    if not MARCHE_RE.match(marche) or unite not in UNITES_MS:
        raise ValueError("paramètre invalide")
    now = now_ms or int(time.time() * 1000)
    n = max(10, min(N_MAX, int(n)))
    meta = mag.meta(marche)
    mu = (meta.get("unites") or {}).get(unite) or {}
    bougies = mag.lire(marche, unite, fin, n)
    if not bougies:
        demander(dossier_demandes, marche)
        return {"marche": marche, "unite": unite, "disponible": False, "bougies": [],
                "note": "historique pas encore téléchargé : demande prioritaire transmise au service des graphiques "
                        "(réessayer dans une minute)."}
    pas = UNITES_MS[unite]
    retard = now - (bougies[-1][0] + pas)
    if fin is None and retard > 3 * pas:
        demander(dossier_demandes, marche)
    premiere = mu.get("premiere_ms")
    return {
        "marche": marche, "unite": unite, "devise": "EUR", "disponible": True, "bougies": bougies,
        "source": meta.get("source") or SOURCE, "maj_ms": mu.get("maj_ms"),
        "premiere_ms": premiere, "derniere_ms": mu.get("derniere_ms"),
        "premiere_cotation_ms": ((meta.get("unites") or {}).get("1d") or {}).get("premiere_cotation_ms"),
        "historique_complet": bool(mu.get("historique_complet")), "limite": mu.get("limite"),
        "plus_ancien_disponible": bool(premiere is not None and bougies[0][0] > premiere),
        "rejetees": int(mu.get("rejetees", 0)),
        "en_retard": fin is None and retard > 3 * pas,
        "retard_ms": max(0, retard) if fin is None else None,
        "niveaux": supports_resistances(bougies),
        "note": "Bougies CLÔTURÉES uniquement (la bougie en formation n'est pas affichée). Aucune bougie reconstituée : "
                "un trou dans les données reste un trou. Prix en euros (marché -EUR), aucune conversion.",
    }
