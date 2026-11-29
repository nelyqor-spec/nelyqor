"""Traduction automatique anglais -> français des actualités, LOCALE et gratuite (aucun abonnement, aucune clé).

Moteur : modèle de traduction neuronale libre « Argos Translate » anglais -> français (paquet `translate-en_fr`,
architecture Transformer au format CTranslate2, segmentation SentencePiece), exécuté sur le processeur du serveur par
les bibliothèques libres `ctranslate2` et `sentencepiece` (requirements.lock). Aucun texte n'est envoyé à un service
tiers.

Dépendance externe unique : le fichier du modèle, téléchargé UNE fois par le service `news` depuis le dépôt public
d'Argos Open Tech (`MODEL_URL`), puis conservé sur son volume. Son empreinte sha256 est VÉRIFIÉE avant toute
utilisation (`MODEL_SHA256`) ; un fichier différent est refusé. Si le dépôt est injoignable, les actualités restent
affichées en langue originale, marquées « traduction indisponible », et le téléchargement est retenté plus tard.
Miroir possible : variable NELYQOR_MODELE_TRADUCTION_URL (même empreinte exigée).

Garanties (« ne rien inventer ») :
- cache persistant (SQLite) : un texte déjà traduit n'est jamais retraduit ;
- contrôle de fidélité de chaque traduction : nombres et montants conservés, longueur plausible, pas de boucle de
  répétition, pas de texte vide ; une traduction qui échoue au contrôle est REJETÉE (l'original est affiché) ;
- aucune exception ne remonte au service : une panne du moteur laisse le texte original, signalé comme tel.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..core.logging import get_logger

log = get_logger("traduction")

MODEL_NAME = "translate-en_fr-1_9"
MODEL_URL = "https://argos-net.com/v1/translate-en_fr-1_9.argosmodel"
# Empreinte du paquet officiel (mesurée par le workflow nelyqor-traduction sur le fichier publié par Argos Open Tech).
MODEL_SHA256_EPINGLEE = "3a65ed83364f4e7b06e30f9dd823db1934899ed3ce839e63f46dc7b09dc797b4"  # 65 472 327 octets
MODEL_SHA256 = os.environ.get("NELYQOR_MODELE_TRADUCTION_SHA256", MODEL_SHA256_EPINGLEE)
MODEL_MAX_BYTES = 300 * 1024 * 1024
RETRY_AFTER_S = 6 * 3600
MOTEUR = "argos-translate en→fr 1.9 (local, CTranslate2)"
# PATCH 7 : contrôles renforcés (termes protégés, anglais résiduel, typographie) -> anciennes entrées retraduites
CACHE_VERSION = "v2"


class Traducteur(Protocol):
    moteur: str

    def traduire(self, textes: list[str]) -> list[str]:
        ...


# ------------------------------------------------------------------ contrôle de fidélité
_NUM = re.compile(r"\d+(?:[.,   ]\d+)*")


def _nombres(t: str) -> list[str]:
    out = []
    for m in _NUM.findall(t):
        d = re.sub(r"[^\d]", "", m)
        if d:
            out.append(d.lstrip("0") or "0")
    return out


# PATCH 7 — noms propres et termes financiers à conserver TELS QUELS (jamais traduits : « Chainlink » ne doit pas
# devenir « lien de chaîne », ni « Tether » « attache ») ; les tickers en capitales (BTC, ETH, SOL…) aussi.
TERMES_PROTEGES = (
    "Bitcoin", "Ethereum", "Ether", "Solana", "Cardano", "Polkadot", "Chainlink", "Ripple", "XRP", "Tether", "Dogecoin",
    "Shiba Inu", "Avalanche", "Polygon", "Litecoin", "Uniswap", "Aave", "Arbitrum", "Optimism", "Celestia", "Toncoin",
    "Tron", "Stellar", "Cosmos", "Near Protocol", "Sui", "Aptos", "Pepe", "Binance", "Coinbase", "Kraken", "Bitvavo",
    "MicroStrategy", "Strategy", "BlackRock", "Grayscale", "Fidelity", "OpenSea", "MetaMask", "Bitfinex", "Bybit", "OKX",
    "ETF", "ETFs", "DeFi", "NFT", "NFTs", "stablecoin", "stablecoins", "altcoin", "altcoins", "memecoin", "memecoins",
    "staking", "airdrop", "halving", "layer 2", "SEC", "CFTC", "MiCA", "Fed", "Nasdaq", "S&P 500",
)
_TERME = re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in sorted(TERMES_PROTEGES, key=len, reverse=True))
                    + r"|[A-Z]{2,6}(?:-[A-Z]{2,4})?)(?![\w-])")
_EN_RESIDUEL = frozenset("the and of with from this that which will has have was were been says said amid into "
                         "their its after before while".split())
_FR_MOTS = frozenset("le la les un une des du de et est sont pour dans sur avec par au aux ce cette qui que "
                     "selon après leur été être à il elle".split())


def termes(texte: str) -> list[str]:
    return _TERME.findall(texte or "")


def anglais_residuel(t: str) -> bool:
    """Vrai si une « traduction » contient encore des phrases anglaises (mélange français / anglais)."""
    mots = [m.lower() for m in re.findall(r"[A-Za-zÀ-ÿ']+", t or "")]
    if not mots:
        return False
    en = sum(1 for m in mots if m in _EN_RESIDUEL)
    fr = sum(1 for m in mots if m in _FR_MOTS)
    return en >= 2 and en * 2 >= fr or en >= 4


def proteger(texte: str) -> tuple[str, list[str]]:
    """Remplace chaque terme protégé par un repère neutre (copié tel quel par le modèle), restauré après."""
    vus: list[str] = []

    def rep(m: re.Match[str]) -> str:
        vus.append(m.group(0))
        return f"NQZ{len(vus) - 1}"
    return _TERME.sub(rep, texte), vus


def restaurer(texte: str, vus: list[str]) -> str | None:
    """Rétablit les termes ; None si un repère a disparu ou a été dupliqué (traduction alors écartée)."""
    for i in range(len(vus)):
        if len(re.findall(rf"NQZ\s?{i}(?!\d)", texte)) != 1:
            return None
    return re.sub(r"NQZ\s?(\d+)", lambda m: vus[int(m.group(1))], texte)


# corrections sûres de formulation (mot à mot connu du modèle -> usage financier français) et typographie française
_GLOSSAIRE = ((r"\bpièces? stables?\b", "stablecoin"), (r"\bjalonnement\b", "staking"),
              (r"\bfonds négociés? en bourse\b", "ETF"), (r"\bhaussier sur\b", "optimiste sur"),
              (r"\bbaleines?\b(?= (?:de|du) (?:Bitcoin|BTC|Ether|ETH))", "gros détenteurs"))


def polir(t: str) -> str:
    for motif, rempl in _GLOSSAIRE:
        t = re.sub(motif, rempl, t)
    t = re.sub(r"\s+([:;?!])", "\u202f" + r"\1", t)       # espace fine insécable avant : ; ? !
    t = re.sub(r"(?<=[^\s\u202f])([;?!])", "\u202f" + r"\1", t)
    t = re.sub(r"\s+([,.])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t[:1].upper() + t[1:] if t else t


def controle(source: str, traduction: str) -> str | None:
    """Renvoie None si la traduction est acceptable, sinon la raison du rejet."""
    t = (traduction or "").strip()
    if not t:
        return "traduction vide"
    if not (0.4 <= len(t) / max(1, len(source)) <= 2.5) and len(source) > 20:
        return "longueur incohérente"
    words = t.lower().split()
    for n in (1, 2, 3):
        grams = [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]
        for i in range(len(grams) - 3 * n):
            if grams[i] == grams[i + n] == grams[i + 2 * n] == grams[i + 3 * n] and len(grams[i]) > 1:
                return "répétition en boucle"
    src_n, dst_n = _nombres(source), "".join(_nombres(t))
    for x in src_n:
        if x not in dst_n:
            return f"nombre « {x} » absent de la traduction"
    for x in termes(source):  # noms de cryptos, tickers et termes financiers conservés tels quels
        if x.lower() not in t.lower():
            return f"terme « {x} » altéré par la traduction"
    if anglais_residuel(t):
        return "traduction incomplète (anglais résiduel)"
    return None


# ------------------------------------------------------------------ cache persistant
class Cache:
    """Cache des traductions (fichier SQLite sur le volume du service news). Borné : les plus anciennes sont purgées
    au-delà de `max_rows`. Clé = sha256(langue source + texte) ; le moteur est enregistré avec la traduction."""

    def __init__(self, path: Path, max_rows: int = 50_000) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(str(path))
        self.c.execute("CREATE TABLE IF NOT EXISTS t(cle TEXT PRIMARY KEY, fr TEXT NOT NULL, moteur TEXT, ts INTEGER)")
        self.max_rows = max_rows

    @staticmethod
    def cle(texte: str, langue: str = "en") -> str:
        return hashlib.sha256(f"{CACHE_VERSION}\x00{langue}\x00{texte}".encode()).hexdigest()

    def get(self, texte: str, langue: str = "en") -> str | None:
        r = self.c.execute("SELECT fr FROM t WHERE cle=?", (self.cle(texte, langue),)).fetchone()
        return str(r[0]) if r else None

    def put(self, texte: str, fr: str, moteur: str, langue: str = "en") -> None:
        self.c.execute("INSERT OR REPLACE INTO t VALUES(?,?,?,?)", (self.cle(texte, langue), fr, moteur, int(time.time())))
        self.c.commit()

    def purge(self) -> None:
        n = self.c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        if n > self.max_rows:
            self.c.execute("DELETE FROM t WHERE cle IN (SELECT cle FROM t ORDER BY ts LIMIT ?)", (n - self.max_rows,))
            self.c.commit()

    def __len__(self) -> int:
        return int(self.c.execute("SELECT COUNT(*) FROM t").fetchone()[0])

    def close(self) -> None:
        self.c.close()


# ------------------------------------------------------------------ traduction d'une liste de textes
def traduire_textes(textes: list[str], langue: str, traducteur: Traducteur | None, cache: Cache | None,
                    budget_s: float = 60.0) -> list[dict[str, Any]]:
    """Pour chaque texte : {"fr": str | None, "statut": ...}. Statuts : original_fr | traduit | cache |
    indisponible | rejetee | langue_non_prise_en_charge | vide | en_attente. Ne lève jamais."""
    out: list[dict[str, Any]] = []
    t0 = time.monotonic()
    a_faire: list[int] = []
    for i, s in enumerate(textes):
        s = (s or "").strip()
        if not s:
            out.append({"fr": "", "statut": "vide"})
        elif langue == "fr":
            out.append({"fr": s, "statut": "original_fr"})
        elif langue not in ("en", "inconnue"):
            out.append({"fr": None, "statut": "langue_non_prise_en_charge"})
        elif cache is not None and (hit := cache.get(s)) is not None:
            out.append({"fr": hit, "statut": "cache"})
        elif traducteur is None:
            out.append({"fr": None, "statut": "indisponible"})
        else:
            out.append({"fr": None, "statut": "en_attente"})
            a_faire.append(i)
    if not a_faire or traducteur is None:
        return out
    for i in a_faire:
        if time.monotonic() - t0 > budget_s:
            break  # reste « en_attente » : traduit au prochain passage (le cache garde l'acquis)
        src = textes[i].strip()
        try:
            fr = polir(traducteur.traduire([src])[0])
            why = controle(src, fr)
            if why is not None and why.startswith("terme"):
                # 2e essai : termes protégés par des repères neutres (le modèle les recopie), puis restaurés
                masque, vus = proteger(src)
                brut = restaurer(traducteur.traduire([masque])[0], vus)
                if brut is not None:
                    fr = polir(brut)
                    why = controle(src, fr)
        except Exception as e:  # noqa: BLE001 — panne du moteur : original conservé, jamais d'invention
            log.warning("traduction en échec", extra={"data": {"err": type(e).__name__}})
            out[i] = {"fr": None, "statut": "indisponible"}
            continue
        if why is not None:
            out[i] = {"fr": None, "statut": "rejetee", "raison": why}
            continue
        out[i] = {"fr": fr, "statut": "traduit"}
        if cache is not None:
            cache.put(src, fr, traducteur.moteur)
    return out


# ------------------------------------------------------------------ moteur local (CTranslate2 + SentencePiece)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“'(])")


def decouper(texte: str, max_len: int = 400) -> list[str]:
    parts = [p.strip() for p in _SENT.split(texte.strip()) if p.strip()]
    return [p[:max_len] for p in parts] or [texte[:max_len]]


class ModeleLocal:
    """Modèle Argos en→fr chargé depuis son répertoire (sous-dossier `model` CTranslate2 et `sentencepiece.model`)."""

    moteur = MOTEUR

    def __init__(self, root: Path, threads: int = 1) -> None:
        import ctranslate2  # noqa: PLC0415 — dépendance du seul service news
        import sentencepiece

        model_dir = next(p for p in [root / "model", *root.glob("*/model")] if (p / "model.bin").exists())
        sp_path = next(p for p in [model_dir.parent / "sentencepiece.model", *root.glob("**/sentencepiece.model")]
                       if p.exists())
        self.sp = sentencepiece.SentencePieceProcessor(model_file=str(sp_path))
        self.tr = ctranslate2.Translator(str(model_dir), device="cpu", inter_threads=1, intra_threads=threads,
                                         compute_type="int8")

    def traduire(self, textes: list[str]) -> list[str]:
        res = []
        for texte in textes:
            phrases = decouper(texte)
            toks = [self.sp.encode(p, out_type=str) for p in phrases]
            outs = self.tr.translate_batch(toks, beam_size=2, max_decoding_length=256,
                                           repetition_penalty=1.1, no_repeat_ngram_size=4)
            res.append(" ".join(detok(o.hypotheses[0]) for o in outs).strip())
        return res


def detok(pieces: list[str]) -> str:
    """Pièces SentencePiece -> texte : « ▁ » marque un début de mot (le décodeur de la bibliothèque laissait ces
    marques dans le texte avec ce modèle : mesuré par le workflow nelyqor-traduction)."""
    t = "".join(pieces).replace("\u2581", " ")
    return re.sub(r"\s+", " ", t).strip()


# ------------------------------------------------------------------ installation du modèle (téléchargement vérifié)
def _fetch(url: str, max_bytes: int) -> bytes:
    import httpx

    buf = io.BytesIO()
    with httpx.stream("GET", url, timeout=60.0, follow_redirects=True) as r:
        r.raise_for_status()
        for chunk in r.iter_bytes():
            buf.write(chunk)
            if buf.tell() > max_bytes:
                raise ValueError("fichier du modèle trop volumineux")
    return buf.getvalue()


def extraire(data: bytes, dest: Path) -> None:
    """Extraction sûre : aucun chemin absolu ni « .. », taille bornée."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        total = 0
        for m in z.infolist():
            p = Path(m.filename)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError(f"chemin refusé dans l'archive : {m.filename}")
            total += m.file_size
            if total > 2 * MODEL_MAX_BYTES:
                raise ValueError("archive décompressée trop volumineuse")
        tmp = dest.with_name(dest.name + ".tmp")
        if tmp.exists():
            import shutil

            shutil.rmtree(tmp)
        z.extractall(tmp)
    tmp.replace(dest)


def installer(root: Path, url: str | None = None, sha256: str | None = None,
              fetch: Callable[[str, int], bytes] = _fetch, now: float | None = None) -> Path | None:
    """Renvoie le répertoire du modèle prêt, ou None (indisponible pour l'instant ; retenté après RETRY_AFTER_S).
    Le modèle n'est utilisé que si l'empreinte du fichier téléchargé est celle attendue."""
    dest = root / "modeles" / MODEL_NAME
    marker = dest / ".verifie.json"
    if marker.exists():
        return dest
    state = root / "modeles" / ".tentative.json"
    t = time.time() if now is None else now
    try:
        last = json.loads(state.read_text()).get("ts", 0) if state.exists() else 0
    except (OSError, ValueError):
        last = 0
    if t - float(last) < RETRY_AFTER_S:
        return None
    expected = (sha256 if sha256 is not None else MODEL_SHA256).lower()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"ts": t}))
    if not expected:
        log.warning("empreinte du modèle de traduction non configurée : téléchargement refusé")
        return None
    try:
        data = fetch(url or os.environ.get("NELYQOR_MODELE_TRADUCTION_URL", MODEL_URL), MODEL_MAX_BYTES)
        got = hashlib.sha256(data).hexdigest()
        if got != expected:
            log.error("modèle de traduction refusé : empreinte inattendue", extra={"data": {"sha256": got}})
            return None
        extraire(data, dest)
        marker.write_text(json.dumps({"sha256": got, "ts": t, "moteur": MOTEUR}))
        log.info("modèle de traduction installé", extra={"data": {"sha256": got}})
        return dest
    except Exception as e:  # noqa: BLE001 — réseau, archive : réessai plus tard, actualités en original
        log.warning("modèle de traduction indisponible", extra={"data": {"err": type(e).__name__}})
        return None


def charger(root: Path) -> Traducteur | None:
    if os.environ.get("NELYQOR_TRADUCTION", "1") == "0":  # désactivation explicite (tests, dépannage)
        return None
    d = installer(root)
    if d is None:
        return None
    try:
        return ModeleLocal(d)
    except Exception as e:  # noqa: BLE001
        log.warning("chargement du modèle de traduction impossible", extra={"data": {"err": type(e).__name__}})
        return None


def verifier(dest: Path) -> int:  # pragma: no cover - exécuté par le workflow nelyqor-traduction (réseau requis)
    """Télécharge le modèle publié, affiche son empreinte, traduit des phrases témoins et contrôle le résultat."""
    data = _fetch(os.environ.get("NELYQOR_MODELE_TRADUCTION_URL", MODEL_URL), MODEL_MAX_BYTES)
    sha = hashlib.sha256(data).hexdigest()
    print(f"EMPREINTE {MODEL_NAME} sha256={sha} taille={len(data)}")
    d = dest / "modeles" / MODEL_NAME
    extraire(data, d)
    m = ModeleLocal(d)
    temoins = ["Bitcoin rises above $100,000 as ETF inflows hit a record.",
               "Exchange XYZ hacked, 40 million in bitcoin stolen.",
               "The SEC approved the first spot Ether ETF on Tuesday.",
               "Chainlink and Polkadot rally as Tether expands its stablecoin reserves.",
               "Solana staking ETF filing sparks optimism among altcoin traders.",
               "Whales moved 12,000 BTC to Coinbase amid fears of a deeper correction."]
    from .langue import detecter

    ok = sha == MODEL_SHA256
    tout = []
    for s in temoins:
        res = traduire_textes([s], "en", m, None)[0]
        why = None if res["statut"] == "traduit" else res.get("raison", res["statut"])
        fr = str(res["fr"] or "")
        print(f"{s!r} -> {fr!r} ; contrôle : {why or 'ok'}")
        ok = ok and why is None and "\u2581" not in fr
        tout.append(fr)
    print("langue détectée :", detecter(" ".join(tout)), "; empreinte conforme :", sha == MODEL_SHA256)
    ok = ok and detecter(" ".join(tout)) == "fr"
    print("RÉSULTAT:", "OK" if ok else "ÉCHEC")
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(verifier(Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/traduction")))  # noqa: S108
