"""Flux d'actualités pour l'onglet « Actualités » : groupes d'observations récents -> fiches d'affichage.

Règle absolue : rien n'est inventé.
- Titre, source, lien, date et extrait viennent de l'article tel que collecté (texte nettoyé par `events.safety`).
- Cryptos concernées et thèmes viennent des dictionnaires transparents de `events.lexicon` (mots-clés, tickers).
- L'impact potentiel suit une règle explicite et affichée : « négatif » seulement pour les thèmes de risque avéré
  (piratage, faillite, radiation/suspension) ; sinon « indéterminé ». Aucun « positif » ni « neutre » n'est déduit
  tant qu'aucune règle n'a été validée : le champ existe, mais n'est jamais rempli par supposition.
- L'importance suit une règle explicite (source officielle, nombre d'éditeurs indépendants, thème de risque).
- L'« analyse du robot » est la liste des constats réellement calculés : corroboration, source officielle, rumeur,
  article recyclé, reprise d'agence. Aucun score de confiance, aucune prévision de prix.
- Un groupe signalé pour tentative d'injection de texte est écarté.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..events import journal
from ..events.hygiene import assess, group
from ..events.model import Event
from ..events.safety import safe_url

HORIZON_MS = 72 * 3600 * 1000
MAX_ITEMS = 120
NEGATIVE_THEMES = ("piratage", "faillite", "radiation")
HIGH_THEMES = (*NEGATIVE_THEMES, "reglementation", "etf")
THEME_LABELS = {"piratage": "piratage", "faillite": "faillite", "radiation": "radiation / suspension",
                "etf": "ETF", "reglementation": "réglementation"}
RULES = {
    "impact": "« Négatif » si l'article relève d'un thème de risque avéré (piratage, faillite, radiation ou "
              "suspension) ; sinon « indéterminé ». Aucun impact positif ou neutre n'est déduit automatiquement "
              "tant qu'une règle n'a pas été validée.",
    "importance": "« Élevée » : source officielle, au moins 3 éditeurs indépendants, ou thème majeur (risque, "
                  "réglementation, ETF). « Moyenne » : 2 éditeurs, ou une crypto citée. Sinon « faible ».",
    "influence": "Les actualités n'influencent AUCUNE décision de trading : affichage seulement.",
}


def _https(url: str | None) -> str | None:
    u = safe_url(url) if url else None
    return u if u and u.startswith("https://") else None


def _date(e: Event) -> tuple[int, str]:
    if e.published_ms and "date_future" not in e.flags and e.published_ms <= e.received_ms + 600_000:
        return e.published_ms, ("publication (jour seulement)" if e.date_precision == "jour" else "publication")
    return e.received_ms, "réception par le robot"


def card(cluster: list[Event], as_of_ms: int) -> dict[str, Any] | None:
    a = assess(cluster, as_of_ms)
    if a is None or a.injection:
        return None
    obs = sorted((e for e in cluster if e.received_ms <= as_of_ms), key=lambda e: e.received_ms)
    rep = next((e for e in obs if _https(e.url)), obs[0])
    themes = sorted({c for e in obs for c in e.categories})
    assets = sorted({x.upper() for e in obs for x in e.assets})
    publishers = []
    for e in obs:
        k = e.agency or e.publisher
        if k and k not in publishers:
            publishers.append(k)
    date_ms, date_kind = _date(rep)
    neg = [t for t in themes if t in NEGATIVE_THEMES]
    impact = "negatif" if neg else "indetermine"
    if a.official or a.n_publishers >= 3 or any(t in HIGH_THEMES for t in themes):
        importance = "elevee"
    elif a.n_publishers == 2 or assets:
        importance = "moyenne"
    else:
        importance = "faible"
    constats = []
    if a.n_publishers >= 2:
        constats.append(f"Reprise par {a.n_publishers} éditeurs indépendants")
    elif a.n_publishers == 1:
        constats.append("Une seule source à ce stade (non corroborée)")
    if a.official:
        constats.append("Confirmée par une source officielle")
    if a.rumor:
        constats.append("Termes de rumeur, sans confirmation officielle")
    if a.recycled:
        constats.append("Article déjà vu auparavant (recyclé)")
    if rep.agency and rep.agency != rep.publisher:
        constats.append(f"Reprise d'une dépêche ({rep.agency})")
    if neg:
        constats.append("Thème de risque : " + ", ".join(THEME_LABELS[t] for t in neg))
    return {
        "id": a.cluster, "titre": rep.title, "url": _https(rep.url), "source": rep.agency or rep.publisher or rep.source,
        "editeurs": publishers[:6], "date_ms": date_ms, "date_type": date_kind,
        "recu_ms": a.first_received_ms, "cryptos": assets[:12], "themes": [THEME_LABELS.get(t, t) for t in themes],
        "extrait": rep.summary or "", "impact": impact, "importance": importance,
        "analyse": constats, "officiel": a.official, "rumeur": a.rumor,
    }


def build_feed(data_dir: Path, now_ms: int, horizon_ms: int = HORIZON_MS, limit: int = MAX_ITEMS) -> dict[str, Any]:
    since = now_ms - horizon_ms
    obs = [e for e in journal.load_observations(data_dir, since) if e.received_ms <= now_ms]
    cards = [c for evs in group(obs).values() if (c := card(evs, now_ms)) is not None]
    cards.sort(key=lambda c: c["date_ms"], reverse=True)
    state = journal.load_state(data_dir)
    return {"genere_ms": now_ms, "horizon_h": horizon_ms // 3_600_000, "n": len(cards[:limit]),
            "actualites": cards[:limit], "regles": RULES,
            "sources_actives": len(state.get("sources_amorcees") or [])}


def write_feed(feed: dict[str, Any], path: Path) -> None:
    """Écriture atomique (l'API lit le fichier sur un volume en lecture seule)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(path)
