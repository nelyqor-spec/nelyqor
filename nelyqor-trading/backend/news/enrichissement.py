"""Enrichissement des actualités pour l'affichage : français, pertinence, doublons, obsolescence, impact potentiel,
fiabilité et résumé court. AFFICHAGE SEULEMENT : le moteur de trading ne lit jamais ces données.

Règles transparentes, affichées dans l'application :
- PERTINENCE : une actualité est gardée si elle cite une crypto ou un terme propre aux cryptomonnaies ; les
  communiqués officiels macroéconomiques (taux, inflation) sont gardés comme « contexte » ; le reste est écarté.
- DOUBLONS : deux articles dont les titres partagent au moins 60 % de leurs mots significatifs sont regroupés
  (le plus ancien est gardé, les éditeurs sont cumulés).
- OBSOLESCENCE : écartée si la date de PUBLICATION déclarée a plus de 72 h, même si le robot vient de la recevoir.
- IMPACT POTENTIEL (haussier, baissier, neutre, indéterminé) : déduit de mots-clés d'ÉVÉNEMENTS (piratage, faillite,
  radiation, poursuite → baissier ; ETF approuvé, cotation, adoption → haussier ; analyse, avis, récapitulatif →
  neutre). Signaux contradictoires ou absents → indéterminé. Ce n'est ni une prévision ni un conseil, et aucun
  niveau de confiance n'est attribué.
- FIABILITÉ : « source officielle » (domaine vérifié) et « corroborée par N éditeurs indépendants » sont deux
  constats distincts ; une source unique est signalée comme telle.
- RÉSUMÉ : 2 à 4 lignes construites UNIQUEMENT à partir du titre et de l'extrait traduits et des constats calculés ;
  sans traduction valide, pas de résumé (le texte original reste affiché, signalé).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from .langue import detecter
from .traduction import Cache, Traducteur, traduire_textes

HORIZON_PUBLICATION_MS = 72 * 3_600_000
SEUIL_DOUBLON = 0.6

CRYPTO_TERMES = ("bitcoin", "btc", "crypto", "ethereum", "ether", "blockchain", "stablecoin", "token", "jeton", "defi",
                 "nft", "altcoin", "solana", "xrp", "ripple", "dogecoin", "binance", "coinbase", "bitvavo", "mica",
                 "satoshi", "web3", "staking", "mining", "minage", "wallet", "portefeuille", "cbdc", "usdt", "usdc",
                 "tether", "plateforme d'échange", "halving")
MACRO_TERMES = ("taux", "rate", "inflation", "fomc", "monetary", "monétaire", "interest", "intérêt")

# (code, libellé de la règle, fragments en minuscules sans accents) — anglais et français
BAISSIER = [
    ("piratage", "piratage ou vol de fonds", ("hack", "exploit", "stolen", "drained", "pirat", "vol de", "volés",
                                             "siphon")),
    ("faillite", "faillite ou insolvabilité", ("bankrupt", "insolven", "faillite", "chapter 11", "liquidation judic")),
    ("radiation", "radiation ou suspension d'une cotation", ("delist", "suspend", "radiation", "retrait de la cote",
                                                            "halts trading", "halts withdrawals",
                                                            "gel des retraits")),
    ("justice", "poursuite, fraude ou sanction", ("sues", "lawsuit", "charged", "fraud", "indicted", "poursuit",
                                                 "plainte", "fraude", "amende", "fine ", "fined", "sanction")),
    ("interdiction", "interdiction ou restriction", ("ban ", "bans ", "banned", "interdi", "crackdown")),
]
HAUSSIER = [
    ("etf", "approbation ou lancement d'un ETF, entrées de capitaux", ("etf approv", "approves etf", "approved etf",
                                                                       "approves spot", "approved the first",
                                                                       "etf launch", "launches etf", "etf inflow",
                                                                       "approuve l'etf", "etf approuv",
                                                                       "approbation de l'etf", "entrées record")),
    ("cotation", "nouvelle cotation sur une plateforme", ("binance lists", "coinbase lists", "kraken lists",
                                                          "bitvavo lists", "okx lists", "binance will list",
                                                          "coinbase will list", "listing on binance",
                                                          "listing on coinbase", "listed on coinbase",
                                                          "listed on binance", "nouvelle cotation", "cotation sur")),
    ("adoption", "adoption par une entreprise ou un État", ("adopts", "adoption of", "legal tender", "integrates",
                                                           "adopte", "cours légal", "réserve stratégique",
                                                           "strategic reserve")),
    ("mise_a_jour", "mise à niveau du réseau activée", ("upgrade goes live", "mainnet launch", "upgrade activated",
                                                        "mise à niveau activée", "lancement du mainnet")),
]
NEUTRE = [
    ("analyse", "analyse, avis ou récapitulatif sans événement", ("analysis", "opinion", "explained", "what to know",
                                                                  "price prediction", "weekly recap", "recap",
                                                                  "analyse", "tribune", "point marché",
                                                                  "ce qu'il faut savoir", "prévision de prix")),
]
IMPACTS = ("haussier", "baissier", "neutre", "indetermine")
IMPACT_LIB = {"haussier": "haussier", "baissier": "baissier", "neutre": "neutre", "indetermine": "indéterminé"}
REGLES = {
    "langue": "Titres et extraits traduits automatiquement en français par un moteur LOCAL (aucun service payant, "
              "aucun texte envoyé à un tiers). Une traduction qui ne conserve pas les nombres ou paraît incohérente "
              "est rejetée : l'original est alors affiché, signalé.",
    "pertinence": "Gardées : actualités qui citent une crypto ou un terme propre aux cryptomonnaies ; communiqués "
                  "officiels macroéconomiques en « contexte ». Écartées : doublons (titres semblables à 60 %) et "
                  "articles publiés il y a plus de 72 h.",
    "impact": "Impact POTENTIEL déduit de mots-clés d'événements : piratage, faillite, radiation, poursuite, "
              "interdiction → baissier ; ETF approuvé, cotation, adoption, mise à niveau → haussier ; analyse ou avis "
              "→ neutre ; sinon ou si contradictoire → indéterminé. Ni prévision ni conseil.",
    "importance": "« Élevée » : source officielle, au moins 3 éditeurs indépendants, ou thème majeur. « Moyenne » : "
                  "2 éditeurs, ou une crypto citée. Sinon « faible ». Aucun niveau de confiance n'est attribué.",
    "fiabilite": "« Source officielle » (domaine vérifié) et « corroborée par N éditeurs indépendants » sont deux "
                 "constats distincts ; une source unique est signalée comme non corroborée.",
    "influence": "Les actualités n'influencent AUCUNE décision de trading : affichage seulement.",
}


def _plain(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def _has(text: str, frags: tuple[str, ...]) -> bool:
    return any(_plain(f) in text for f in frags)


def impact(textes: list[str]) -> tuple[str, str]:
    """(impact, explication) à partir des textes ORIGINAUX et traduits."""
    t = " " + _plain(" ".join(x for x in textes if x)) + " "
    bas = [(c, lib) for c, lib, f in BAISSIER if _has(t, f)]
    hau = [(c, lib) for c, lib, f in HAUSSIER if _has(t, f)]
    neu = [(c, lib) for c, lib, f in NEUTRE if _has(t, f)]
    if bas and hau:
        return "indetermine", ("signaux contradictoires (" + bas[0][1] + " ; " + hau[0][1] + ") : impact indéterminé")
    if bas:
        return "baissier", f"événement de type « {bas[0][1]} » : pression baissière possible sur les cryptos citées"
    if hau:
        return "haussier", f"événement de type « {hau[0][1]} » : soutien possible des cryptos citées"
    if neu:
        return "neutre", f"{neu[0][1]} : pas d'effet direct attendu"
    return "indetermine", "aucun événement caractérisé par les règles : impact indéterminé"


def pertinence(c: dict[str, Any]) -> str:
    t = " " + _plain(" ".join(str(c.get(k) or "") for k in ("titre", "extrait"))) + " "
    if c.get("cryptos") or any(re.search(r"\b" + re.escape(_plain(w)) + r"\b", t) for w in CRYPTO_TERMES):
        return "crypto"
    if c.get("officiel") and any(_plain(w) in t for w in MACRO_TERMES):
        return "contexte"
    return "hors_sujet"


_STOP = set("the a an of and to in on for with by at from is are as its le la les un une des du de et en au aux pour "
            "sur par avec dans".split())


def _mots(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", _plain(t)) if len(w) > 2 and w not in _STOP}


def similarite(a: str, b: str) -> float:
    x, y = _mots(a), _mots(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def dedoublonner(cards: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    gardees: list[dict[str, Any]] = []
    n = 0
    for c in sorted(cards, key=lambda c: c.get("recu_ms") or c.get("date_ms") or 0):
        dup = next((g for g in gardees if similarite(g["titre"], c["titre"]) >= SEUIL_DOUBLON), None)
        if dup is None:
            gardees.append(dict(c))
            continue
        n += 1
        eds = list(dict.fromkeys([*(dup.get("editeurs") or []), *(c.get("editeurs") or [])]))[:6]
        dup["editeurs"] = eds
        dup["cryptos"] = sorted(set(dup.get("cryptos") or []) | set(c.get("cryptos") or []))[:12]
        dup["officiel"] = bool(dup.get("officiel") or c.get("officiel"))
    return gardees, n


def fiabilite(c: dict[str, Any]) -> dict[str, Any]:
    n = len(c.get("editeurs") or [])
    off = bool(c.get("officiel"))
    if off and n >= 2:
        lib = f"Source officielle, corroborée par {n} éditeurs indépendants"
    elif off:
        lib = "Source officielle"
    elif n >= 2:
        lib = f"Corroborée par {n} éditeurs indépendants (aucune source officielle)"
    else:
        lib = "Source unique, non corroborée"
    return {"officiel": off, "editeurs_independants": n, "libelle": lib}


def _phrases(t: str, n: int) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", t or "") if p.strip()]
    return parts[:n]


def resume(titre_fr: str | None, extrait_fr: str | None, cryptos: list[str], imp: str, expl: str,
           fia: dict[str, Any]) -> list[str] | None:
    """2 à 4 lignes, uniquement à partir des textes traduits et des constats calculés ; None sans traduction."""
    if not titre_fr:
        return None
    lignes = []
    corps = _phrases(extrait_fr or "", 2)
    if corps and similarite(corps[0], titre_fr) < 0.8:
        lignes.append(" ".join(corps)[:280])
    else:
        lignes.append(titre_fr[:280])
    if cryptos:
        lignes.append("Cryptos concernées : " + ", ".join(cryptos[:6]) + ".")
    lignes.append(f"Impact potentiel {IMPACT_LIB[imp]} — {expl}.")
    lignes.append(fia["libelle"] + ".")
    return lignes[:4]


def _langue_texte(texte: str, defaut: str) -> str:
    from .traduction import anglais_residuel

    lg = detecter(texte)
    if lg == "inconnue":
        lg = defaut
    if lg == "fr" and anglais_residuel(texte):
        lg = "en"
    return lg


def enrichir(feed: dict[str, Any], traducteur: Traducteur | None, cache: Cache | None, now_ms: int,
             budget_s: float = 120.0) -> dict[str, Any]:
    """Feed de `build_feed` -> feed d'affichage en français. Ne lève jamais pour une carte isolée."""
    cartes = list(feed.get("actualites") or [])
    n_in = len(cartes)
    obsoletes = [c for c in cartes if c.get("date_type", "").startswith("publication")
                 and isinstance(c.get("date_ms"), int) and now_ms - c["date_ms"] > HORIZON_PUBLICATION_MS]
    cartes = [c for c in cartes if c not in obsoletes]
    for c in cartes:
        c["pertinence"] = pertinence(c)
    hors = [c for c in cartes if c["pertinence"] == "hors_sujet"]
    cartes = [c for c in cartes if c["pertinence"] != "hors_sujet"]
    cartes, n_dup = dedoublonner(cartes)
    import time as _t

    t0 = _t.monotonic()
    stats = {"traduit": 0, "cache": 0, "original_fr": 0, "indisponible": 0, "rejetee": 0, "en_attente": 0,
             "langue_non_prise_en_charge": 0}
    out = []
    for c in cartes:
        titre, extrait = str(c.get("titre") or ""), str(c.get("extrait") or "")
        langue = detecter(f"{titre}. {extrait}")
        # PATCH 7 : langue évaluée PAR TEXTE (un titre français suivi d'un extrait anglais, ou l'inverse, donnait une
        # carte mélangée) ; un texte « français » qui contient des phrases anglaises est traité comme anglais
        lt, le = _langue_texte(titre, langue), _langue_texte(extrait, langue)
        reste = max(0.0, budget_s - (_t.monotonic() - t0))
        tr = (traduire_textes([titre], lt, traducteur, cache, budget_s=reste)
              + traduire_textes([extrait], le, traducteur, cache, budget_s=max(0.0, budget_s - (_t.monotonic() - t0))))
        t_fr, e_fr = tr[0]["fr"], tr[1]["fr"]
        statut = tr[0]["statut"]
        stats[statut] = stats.get(statut, 0) + 1
        imp, expl = impact([titre, extrait, t_fr or "", e_fr or ""])
        fia = fiabilite(c)
        importance = c.get("importance", "faible")
        if c["pertinence"] == "contexte" and importance == "elevee":
            importance = "moyenne"
        date_pub = c.get("date_ms") if str(c.get("date_type", "")).startswith("publication") else None
        out.append({
            **c, "importance": importance, "langue": langue, "titre_original": titre, "extrait_original": extrait,
            "titre_fr": t_fr, "extrait_fr": e_fr if e_fr else None,
            "traduction": {"statut": statut, "statut_extrait": tr[1]["statut"],
                           "moteur": traducteur.moteur if traducteur is not None and statut == "traduit" else
                           ("cache local" if statut == "cache" else None),
                           "raison": tr[0].get("raison")},
            "impact": imp, "impact_explication": expl, "fiabilite": fia,
            "date_publication_ms": date_pub, "date_recuperation_ms": c.get("recu_ms"),
            "resume_fr": resume(t_fr, e_fr, list(c.get("cryptos") or []), imp, expl, fia),
        })
    rang = {"elevee": 0, "moyenne": 1, "faible": 2}
    out.sort(key=lambda c: (rang.get(c["importance"], 3), -(c.get("date_ms") or 0)))
    if cache is not None:
        cache.purge()
    return {**feed, "actualites": out, "n": len(out), "regles": REGLES,
            "filtrage": {"recues": n_in, "obsoletes": len(obsoletes), "hors_sujet": len(hors), "doublons": n_dup,
                         "affichees": len(out)},
            "traduction": {**stats, "moteur": traducteur.moteur if traducteur is not None else None,
                           "disponible": traducteur is not None}}
