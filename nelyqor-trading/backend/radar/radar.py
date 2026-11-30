"""PATCH 14 — Opportunity Radar : nouvelles cryptos, cotations à venir, projets sous surveillance (24 h/24).

Méthodes de collecte AUTORISÉES uniquement (aucun contournement, aucun scraping de pages protégées) :
- API PUBLIQUES OFFICIELLES des plateformes (sans clé) : listes de marchés et leur état — Bitvavo /v2/markets,
  Binance /api/v3/exchangeInfo, Coinbase Exchange /products, Kraken /0/public/AssetPairs, Crypto.com
  /exchange/v1/public/get-instruments. Un marché qui APPARAÎT (ou passe en pré-ouverture / enchère) est une cotation
  CONFIRMÉE par la plateforme elle-même : fiabilité « officielle » ;
- actualités déjà collectées par le service (flux RSS des médias et blogs officiels ; Google News non intégré) :
  une annonce de cotation y est « officielle » seulement si elle vient du domaine de la plateforme, sinon « presse » ;
  tout le reste est « rumeur » (jamais utilisé pour trader) ;
- CoinGecko (API publique gratuite, débit limité) : capitalisation et offre en circulation / totale / maximale, si
  disponible. Aucune donnée n'est inventée : un champ inconnu reste « non disponible ».
NON disponible sans accès payant ou autorisé : X (Twitter) — son API n'est pas gratuite ; calendriers de déblocage de
jetons (« unlocks ») — aucune source gratuite fiable. Ces champs sont publiés comme « non disponible ».

Première exécution : les marchés existants servent de RÉFÉRENCE (ils ne sont pas « nouveaux »). Débits : une requête par
plateforme toutes les 5 min au plus ; respect des limites publiques de chaque API.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

PLATEFORMES: dict[str, str] = {
    "bitvavo": "https://api.bitvavo.com/v2/markets",
    "binance": "https://api.binance.com/api/v3/exchangeInfo?permissions=SPOT",
    "coinbase": "https://api.exchange.coinbase.com/products",
    "kraken": "https://api.kraken.com/0/public/AssetPairs",
    "cryptocom": "https://api.crypto.com/exchange/v1/public/get-instruments",
}
DOMAINES_OFFICIELS = {"bitvavo": ("bitvavo.com",), "binance": ("binance.com",), "coinbase": ("coinbase.com",),
                      "kraken": ("kraken.com",), "cryptocom": ("crypto.com",)}
COINGECKO = "https://api.coingecko.com/api/v3/coins/markets?vs_currency=eur&symbols={}"
_SYM = re.compile(r"^[A-Z0-9]{2,12}$")
_ANNONCE = re.compile(r"\b(will list|to list|lists|listing of|adds?|launch(?:es|ing)? trading for)\b", re.I)
_TICKER = re.compile(r"\(([A-Z0-9]{2,10})\)|\b([A-Z0-9]{3,10})\b(?= ?(?:token|coin|USDT|/))")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})(?:[: ]?(?:UTC)?)", re.I)
STABLES = {"USDT", "USDC", "EUR", "USD", "DAI", "FDUSD", "TUSD", "EURC", "BUSD", "GBP"}

Fetch = Callable[[str], Any]


# ------------------------------------------------------------------ analyse des réponses (formats documentés)
def bases(plateforme: str, d: Any) -> dict[str, str]:
    """{symbole de base: état} à partir de la réponse publique de la plateforme (état normalisé)."""
    out: dict[str, str] = {}
    try:
        if plateforme == "bitvavo":
            for m in d:
                out[str(m["base"]).upper()] = {"trading": "ouvert", "auction": "imminent"}.get(m.get("status"), "autre")
        elif plateforme == "binance":
            for s in d.get("symbols", []):
                st = {"TRADING": "ouvert", "PRE_TRADING": "imminent"}.get(s.get("status"), "autre")
                b = str(s["baseAsset"]).upper()
                if out.get(b) != "ouvert":
                    out[b] = st
        elif plateforme == "coinbase":
            for p in d:
                st = "imminent" if p.get("auction_mode") or p.get("status") == "auction" else (
                    "ouvert" if p.get("status") == "online" and not p.get("trading_disabled") else "autre")
                b = str(p["base_currency"]).upper()
                if out.get(b) != "ouvert":
                    out[b] = st
        elif plateforme == "kraken":
            for v in (d.get("result") or {}).values():
                ws = str(v.get("wsname") or "")
                b = ws.split("/")[0].upper() if "/" in ws else str(v.get("base", "")).upper()
                b = {"XBT": "BTC", "XDG": "DOGE"}.get(b, b)
                if b and out.get(b) != "ouvert":
                    out[b] = "ouvert" if v.get("status", "online") == "online" else "autre"
        elif plateforme == "cryptocom":
            for i in (d.get("result") or {}).get("data", []):
                if i.get("inst_type") == "CCY_PAIR":
                    b = str(i.get("base_ccy") or "").upper()
                    if b and out.get(b) != "ouvert":
                        out[b] = "ouvert" if i.get("tradable", True) else "autre"
    except (KeyError, TypeError, AttributeError):
        return {}
    return {k: v for k, v in out.items() if _SYM.match(k) and k not in STABLES}


def fiabilite(url: str, plateforme: str | None) -> str:
    host = re.sub(r"^https?://", "", url or "").split("/")[0].lower()
    if plateforme and any(host == d or host.endswith("." + d) for d in DOMAINES_OFFICIELS.get(plateforme, ())):
        return "officielle"
    return "presse" if host else "rumeur"


def annonces(articles: list[dict[str, Any]], maintenant_ms: int) -> list[dict[str, Any]]:
    """Annonces de cotation dans les titres d'actualités (déjà collectées). Jamais d'invention : symbole, plateforme
    et date ne sont retenus que s'ils figurent explicitement dans le texte."""
    out = []
    for a in articles:
        titre = str(a.get("titre_original") or a.get("titre") or "")
        if not _ANNONCE.search(titre):
            continue
        plat = next((p for p, n in (("binance", "Binance"), ("coinbase", "Coinbase"), ("kraken", "Kraken"),
                                    ("cryptocom", "Crypto.com"), ("bitvavo", "Bitvavo")) if n.lower() in titre.lower()),
                    None)
        syms = [x for t in _TICKER.findall(titre) for x in t if x and x not in STABLES]
        if not plat or not syms:
            continue
        url = str(a.get("url") or "")
        m = _DATE.search(titre + " " + str(a.get("extrait_original") or ""))
        lancement = None
        if m:
            try:
                lancement = int(time.mktime(time.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}", "%Y-%m-%d %H:%M"))
                                - time.timezone) * 1000
            except ValueError:
                lancement = None
        out.append({"symbole": syms[0], "plateforme": plat, "type": "annonce", "fiabilite": fiabilite(url, plat),
                    "source": a.get("source") or "actualités", "url": url, "titre": titre[:200],
                    "detecte_ms": int(a.get("date_ms") or maintenant_ms), "lancement_ms": lancement})
    return out


def evaluer(c: dict[str, Any], sur_bitvavo: bool, marche: dict[str, Any] | None) -> dict[str, Any]:
    """Risque, confiance et potentiel : ÉCHELLES EXPÉRIMENTALES non calibrées, avec leurs raisons."""
    raisons = []
    conf = {"officielle": 70, "presse": 40, "rumeur": 10}[c["fiabilite"]]
    raisons.append(f"source {c['fiabilite']}")
    risque = 70
    if c["type"] in ("nouvelle", "imminente"):
        raisons.append("cotation récente : liquidité et prix non établis (volatilité extrême, risque de chute brutale)")
        risque = 80
    if marche and marche.get("capitalisation_eur"):
        cap = marche["capitalisation_eur"]
        risque -= 10 if cap > 1e9 else 0
        raisons.append(f"capitalisation ≈ {cap / 1e6:.0f} M€ (CoinGecko)")
    else:
        raisons.append("capitalisation, tokenomics et déblocages : non disponibles (aucune source gratuite fiable)")
    if c["fiabilite"] == "rumeur":
        raisons.append("rumeur : jamais utilisée pour trader (risque de manipulation)")
    return {**c, "disponible_bitvavo": sur_bitvavo, "donnees_marche": marche, "risque": min(95, risque),
            "confiance": conf, "potentiel": "indéterminé", "incertitude": "très élevée", "raisons": raisons}


# ------------------------------------------------------------------ cycle
def cycle(etat_path: Path, sortie: Path, fetch: Fetch, articles: list[dict[str, Any]],
          maintenant_ms: int | None = None) -> dict[str, Any]:
    now = maintenant_ms or int(time.time() * 1000)
    etat = json.loads(etat_path.read_text()) if etat_path.exists() else {"plateformes": {}, "evenements": []}
    sources: dict[str, Any] = {}
    nouveaux: list[dict[str, Any]] = []
    actuels: dict[str, dict[str, str]] = {}
    for plat, url in PLATEFORMES.items():
        try:
            b = bases(plat, fetch(url))
            if not b:
                raise ValueError("réponse vide ou format inattendu")
            actuels[plat] = b
            sources[plat] = {"ok": True, "maj_ms": now, "marches": len(b)}
        except Exception as err:  # noqa: BLE001 — une source indisponible n'arrête pas les autres
            sources[plat] = {"ok": False, "maj_ms": now, "erreur": type(err).__name__}
            continue
        avant = etat["plateformes"].get(plat)
        if avant is None:
            continue  # première lecture : référence, rien n'est « nouveau »
        for sym, st in b.items():
            if st in ("ouvert", "imminent") and avant.get(sym) not in ("ouvert", "imminent") or \
                    (st == "ouvert" and avant.get(sym) == "imminent"):
                nouveaux.append({"symbole": sym, "plateforme": plat,
                                 "type": "imminente" if st == "imminent" else "nouvelle", "fiabilite": "officielle",
                                 "source": f"API publique {plat}", "url": url, "detecte_ms": now, "lancement_ms": None,
                                 "titre": f"{sym} {'en pré-ouverture' if st == 'imminent' else 'coté'} sur {plat}"})
    for plat, b in actuels.items():
        etat["plateformes"][plat] = b
    nouveaux += annonces(articles, now)
    vus = {(e["symbole"], e["plateforme"], e["type"]) for e in etat["evenements"]}
    bitvavo = actuels.get("bitvavo") or etat["plateformes"].get("bitvavo") or {}
    for c in nouveaux:
        if (c["symbole"], c["plateforme"], c["type"]) in vus:
            continue
        etat["evenements"].append(evaluer(c, bitvavo.get(c["symbole"]) == "ouvert", None))
    etat["evenements"] = [e for e in etat["evenements"] if now - int(e["detecte_ms"]) < 30 * 86_400_000][-500:]
    for e in etat["evenements"]:
        e["disponible_bitvavo"] = bitvavo.get(e["symbole"]) == "ouvert"
    # capitalisation / offre (CoinGecko, gratuit, une requête groupée par cycle) ; ambiguïté de symbole signalée
    manque = [e for e in etat["evenements"] if e.get("donnees_marche") is None][:20]
    if manque:
        try:
            rows = fetch(COINGECKO.format(",".join(sorted({e["symbole"].lower() for e in manque}))))
            par: dict[str, dict[str, Any]] = {}
            for r in rows if isinstance(rows, list) else []:
                k = str(r.get("symbol", "")).upper()
                if k and (k not in par or (r.get("market_cap") or 0) > (par[k].get("capitalisation_eur") or 0)):
                    par[k] = {"capitalisation_eur": r.get("market_cap"), "offre_circulante": r.get("circulating_supply"),
                              "offre_totale": r.get("total_supply"), "offre_max": r.get("max_supply"),
                              "nom": r.get("name"), "source": "CoinGecko (correspondance par symbole : peut être ambiguë)"}
            for e in manque:
                if e["symbole"] in par:
                    e.update(evaluer({k: e[k] for k in ("symbole", "plateforme", "type", "fiabilite", "source", "url",
                                                        "detecte_ms", "lancement_ms", "titre") if k in e},
                                     e["disponible_bitvavo"], par[e["symbole"]]))
            sources["coingecko"] = {"ok": True, "maj_ms": now}
        except Exception as ex:  # noqa: BLE001
            sources["coingecko"] = {"ok": False, "maj_ms": now, "erreur": type(ex).__name__}
    etat_path.write_text(json.dumps(etat))
    sortie_d = {"genere_ms": now, "sources": sources,
                "cotations": sorted(etat["evenements"], key=lambda e: -int(e["detecte_ms"])),
                "non_disponible": ["X (Twitter) : API non gratuite", "déblocages de jetons : aucune source gratuite fiable"],
                "regles": "Officielle = API ou domaine de la plateforme ; presse = média ; rumeur = jamais utilisée pour trader. "
                          "Risque, confiance : échelles expérimentales non calibrées ; potentiel : indéterminé sans preuves."}
    tmp = sortie.with_suffix(".tmp")
    tmp.write_text(json.dumps(sortie_d, ensure_ascii=False))
    os.replace(tmp, sortie)
    return sortie_d


def http_fetch(url: str) -> Any:  # pragma: no cover - réseau (service news)
    import httpx
    r = httpx.get(url, timeout=20.0, headers={"User-Agent": "nelyqor-radar/1.0"}, follow_redirects=True)
    r.raise_for_status()
    if len(r.content) > 20_000_000:
        raise ValueError("réponse trop volumineuse")
    return r.json()
