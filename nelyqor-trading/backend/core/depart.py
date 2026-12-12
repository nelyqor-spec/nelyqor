"""PATCH 22 — Nouveau départ UNIQUE de la simulation (capital fictif fixé, anciennes données financières archivées).

Exécuté UNE SEULE FOIS, par `scripts/mise_a_jour.sh --appliquer --nouveau-depart`, moteur et API ARRÊTÉS, sur
demande explicite du propriétaire. Jamais au démarrage du moteur, jamais par une mise à jour ordinaire.

Ce qui est fait, dans cet ordre :
 1. refus si le départ décrit par `config/nouveau_depart.json` (identifiant) a déjà été appliqué, si le mode réel
    est actif ou si le moteur semble tourner ;
 2. ARCHIVE intégrale et séparée de la base du moteur (API de sauvegarde SQLite, copie cohérente), contrôlée
    (intégrité + mêmes comptes de lignes), avec un manifeste (empreinte SHA-256, comptes) ;
 3. dans UNE transaction exclusive : suppression des lignes de SIMULATION des tables du portefeuille actif
    (transactions, ordres, soldes, apports fictifs, courbe du capital, décisions d'achat/vente) et des clés
    financières de simulation ; enregistrement du nouveau départ (date, capital, version du moteur, archive) ;
 4. la copie d'affichage (base lue par l'API) est vidée : le moteur la reconstruit entièrement au démarrage, aucune
    ancienne ligne ne peut y survivre.

Conservé : tout le mode réel (aucune ligne « real »/« preopening » n'est touchée), les connaissances (apprentissage,
prédictions, expériences, registre des modèles), les données de marché (bougies, carnets, marchés), le journal des
opportunités, l'audit, les notifications, les commandes, les identifiants (clés d'accès, double authentification),
les réglages (profil, modes), le magasin d'état signé du moteur et les portefeuilles expérimentaux du laboratoire.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

CLE = "nouveau_depart"
CLE_HISTORIQUE = "nouveau_depart_historique"
MODE = "simulation"

# tables du portefeuille de simulation : lignes mode='simulation' supprimées (archivées avant)
TABLES_PORTEFEUILLE = ("fills", "intents", "balances", "external_flows", "equity_snapshots")
# décisions : seules celles de la simulation (journal du robot lié aux anciennes positions)
TABLES_DECISIONS = ("decisions",)
# clés de la table kv décrivant l'ANCIEN portefeuille de simulation (affichage, méta des positions, stops, bilans)
KV_FINANCIERS = ("position_meta_simulation", "protections_simulation", "theses_simulation",
                 "derniers_achats_simulation", "realloc_simulation_affichage", "liquidation_estimate",
                 "bilan_simulation", "retour_experience")
# clé partagée entre modes : seules les entrées de simulation sont retirées
KV_FILTRES = ("positions_ouvertures",)
# jamais touchées (vérifié par les tests) : connaissances, marché, sécurité, réglages
TABLES_CONSERVEES = ("markets", "candles", "book_snapshots", "predictions", "experiments", "model_registry",
                     "incidents", "audit", "control_commands", "notifications", "holdout_views", "external_items",
                     "opportunites", "apprentissage", "bilans_quotidiens")


CLE_ANCIENNES = "performances_avant_depart"
# capital initial de la simulation AVANT tout nouveau départ (= Settings.initial_capital_eur, vérifié par les tests)
CAPITAL_AVANT_DEFAUT = "100"


def performances(c: sqlite3.Connection) -> dict[str, Any]:
    """PATCH 23 — bilan de la période de simulation qui s'achève, calculé AVANT la suppression et conservé à part
    (clé `performances_avant_depart`) : l'ancienne performance reste consultable, séparée de la nouvelle."""
    prec = _kv(c, CLE) or {}
    initial = Decimal(str(prec.get("capital_eur") or CAPITAL_AVANT_DEFAUT))
    apports = Decimal(0)
    for kind, v in c.execute("SELECT kind, value_eur FROM external_flows WHERE mode=? AND identified=1", (MODE,)):
        apports += Decimal(str(v)) * (1 if kind == "deposit" else -1)
    prem = c.execute("SELECT MIN(ts) FROM equity_snapshots WHERE mode=?", (MODE,)).fetchone()[0]
    dern = c.execute("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? ORDER BY ts DESC LIMIT 1",
                     (MODE,)).fetchone()
    frais, n_fills, achats, ventes = c.execute(
        "SELECT COALESCE(SUM(CAST(fee_eur AS REAL)),0), COUNT(*), SUM(side='buy'), SUM(side='sell') FROM fills "
        "WHERE mode=?", (MODE,)).fetchone()
    final = Decimal(str(dern[1])) if dern else None
    engage = initial + apports
    res = None if final is None else final - engage
    retour = _kv(c, "retour_experience") or {}
    return {"periode": {"debut_ms": prem, "fin_ms": dern[0] if dern else None,
                        "depart_precedent": prec.get("id")},
            "capital_initial_eur": str(initial), "apports_nets_eur": str(apports), "capital_engage_eur": str(engage),
            "capital_final_eur": None if final is None else str(final),
            "resultat_eur": None if res is None else str(res.quantize(Decimal("0.01"))),
            "rendement_simple": None if res is None or engage <= 0 else str((res / engage).quantize(Decimal("0.000001"))),
            "frais_eur": f"{float(frais or 0):.4f}", "executions": int(n_fills or 0), "achats": int(achats or 0),
            "ventes": int(ventes or 0),
            "valorisation": "dernier instantané du moteur avant le départ",
            "retour_experience": {k: retour.get(k) for k in ("n", "par_categorie", "lecons", "reevaluation")
                                  if k in retour}}


class DepartRefuse(RuntimeError):
    """Le nouveau départ n'est pas appliqué ; rien n'a été modifié."""


def lire_config(path: Path | str) -> dict[str, Any]:
    cfg = json.loads(Path(path).read_text())
    ident = str(cfg.get("id") or "").strip()
    if not ident or len(ident) > 64 or not all(c.isalnum() or c in "-_." for c in ident):
        raise DepartRefuse("identifiant du nouveau départ invalide")
    try:
        cap = Decimal(str(cfg.get("capital_eur")))
    except (InvalidOperation, TypeError) as e:
        raise DepartRefuse("capital du nouveau départ invalide") from e
    if not cap.is_finite() or cap <= 0 or cap > Decimal("1000000"):
        raise DepartRefuse("capital du nouveau départ hors bornes")
    return {"id": ident, "capital_eur": str(cap)}


def capital_initial(db: Any, defaut: Decimal) -> Decimal:
    """Capital fictif initial de la simulation : celui du dernier nouveau départ enregistré, sinon `defaut`.
    Lecture prudente : une valeur illisible retombe sur `defaut` (jamais d'exception à l'affichage)."""
    try:
        v = db.kv_get(CLE)
        if isinstance(v, dict) and v.get("capital_eur") is not None:
            cap = Decimal(str(v["capital_eur"]))
            if cap.is_finite() and cap > 0:
                return cap
    except Exception:  # noqa: BLE001,S110 — affichage : retour à la valeur par défaut
        pass
    return defaut


def depart_enregistre(db: Any) -> dict[str, Any] | None:
    try:
        v = db.kv_get(CLE)
    except Exception:  # noqa: BLE001
        return None
    return v if isinstance(v, dict) else None


def _kv(c: sqlite3.Connection, k: str) -> Any:
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None


def _comptes(c: sqlite3.Connection) -> dict[str, int]:
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {t: int(c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in sorted(tables)}  # noqa: S608


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for bloc in iter(lambda: f.read(1 << 20), b""):
            h.update(bloc)
    return h.hexdigest()


def archiver(db_path: Path, dossier: Path, ident: str, now_ms: int) -> dict[str, Any]:
    """Copie cohérente et intégrale de la base (API de sauvegarde SQLite), contrôlée : intégrité « ok » et mêmes
    comptes de lignes que la source. Lève DepartRefuse si le contrôle échoue (la source n'est pas modifiée)."""
    dossier.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now_ms / 1000))
    dest = dossier / f"avant-{ident}-{stamp}.db"
    if dest.exists():
        raise DepartRefuse(f"archive déjà présente : {dest}")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
        comptes_src = _comptes(src)
    finally:
        src.close()
    chk = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
    try:
        integ = chk.execute("PRAGMA integrity_check").fetchone()[0]
        comptes_arch = _comptes(chk)
    finally:
        chk.close()
    if integ != "ok" or comptes_arch != comptes_src:
        raise DepartRefuse(f"archive non conforme (intégrité {integ}) : nouveau départ non appliqué")
    dest.chmod(0o600)
    man = {"archive": str(dest), "sha256": _sha256(dest), "integrite": integ, "comptes": comptes_arch,
           "cree_ms": now_ms, "depart": ident}
    (dossier / f"avant-{ident}-{stamp}.manifeste.json").write_text(json.dumps(man, indent=1, sort_keys=True))
    return man


def appliquer(db_path: Path | str, cfg: dict[str, Any], version_moteur: str, now_ms: int,
              archives: Path | str, affichage: Path | str | None = None, acteur: str = "proprietaire") -> dict[str, Any]:
    """Applique le nouveau départ (voir l'en-tête). Renvoie le compte rendu enregistré sous la clé `nouveau_depart`."""
    db_path = Path(db_path)
    if not db_path.exists():
        raise DepartRefuse(f"base du moteur absente : {db_path}")
    ident, capital = cfg["id"], cfg["capital_eur"]
    c = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    try:
        hist = _kv(c, CLE_HISTORIQUE) or []
        if any(isinstance(h, dict) and h.get("id") == ident for h in hist) or (_kv(c, CLE) or {}).get("id") == ident:
            raise DepartRefuse(f"nouveau départ « {ident} » déjà appliqué : jamais deux fois")
        hb = _kv(c, "engine_heartbeat") or {}
        if hb.get("mode") not in (None, MODE):
            raise DepartRefuse(f"le moteur n'est pas en simulation (mode {hb.get('mode')}) : refusé")
        if hb.get("ts") and now_ms - int(hb["ts"]) < 15_000:
            raise DepartRefuse("battement du moteur récent : arrêter le moteur et l'API d'abord")
        actifs = c.execute("SELECT COUNT(*) FROM intents WHERE mode IN ('real','preopening') AND status IN "
                           "('new','partiallyFilled','awaitingTrigger','PENDING','SUBMITTING','UNKNOWN')").fetchone()[0]
        if actifs:
            raise DepartRefuse("ordres réels ouverts : refusé (le réel n'est jamais touché)")
    finally:
        c.close()

    man = archiver(db_path, Path(archives), ident, now_ms)

    c = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    try:
        c.execute("BEGIN EXCLUSIVE")
        anciennes = performances(c)          # PATCH 23 : avant toute suppression, dans la même transaction
        supprime: dict[str, int] = {}
        for t in TABLES_PORTEFEUILLE + TABLES_DECISIONS:
            supprime[t] = c.execute(f"DELETE FROM {t} WHERE mode=?", (MODE,)).rowcount  # noqa: S608
        cles = []
        for k in KV_FINANCIERS:
            if c.execute("DELETE FROM kv WHERE k=?", (k,)).rowcount:
                cles.append(k)
        for k in KV_FILTRES:
            v = _kv(c, k)
            if isinstance(v, list):
                garde = [e for e in v if not (isinstance(e, dict) and e.get("mode") == MODE)]
                if len(garde) != len(v):
                    c.execute("UPDATE kv SET v=?, updated_ms=? WHERE k=?", (json.dumps(garde), now_ms, k))
                    cles.append(f"{k} ({len(v) - len(garde)} entrées de simulation)")
        rec = {"id": ident, "capital_eur": capital, "ts_ms": now_ms,
               "date_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ms / 1000)),
               "version_moteur": version_moteur or "inconnue", "archive": man["archive"], "archive_sha256": man["sha256"],
               "lignes_supprimees": supprime, "cles_retirees": cles, "acteur": acteur}
        hist = (_kv(c, CLE_HISTORIQUE) or []) + [rec]
        anciennes["depart"] = {"id": ident, "ts_ms": now_ms, "date_utc": rec["date_utc"]}
        prec_anc = _kv(c, CLE_ANCIENNES)
        hist_anc = (prec_anc.get("historique", []) if isinstance(prec_anc, dict) else []) + \
            ([{k: v for k, v in prec_anc.items() if k != "historique"}] if isinstance(prec_anc, dict) else [])
        anciennes["historique"] = hist_anc[-10:]
        for k, v in ((CLE, rec), (CLE_HISTORIQUE, hist), (CLE_ANCIENNES, anciennes)):
            c.execute("INSERT INTO kv(k,v,updated_ms) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, "
                      "updated_ms=excluded.updated_ms", (k, json.dumps(v), now_ms))
        c.execute("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                  (now_ms, acteur, "nouveau départ de la simulation", "moteur", 1,
                   json.dumps({"id": ident, "capital_eur": capital, "version_moteur": rec["version_moteur"],
                               "archive": man["archive"], "lignes_supprimees": supprime})))
        reste = sum(c.execute(f"SELECT COUNT(*) FROM {t} WHERE mode=?", (MODE,)).fetchone()[0]  # noqa: S608
                    for t in TABLES_PORTEFEUILLE)
        if reste:
            raise DepartRefuse("lignes de simulation restantes après suppression")
        c.execute("COMMIT")
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise
    finally:
        c.close()

    if affichage is not None:
        vider_affichage(Path(affichage))
    return rec


def vider_affichage(path: Path) -> None:
    """La copie d'affichage est DÉRIVÉE : elle est vidée ; le moteur la reconstruit entièrement au démarrage
    (sa première publication recopie tout). Aucune ancienne ligne ne peut y être conservée."""
    if not path.exists():
        return
    c = sqlite3.connect(path, isolation_level=None, timeout=5)
    try:
        c.execute("BEGIN EXCLUSIVE")
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                              "AND name<>'schema_version'").fetchall():
            c.execute(f'DELETE FROM "{t}"')  # noqa: S608
        c.execute("COMMIT")
    finally:
        c.close()
