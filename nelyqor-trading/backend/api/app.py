"""API de contrôle et de visualisation (rôle « api »). N'a AUCUN accès aux clés Bitvavo.

Phase 5 — bases séparées (backend/storage/channels.py) : l'API n'ouvre JAMAIS la base du moteur.
- LECTURE : `affichage.db`, copie publiée par le moteur, ouverte en lecture seule (volume monté `:ro`) ;
- ÉCRITURE : `commandes.db` (table control_commands seule), lue par le moteur qui valide chaque commande
  (Guardian, signatures du propriétaire) ; et `api.db`, son propre journal d'audit.
Une API compromise peut mentir à l'affichage ou ne pas relayer une commande ; elle ne peut plus modifier le
journal, les flux, les intentions ni l'état du moteur."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..accounting.fiscal import Acquisition, Cession, compute_2086, rows_to_csv
from ..accounting.ledger import twr
from ..core.clock import PARIS, new_id, paris_str, utc_iso
from ..core.config import ROOT, Settings
from ..core.depart import capital_initial, depart_enregistre
from ..core.logging import get_logger
from ..core.num import D
from ..guardian.guardian import REAL_CONFIRMATION_PHRASE
from ..storage.channels import ReadOnlyView, open_api_db, open_command_writer
from ..storage.db import Database
from ..version import COMMIT, VERSION
from .auth import AuthManager, device_label, parse_owner_secret

log = get_logger("api")

COOKIE = "nq_session"
FRONTEND = Path(os.environ.get("NELYQOR_FRONTEND", ROOT / "frontend"))


class LoginBody(BaseModel):
    username: str = Field(default="", max_length=64)
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(default="", max_length=32)  # code TOTP ou code de récupération (double authentification)


class ReauthBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    confirmation: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=32)


class TwoFABody(BaseModel):
    password: str = Field(default="", max_length=256)
    code: str = Field(default="", max_length=32)


class DeviceBody(BaseModel):
    id: str = Field(max_length=32)


class SignedFields(BaseModel):
    signature: str = Field(default="", max_length=128)
    sig_ts: int = 0
    sig_nonce: str = Field(default="", max_length=64)
    sig_fields: dict[str, Any] = Field(default_factory=dict)


class RealBody(ReauthBody, SignedFields):
    declare_retrait_desactive: bool = False
    declare_ip_fixe: bool = False
    declare_2fa: bool = False
    accepte_risque_perte_totale: bool = False


class LiquidationBody(ReauthBody, SignedFields):
    estimate_id: str = Field(max_length=64)


class RadarModeBody(BaseModel):
    mode: str = Field(pattern=r"^(observation|simulation|arret)$")  # jamais « reel »


class BaleinesModeBody(BaseModel):
    mode: str = Field(pattern=r"^(observation|filtre_simulation|arret)$")  # aucun mode n'agit sur le réel


class ExperimentalBody(BaseModel):
    actif: bool
    confirmation: bool = False
    # PATCH 27 : autorisation explicite du propriétaire (simulation seulement, stratégies MS_moyen et MS_pre)
    autorisation_proprietaire: bool = False


class ExplorationBody(BaseModel):
    """PATCH 29 : exploration contrôlée de la simulation (5 à 10 € par position, 50 € et 3 positions au plus)."""
    actif: bool
    confirmation: bool = False


class MajBody(ReauthBody, SignedFields):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class PkInscrireBody(SignedFields):   # PATCH 14.2
    jeton: str = Field(max_length=64)
    credential: dict[str, Any]
    nom: str = Field(default="iPhone", max_length=40)
    cle_publique: str = Field(max_length=120)


class PkAutoBody(BaseModel):
    autorisation: dict[str, Any]
    assertion: dict[str, Any]


class PkRevoqueBody(SignedFields):
    cible: str = Field(max_length=400)
    autorisation: dict[str, Any] | None = None
    assertion: dict[str, Any] | None = None
    password: str = Field(default="", max_length=256)
    code: str = Field(default="", max_length=32)


class MajFaceIdBody(PkAutoBody):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class SigTestBody(ReauthBody, SignedFields):
    pass


class AckFlowBody(SignedFields):
    flow_id: str = Field(max_length=128)
    note: str = Field(default="", max_length=500)


class CapitalBody(BaseModel):
    montant: str = Field(pattern=r"^[0-9]{1,6}([.,][0-9]{1,2})?$")
    confirmation: bool = False


class FiltresBody(BaseModel):
    filtres: list[str] = Field(default_factory=list, max_length=4)


COMMAND_RETENTION_MS = 7 * 86_400_000
COURBE_PERIODES: dict[str, int | None] = {"1h": 3_600_000, "24h": 86_400_000, "7j": 7 * 86_400_000, "30j": 30 * 86_400_000,
                                          "90j": 90 * 86_400_000, "tout": None}
COURBE_POINTS = 360  # au plus ~360 points par courbe (iPhone : léger et lisible)


def create_app(settings: Settings | None = None, auth: AuthManager | None = None, display: ReadOnlyView | None = None,
               commands: Database | None = None, api_db: Database | None = None) -> FastAPI:
    s = settings or Settings(role="api")
    if s.role == "engine":
        s.role = "api"
    database = display or ReadOnlyView(s.display_file)  # LECTURE SEULE : copie d'affichage du moteur
    cmds = commands or open_command_writer(s.commands_file)  # seule base « moteur » que l'API écrit
    adb = api_db or open_api_db(s.api_file)
    cmds.exec("DELETE FROM control_commands WHERE ts < ?", (int(time.time() * 1000) - COMMAND_RETENTION_MS,))
    if auth is None:
        pw_hash, user = parse_owner_secret(s.read_secret("owner_password_hash"))  # erreur explicite si illisible
        auth = AuthManager(pw_hash, username=user)
    if auth.store is None:
        auth.store = adb  # phase 8 : sessions par appareil et double authentification persistantes (api.db)
    auth.purge()
    app = FastAPI(title="Nelyqor Trading", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.commands, app.state.api_db = database, cmds, adb
    app.state.auth, app.state.settings = auth, s

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline';"
                                                   " script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def ip_of(req: Request) -> str:
        return req.client.host if req.client else "?"

    def audit(actor: str, action: str, ip: str, ok: bool, details: dict[str, Any]) -> None:
        adb.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                 (int(time.time() * 1000), actor, action, ip, int(ok), json.dumps(details, ensure_ascii=False)))

    def require_session(request: Request) -> Any:
        sess = auth.get(request.cookies.get(COOKIE))
        if sess is None:
            raise HTTPException(401, "authentification requise")
        if request.method not in ("GET", "HEAD") and not _ct_eq(request.headers.get("X-CSRF-Token", ""), sess.csrf):
            raise HTTPException(403, "jeton CSRF invalide")
        return sess

    def command(name: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        cid = new_id()
        payload = {**payload, "actor": "owner", "ip": ip_of(request)}
        cmds.exec("INSERT INTO control_commands(id,ts,command,payload,status) VALUES(?,?,?,?,?)",
                  (cid, int(time.time() * 1000), name, json.dumps(payload, ensure_ascii=False), "pending"))
        audit("owner", f"commande {name}", ip_of(request), True, {"id": cid})
        return {"command_id": cid, "status": "pending"}

    # ---------------------------------------------------------------- public
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        hb = database.kv_get("engine_heartbeat")
        age = (int(time.time() * 1000) - hb["ts"]) if hb else None
        # D3 : battement frais mais boucle figée (la vigie écrit le battement) = moteur NON vivant
        return {"api": "ok", "version": VERSION, "engine_alive": age is not None and age < 120_000 and not (hb or {}).get("boucle_figee"),
                "commit": COMMIT[:12]}

    @app.post("/api/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        ip = ip_of(request)
        if auth.locked(ip):
            audit("?", "login", ip, False, {"reason": "verrouillé"})
            raise HTTPException(429, "trop de tentatives, réessayer plus tard")
        sess = auth.login(body.password, ip, username=body.username, code=body.code,
                          device=device_label(request.headers.get("user-agent", "")))
        if sess is None:
            audit("?", "login", ip, False, {"deux_facteurs": auth.twofa_enabled()})
            raise HTTPException(401, "identifiants invalides")
        response.set_cookie(COOKIE, sess.sid, httponly=True, secure=s.cookie_secure, samesite="strict", path="/",
                            max_age=auth.ttl_s)
        audit("owner", "login", ip, True, {"appareil": sess.device, "deux_facteurs": auth.twofa_enabled()})
        return {"csrf": sess.csrf}

    @app.post("/api/logout")
    def logout(request: Request, response: Response, sess: Any = Depends(require_session)) -> dict[str, bool]:
        auth.logout(sess.sid)
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    # ---------------------------------------------------------------- compte : double authentification, appareils
    def reauth(password: str, code: str | None, request: Request, action: str) -> None:
        """PATCH 14.2 : ré-authentification avec la cause précise du refus (jamais le secret lui-même)."""
        why = auth.reauth_reason(password, ip_of(request), code)
        audit("owner", action, ip_of(request), why is None, {} if why is None else {"raison": why})
        if why is not None:
            raise HTTPException(403, f"ré-authentification échouée : {why} (session conservée)")

    def reauth_or_401(body: TwoFABody, request: Request, action: str) -> None:
        reauth(body.password, body.code, request, action)

    @app.get("/api/compte")
    def compte(sess: Any = Depends(require_session)) -> dict[str, Any]:
        return {**auth.twofa_status(), "appareils": auth.devices(sess.sid),
                "duree_session_h": auth.ttl_s / 3600, "inactivite_max_h": auth.idle_s / 3600}

    @app.post("/api/compte/2fa/debut")
    def twofa_begin(body: TwoFABody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        reauth_or_401(body, request, "2fa debut")  # mot de passe (+ code actuel si déjà active)
        audit("owner", "2fa debut", ip_of(request), True, {})
        return auth.begin_2fa()

    @app.post("/api/compte/2fa/confirmer")
    def twofa_confirm(body: TwoFABody, request: Request, sess: Any = Depends(require_session)) -> dict[str, Any]:
        codes = auth.confirm_2fa(body.code, keep_sid=sess.sid)
        audit("owner", "2fa activee", ip_of(request), codes is not None, {})
        if codes is None:
            raise HTTPException(400, "code incorrect ou activation expirée (15 min) : recommencer")
        return {"ok": True, "codes_recuperation": codes,
                "note": "Notez ces codes hors ligne : ils ne seront plus jamais affichés. Chacun ne sert qu'une fois."}

    @app.post("/api/compte/2fa/codes")
    def twofa_codes(body: TwoFABody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        if not auth.twofa_enabled():
            raise HTTPException(400, "double authentification inactive")
        reauth_or_401(body, request, "2fa nouveaux codes")
        audit("owner", "2fa nouveaux codes", ip_of(request), True, {})
        return {"ok": True, "codes_recuperation": auth.new_recovery_codes(),
                "note": "Les anciens codes ne fonctionnent plus."}

    @app.post("/api/compte/2fa/desactiver")
    def twofa_disable(body: TwoFABody, request: Request, sess: Any = Depends(require_session)) -> dict[str, Any]:
        reauth_or_401(body, request, "2fa desactivee")
        auth.disable_2fa(keep_sid=sess.sid)
        audit("owner", "2fa desactivee", ip_of(request), True, {})
        return {"ok": True}

    @app.post("/api/compte/appareils/revoquer")
    def device_revoke(body: DeviceBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        ok = auth.revoke(body.id)
        audit("owner", "appareil revoque", ip_of(request), ok, {"id": body.id[:16]})
        return {"ok": ok}

    @app.post("/api/compte/appareils/revoquer_autres")
    def device_revoke_others(request: Request, sess: Any = Depends(require_session)) -> dict[str, Any]:
        n = auth.revoke_others(sess.sid)
        audit("owner", "autres appareils revoques", ip_of(request), True, {"n": n})
        return {"ok": True, "fermees": n}

    # ---------------------------------------------------------------- lecture
    @app.get("/api/session")
    def session(sess: Any = Depends(require_session)) -> dict[str, str]:
        return {"csrf": sess.csrf}

    def _etats_distincts(hb: dict[str, Any] | None, now: int) -> dict[str, Any]:
        """PATCH 17 — sépare ce que « données périmées » confondait : moteur silencieux, lecture des carnets en échec,
        flux figé, données trop anciennes, et erreur de boucle (qui n'est PAS une donnée périmée). Rien n'est
        présenté comme frais sans preuve : âge recalculé ici à l'heure de la requête, pas à celle du battement."""
        if hb is None:
            return {"etat_donnees": "moteur_silencieux", "donnees_age_s": None, "donnees_fraiches": False,
                    "flux_temps_reel": None, "derniere_erreur": None}
        seuil = int(hb.get("max_stale_ms") or 15_000)
        age = now - int(hb["last_data_ms"]) if hb.get("last_data_ms") else None
        if now - int(hb["ts"]) > 120_000:
            etat = "moteur_silencieux"
        elif hb.get("carnets_en_echec"):
            etat = "carnets_en_echec"
        elif hb.get("flux_fige"):
            etat = "flux_fige"
        elif age is None or age > seuil + 15_000 or not hb.get("data_ok", True):
            # +15 s : délai de publication du battement (vigie toutes les 10 s au plus) ; au-delà, l'âge est réel
            etat = "perimees"
        else:
            etat = "fraiches"
        ws = hb.get("flux_ws") or None
        flux = None if ws is None else {
            "connecte": bool(ws.get("connecte")), "vivant": bool(ws.get("vivant")), "marches": ws.get("marches"),
            "dernier_message_age_s": None if ws.get("dernier_message_age_ms") is None
            else round(int(ws["dernier_message_age_ms"]) / 1000 + (now - int(hb["ts"])) / 1000, 1),
            "reconnexions": ws.get("reconnexions")}
        err = hb.get("derniere_erreur")
        return {"etat_donnees": etat, "donnees_age_s": None if age is None else round(age / 1000, 1),
                "donnees_fraiches": etat == "fraiches", "seuil_fraicheur_s": seuil / 1000,
                "flux_temps_reel": flux,
                "derniere_erreur": {"type": str(err.get("type"))[:60], "date": paris_str(int(err["ms"]))}
                if isinstance(err, dict) and err.get("ms") else None,
                "bougies_non_relues": int(hb.get("erreurs_bougies") or 0)}

    @app.get("/api/status")
    def status(_: Any = Depends(require_session)) -> dict[str, Any]:
        now = int(time.time() * 1000)
        hb = database.kv_get("engine_heartbeat")
        du = shutil.disk_usage(s.display_file.parent if s.display_file.parent.exists() else Path("."))
        etats = _etats_distincts(hb, now)
        return {
            "etat": _state_value(database.kv_get("guardian_state")),
            "etat_note": "affichage ; la signature de l'état est vérifiée par le moteur (rôle api sans clé)",
            "raison": database.kv_get("guardian_reason", ""),
            "mode": (hb or {}).get("mode", "simulation"),
            "reel_autorise_serveur": s.real_trading_server_flag,
            "dernier_heartbeat": paris_str(hb["ts"]) if hb else None,
            "heartbeat_age_s": (now - hb["ts"]) / 1000 if hb else None,
            # PATCH 17 : « périmé » = données non fraîches au sens strict (avant : seuil de 120 s côté API mais 15 s
            # côté moteur, et toute erreur de boucle comptée comme donnée périmée)
            "moteur_perime": not etats["donnees_fraiches"],
            "moteur_vivant": hb is not None and now - hb["ts"] <= 120_000 and not hb.get("boucle_figee"),
            # PATCH 17 : trois états DISTINCTS — moteur vivant, flux temps réel connecté, données réellement fraîches
            **etats,
            "boucle_figee": bool((hb or {}).get("boucle_figee")),
            "dernier_cycle": paris_str(hb["last_cycle_ms"]) if hb and hb.get("last_cycle_ms") else None,
            # D1 : positions RÉELLES encore ouvertes et gérées alors que les nouvelles entrées sont en simulation
            # (-1 = inconnu : l'affichage choisit la prudence)
            "positions_reelles_ouvertes": int((hb or {}).get("positions_reelles_ouvertes") or 0),
            "derniere_donnee_marche": paris_str(hb["last_data_ms"]) if hb and hb.get("last_data_ms") else None,
            "hard_limits_sha256": database.kv_get("hard_limits_sha256"),
            "version_parametres": database.kv_get("strategy_params_version"),
            "serveur": {"disque_libre_go": round(du.free / 1e9, 2), "disque_total_go": round(du.total / 1e9, 2),
                        "charge": os.getloadavg()[0] if hasattr(os, "getloadavg") else None, "ram": _meminfo()},
            "ordres_inconnus": len(database.q("SELECT id FROM intents WHERE status IN ('UNKNOWN','SUBMITTING')")),
            "flux_non_identifies": len(database.q("SELECT id FROM external_flows WHERE identified=0")),
            "phrase_activation_reel": REAL_CONFIRMATION_PHRASE,
            "capital_authentifie": database.kv_get("capital_authentifie"),
            "affichage_disponible": database.available,
            "source": "copie d'affichage publiée par le moteur (lecture seule)",
        }

    @app.get("/api/portfolio")
    def portfolio(_: Any = Depends(require_session)) -> dict[str, Any]:
        hb = database.kv_get("engine_heartbeat") or {}
        mode = hb.get("mode", "simulation")
        snaps = [dict(r) for r in database.q(
            "SELECT ts, equity_eur, cash_eur, positions_eur FROM equity_snapshots WHERE mode=? ORDER BY ts DESC LIMIT 2000",
            (mode,))][::-1]
        flows = database.q("SELECT ts, kind, value_eur FROM external_flows WHERE mode=? AND identified=1 ORDER BY ts", (mode,))
        net = sum((D(f["value_eur"]) * (1 if f["kind"] == "deposit" else -1) for f in flows), D(0))
        initial = capital_initial(database, s.initial_capital_eur) if mode == "simulation" else D(0)
        last = D(snaps[-1]["equity_eur"]) if snaps else initial
        fees = database.one("SELECT COALESCE(SUM(CAST(fee_eur AS REAL)),0) f FROM fills WHERE mode=?", (mode,))
        months = _months_since(int(snaps[0]["ts"])) if snaps else 0
        hosting = s.monthly_hosting_eur * D(str(round(months, 3)))
        split = _pnl_split(database, mode, initial, snaps[-1] if snaps else None, last - initial - net,
                           prix=_prix_courants(database), net=net)
        if split.get("valorisation_recalculee"):  # PATCH 11 : valorisation du moteur périmée -> journal + derniers cours
            last = D(split["valorisation_recalculee"]["equity_eur"])
        pnl = last - initial - net  # les apports (capital fictif ajouté) ne sont JAMAIS comptés comme un bénéfice
        perimee = bool(split.get("valorisation_perimee"))
        # PATCH 23 : rendement pondéré dans le temps sur TOUT l'historique (avant : 2000 derniers instantanés, environ
        # 33 h, affichés comme « Rendement » : +2,17 % alors que le résultat depuis le départ était de −29 €), terminé par
        # la MÊME valorisation que le capital et le résultat affichés
        series = _twr_series(_instantanes_twr(database, mode, flows), flows)
        if series and not perimee:
            ts_f, _v, f_f = series[-1]
            # apport plus récent que le dernier instantané : il est déjà dans `last` (valorisation recalculée) -> nouvelle
            # sous-période, valeur AVANT ce flux = last − flux (jamais compté comme un gain)
            recent = sum((D(f["value_eur"]) * (1 if f["kind"] == "deposit" else -1) for f in flows
                          if int(f["ts"]) > ts_f), D(0))
            if recent != 0:
                series.append((int(time.time() * 1000), last - recent, recent))
            else:
                series[-1] = (ts_f, last - f_f, f_f)
        engage = initial + net
        # positions publiées = positions RÉELLEMENT détenues (journal), protégées, ou avec un achat encore en attente
        actifs = {r["market"] for r in database.q("SELECT DISTINCT market FROM intents WHERE mode=? AND side='buy' AND "
                                                  "status IN ('PENDING','SUBMITTING','UNKNOWN','new','partiallyFilled')",
                                                  (mode,))}
        prot = database.kv_get(f"protections_{mode}", {}) or {}
        garder = set(split.get("positions_detail") or {}) | set(prot) | actifs
        meta = {k: v for k, v in (database.kv_get(f"position_meta_{mode}", {}) or {}).items() if k in garder}
        return {**split, "mode": mode, "equity_eur": None if perimee else str(last), "capital_initial_eur": str(initial),
                "apports_nets_eur": str(net), "nouveau_depart": _depart_public(database) if mode == "simulation" else None,
                # PATCH 23 : performance de la période AVANT le nouveau départ, séparée (jamais additionnée)
                "performances_avant_depart": database.kv_get("performances_avant_depart") if mode == "simulation"
                else None,
                "pnl_trading_eur": None if perimee else str(pnl), "twr": str(twr(series)) if len(series) > 1 else "0",
                "twr_depuis_ms": series[0][0] if series else None,
                "capital_engage_eur": str(engage),
                "rendement_simple": None if perimee or engage <= 0 else str((pnl / engage).quantize(D("0.000001"))),
                "valorisation_source": None if perimee else ("recalculée (journal + derniers cours)"
                                                             if split.get("valorisation_recalculee")
                                                             else "dernier instantané du moteur"),
                "definitions": DEFINITIONS_FINANCIERES,
                "frais_eur": f"{fees['f'] if fees else 0:.4f}", "cout_hebergement_estime_eur": str(hosting.quantize(D('0.01'))),
                "resultat_economique_eur": None if perimee else str((pnl - hosting).quantize(D("0.01"))),
                "historique": [{"t": r["ts"], "v": r["equity_eur"]} for r in snaps[:: max(1, len(snaps) // 300)]],
                "positions": meta,
                "protections": prot,
                "protections_reelles": database.kv_get("protections_real", {}),
                "donnees": "réelles" if mode == "real" else "simulation · paper trading"}

    @app.get("/api/portfolio/courbe")
    def courbe(periode: str = "7j", _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 7 — courbe du capital : UNIQUEMENT les instantanés enregistrés par le moteur (aucun point interpolé ni
        lissé, aucune fluctuation inventée). Un point par intervalle = le DERNIER instantané réel de l'intervalle.
        `ref` = capital initial + apports/retraits enregistrés jusqu'à cet instant (ligne de référence) ;
        `marqueurs` = achats et ventes réellement exécutés dans la période."""
        hb = database.kv_get("engine_heartbeat") or {}
        mode = hb.get("mode", "simulation")
        now = int(time.time() * 1000)
        dur = COURBE_PERIODES.get(periode)
        if periode not in COURBE_PERIODES:
            raise HTTPException(400, "période inconnue")
        first = database.one("SELECT MIN(ts) t FROM equity_snapshots WHERE mode=?", (mode,))
        start = now - dur if dur else int((first or {"t": None})["t"] or now)
        # PATCH 15 : résolution adaptée à la durée RÉELLE des données (un historique plus court que la période ne doit
        # pas être affiché plus grossièrement en 24 h qu'en 1 h : mêmes instantanés réels, même précision)
        depuis = max(start, int((first or {"t": None})["t"] or start))
        bucket = max(60_000, (now - depuis) // COURBE_POINTS)
        # PATCH 17 (P0) : même résultat, coût LINÉAIRE. Avant, la jointure sur la sous-requête agrégée (sans index)
        # comparait chaque instantané à chaque intervalle : 13 s sur 24 h, plus de 80 s sur 7 j avec 30 jours
        # d'historique (1 instantané par minute) — l'accueil restait sur l'animation de chargement
        rows = database.q("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts IN (SELECT MAX(ts) FROM "
                          "equity_snapshots WHERE mode=? AND ts>=? GROUP BY ts / ?) ORDER BY ts",
                          (mode, mode, start, bucket))
        flows = database.q("SELECT ts, kind, value_eur FROM external_flows WHERE mode=? AND identified=1 ORDER BY ts", (mode,))
        initial = capital_initial(database, s.initial_capital_eur) if mode == "simulation" else D(0)
        pts, net, i = [], D(0), 0
        for r in rows:
            while i < len(flows) and int(flows[i]["ts"]) <= int(r["ts"]):
                net += D(flows[i]["value_eur"]) * (1 if flows[i]["kind"] == "deposit" else -1)
                i += 1
            pts.append({"t": int(r["ts"]), "v": str(r["equity_eur"]), "ref": str(initial + net)})
        fills = database.q("SELECT ts, market, side, amount, price FROM fills WHERE mode=? AND ts>=? ORDER BY ts LIMIT 500",
                           (mode, start))
        marq = [{"t": int(f["ts"]), "cote": "achat" if f["side"] == "buy" else "vente", "marche": f["market"],
                 "montant_eur": str((D(f["amount"]) * D(f["price"])).quantize(D("0.01"))), "prix": str(f["price"])}
                for f in fills]
        return {"periode": periode, "mode": mode, "debut_ms": start, "fin_ms": now, "intervalle_ms": bucket,
                "capital_initial_eur": str(initial), "points": pts, "marqueurs": marq,
                "source": "instantanés réels du moteur (1 par minute, 1 par jour au-delà de la rétention) — aucun point inventé"}

    @app.get("/api/markets")
    def markets(_: Any = Depends(require_session)) -> dict[str, Any]:
        sc = database.kv_get("scanner") or {"ts": None, "rows": []}
        return {"maj": paris_str(sc["ts"]) if sc.get("ts") else None, "rows": sc["rows"],
                "note": "Scores et estimations non calibrés sauf mention contraire."}

    @app.get("/api/graphique/{market}")
    def graphique_marche(market: str, unite: str = "1d", fin: int | None = None, n: int = 300,
                         _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 15b — bougies longues de N'IMPORTE QUEL marché EUR, servies depuis le magasin du service `graphiques`
        (volume en LECTURE SEULE) ; le moteur n'est jamais sollicité."""
        from ..graphiques.lecture import servir
        from ..graphiques.magasin import Magasin

        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market) or unite not in ("15m", "1h", "4h", "1d"):
            raise HTTPException(400, "paramètre invalide")
        return servir(Magasin(os.environ.get("NELYQOR_GRAPHIQUES_DIR", "/graphiques")),
                      Path(os.environ.get("NELYQOR_GRAPHIQUES_DEMANDES", "/graphiques_demandes")), market, unite, fin, n)

    mc_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
    mc_verrou = asyncio.Semaphore(1)

    @app.get("/api/montecarlo/{market}")
    async def montecarlo_marche(market: str, strategie: str = "defaut", methode: str = "blocs",
                                _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — simulation Monte-Carlo INFORMATIVE de l'onglet Analyse (2 000 trajectoires, 60 jours de bougies
        15 min réelles clôturées, blocs stationnaires). Jamais lue par le moteur ; calculée hors de la boucle de
        l'API (fil séparé, un calcul à la fois), mémorisée 5 min par marché."""
        from ..analyse import montecarlo as MC
        from ..graphiques.magasin import Magasin

        if (not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market) or not re.fullmatch(r"[a-z_+]{1,60}", strategie)
                or methode not in ("blocs", "regime", "iid")):
            raise HTTPException(400, "paramètre invalide")
        if strategie not in MC.PROFILS:            # stratégie sans profil propre (ex. combinée) : profil par défaut
            strategie = "defaut"
        cle = (market, strategie, methode)
        mono = time.monotonic()
        c = mc_cache.get(cle)
        if c and c[0] > mono:
            return c[1]
        async with mc_verrou:
            mag = Magasin(os.environ.get("NELYQOR_GRAPHIQUES_DIR", "/graphiques"))
            bougies = await asyncio.to_thread(mag.lire, market, "15m", None, MC.JOURS * 96)
            r = await asyncio.to_thread(MC.simuler, bougies, strategie, MC.TRAJECTOIRES, methode)
        r["market"] = market
        r["calcule_a"] = utc_iso(int(time.time() * 1000))
        if len(mc_cache) > 256:
            mc_cache.clear()
        if r.get("disponible"):                    # un résultat indisponible n'est pas mémorisé (nouvel essai possible)
            mc_cache[cle] = (mono + 300.0, r)
        return r

    courbes_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
    demandes_faites: dict[str, float] = {}

    @app.get("/api/courbe/{market}")
    def courbe_marche(market: str, periode: str = "24h", _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 18 — courbe de prix (affichage) de N'IMPORTE QUEL marché EUR : 11 périodes, résolution adaptée
        (transactions, bougies 1 min… 1 jour), points réels uniquement. Lecture seule ; mémoire courte partagée entre
        utilisateurs (1 s pour les périodes courtes, 5 s au-delà) pour ne pas surcharger le serveur."""
        from ..graphiques.courbe import PERIODES, construire
        from ..graphiques.lecture import demander

        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market) or periode not in PERIODES:
            raise HTTPException(400, "paramètre invalide")
        racine = os.environ.get("NELYQOR_GRAPHIQUES_DIR", "/graphiques")
        mono = time.monotonic()
        if mono - demandes_faites.get(market, -1e9) >= 60:     # marché consulté : passe en direct (au plus 1/min)
            demander(Path(os.environ.get("NELYQOR_GRAPHIQUES_DEMANDES", "/graphiques_demandes")), market)
            demandes_faites[market] = mono
        c = courbes_cache.get((market, periode))
        if c and c[0] > mono:
            return c[1]
        r = construire(racine, market, periode)
        ttl = 1.0 if PERIODES[periode][1] in ("transactions", "1m", "5m") else 5.0
        if len(courbes_cache) > 512:
            courbes_cache.clear()
        courbes_cache[(market, periode)] = (mono + ttl, r)
        return r

    @app.websocket("/api/direct/{market}")
    async def graphique_direct(ws: WebSocket, market: str, unite: str = "15m", transactions: int = 0,
                              depuis: int = 0) -> None:
        """V2026.12 — graphique en TEMPS RÉEL : prix et bougie en formation poussés dès qu'ils changent (lus, en
        LECTURE SEULE, dans le volume du service `graphiques`, alimenté par le WebSocket public de Bitvavo).
        Session obligatoire (cookie), même origine obligatoire (anti-détournement), session revérifiée chaque 30 s."""
        from urllib.parse import urlsplit

        from ..graphiques.courbe import transactions_depuis
        from ..graphiques.direct import DUREES_MS, lire, message_client
        from ..graphiques.lecture import demander

        sess = auth.get(ws.cookies.get(COOKIE))
        origine = ws.headers.get("origin")
        hote = ws.headers.get("host", "")
        if sess is None or (origine is not None and urlsplit(origine).netloc != hote):
            await ws.close(code=4401)
            return
        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market) or unite not in DUREES_MS:
            await ws.close(code=4400)
            return
        await ws.accept()
        racine = os.environ.get("NELYQOR_GRAPHIQUES_DIR", "/graphiques")
        demandes = Path(os.environ.get("NELYQOR_GRAPHIQUES_DEMANDES", "/graphiques_demandes"))
        demander(demandes, market)                    # ce marché passe en direct (bougies en formation)
        chemin = Path(racine) / market / "direct.json"
        chemin_tx = Path(racine) / market / "transactions.json"
        depuis_tx = max(0, int(depuis))                # transactions déjà affichées par l'application
        vu, dernier_envoi, derniere_session, derniere_demande = -1.0, 0.0, time.monotonic(), time.monotonic()
        intervalle = float(os.environ.get("NELYQOR_DIRECT_INTERVALLE_S", "0.25"))
        try:
            while True:
                mono = time.monotonic()
                if mono - derniere_session >= 30:
                    if auth.get(ws.cookies.get(COOKIE)) is None:   # session révoquée : flux coupé
                        await ws.close(code=4401)
                        return
                    derniere_session = mono
                if mono - derniere_demande >= 300:
                    demander(demandes, market)                     # graphique toujours ouvert : reste en direct
                    derniere_demande = mono
                try:
                    mt = chemin.stat().st_mtime
                except OSError:
                    mt = 0.0
                if transactions:                                   # PATCH 18 : chaque transaction (courbes)
                    try:
                        mt += chemin_tx.stat().st_mtime
                    except OSError:
                        pass
                if mt != vu or mono - dernier_envoi >= 15:         # changement, ou signe de vie toutes les 15 s
                    vu, dernier_envoi = mt, mono
                    msg = message_client(lire(racine, market), unite, int(time.time() * 1000))
                    if transactions:
                        tx, couv = transactions_depuis(racine, market, depuis_tx)
                        msg["transactions"], msg["couverture_ms"] = tx, couv
                        if tx:
                            depuis_tx = int(tx[-1][0])
                    await ws.send_json(msg)
                await asyncio.sleep(intervalle)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.get("/api/ia/recherche")
    def ia_recherche(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 15 (contre-expertise) — onglet IA : ce que le robot analyse (chaîne en 12 étapes), ce qu'il apprend
        (opportunités observées et leur issue), stratégies étudiées / rejetées et résultats RÉELLEMENT démontrés
        (résumé versionné des études : config/recherche_resultats.json). Rien n'est présenté comme validé s'il ne l'est pas."""
        etat = database.kv_get("observation_horizons") or {}
        obs = etat.get("observees") or []
        an = etat.get("derniere_analyse") or {}
        try:
            etudes = json.loads((ROOT / "config" / "recherche_resultats.json").read_text())
        except (OSError, ValueError):
            etudes = None
        return {
            "analyse": {"ts": an.get("ts"), "terminee_ms": an.get("terminee_ms"), "duree_s": an.get("duree_s"),
                        "marches": {m: {"conclusion": x.get("conclusion"), "etapes": x.get("etapes", [])[:12],
                                        "contexte_long": x.get("contexte_long"),
                                        "observation_ms": x.get("observation_ms")}
                                    for m, x in list((an.get("marches") or {}).items())[:12]}},
            "apprentissage": etat.get("synthese") or [],
            "observations": {"total": len(obs), "avec_issue": sum(1 for o in obs if o.get("issue")),
                             "refusees": sum(1 for o in obs if not o.get("achete"))},
            "strategies_autorisees": etat.get("strategies_autorisees") or [],
            "etudes": etudes,
            "note": "Une stratégie programmée n'est ni opérationnelle ni validée : seules celles listées comme autorisées "
                    "peuvent investir (aucune actuellement). L'apprentissage est une observation, sans capital engagé.",
        }

    @app.get("/api/actualites")
    def actualites(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Actualités détectées par le service `news` (refonte graphique), lues sur son volume en LECTURE SEULE.
        Contenu externe = DONNÉE : revalidé ici (types, longueurs, liens HTTPS seulement), jamais interprété."""
        return read_news(Path(os.environ.get("NELYQOR_NEWS_FILE", "/news/actualites.json")))

    @app.get("/api/bilan")
    def bilan_simulation(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Bilan financier de la simulation et apprentissage EN OMBRE (phase 8), calculés par le moteur (1/h)."""
        b = database.kv_get("bilan_simulation")
        if not b:
            return {"statut": "non disponible", "raison": "le moteur n'a pas encore publié de bilan (1 fois par heure)"}
        return {**b, "source": "copie d'affichage publiée par le moteur (lecture seule)", "capital": "FICTIF"}

    @app.get("/api/strategies")
    def strategies(_: Any = Depends(require_session)) -> dict[str, Any]:
        reg = [dict(r) for r in database.q("SELECT name,version,status,sha256,updated_ms FROM model_registry ORDER BY name")]
        exps = [dict(r) for r in database.q(
            "SELECT id,ts,kind,strategy,data_source,data_window,metrics,passed,notes FROM experiments "
            "WHERE kind IN ('holdout','oos') ORDER BY ts DESC LIMIT 100")]
        for e in exps:
            e["metrics"] = json.loads(e["metrics"])
        report = None
        lab_file = os.environ.get("NELYQOR_LAB_REPORT")
        if lab_file and Path(lab_file).exists():
            try:
                report = json.loads(Path(lab_file).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = None
        # tableau de suivi prospectif (scripts/suivi_prospectif.py), s'il est fourni à ce serveur : AFFICHAGE seul
        suivi = None
        suivi_file = os.environ.get("NELYQOR_SUIVI_PROSPECTIF")
        if suivi_file and Path(suivi_file).is_file():
            try:
                suivi = json.loads(Path(suivi_file).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                suivi = None
        return {"registre": reg, "experiences": exps, "rapport_lab": report, "suivi_prospectif": suivi}

    @app.get("/api/strategies/activite")
    def strategies_activite(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — une carte par stratégie (active ou de laboratoire) : marchés surveillés, positions ouvertes,
        achats, ventes, résultat réalisé net de frais, taux de réussite, dernier signal et raisons. Lecture seule."""
        from ..core.config import load_strategy_params
        from ..strategies.base import build_strategies
        from ..strategies.opportunites import DESCRIPTIONS
        from ..strategies.pro import STRATEGIES_PRO
        from .activite import activite

        hb = database.kv_get("engine_heartbeat") or {}
        mode = hb.get("mode", "simulation")
        try:
            actives = [s.name for s in build_strategies(load_strategy_params())]
        except Exception:  # noqa: BLE001 — configuration illisible : la carte le dit, rien n'est inventé
            actives = []
        cat = [{"nom": n, "libelle": n, "etat": "active"} for n in actives]
        cat += [{"nom": n, "libelle": d["libelle"], "etat": "laboratoire (désactivée)"} for n, d in DESCRIPTIONS.items()]
        cat += [{"nom": n, "libelle": n, "etat": "laboratoire (désactivée)"} for n in STRATEGIES_PRO]
        return {**activite(database, mode, cat, hb.get("n_markets")),
                "regles": DESCRIPTIONS, "source": "journal réel du moteur (lecture seule)"}

    @app.get("/api/strategies/apprentissage")
    def strategies_apprentissage(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — apprentissage à partir des positions clôturées : stratégie × condition de marché, après frais."""
        from .activite import apprentissage

        mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
        return apprentissage(database, mode, database.kv_get("positions_ouvertures", []) or [])

    @app.get("/api/opportunites_manquees")
    def opportunites_manquees(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — journal des opportunités manquées (observation seule), publié par le moteur."""
        j = database.kv_get("opportunites_manquees")
        if not isinstance(j, dict):
            return {"disponible": False, "raison": "aucun mouvement significatif suivi pour l'instant"}
        return {"disponible": True, **j, "source": "copie d'affichage publiée par le moteur (lecture seule)"}

    @app.get("/api/marqueurs/{market}")
    def marqueurs_marche(market: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — exécutions réelles du portefeuille sur ce marché (prix et heure exacts, stratégie, résultat)."""
        from .activite import cycles

        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market):
            raise HTTPException(400, "marché invalide")
        mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
        _, marq = cycles(database, mode, market)
        return {"marche": market, "mode": mode, "marqueurs": marq[-300:]}

    # ---------------------------------------------------------------- stratégies (mise à jour « Stratégies »)
    def labo() -> dict[str, Any] | None:
        return read_lab(Path(os.environ.get("NELYQOR_LABO_FILE", "/laboratoire/laboratoire.json")))

    @app.get("/api/robot")
    def robot(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Gestion du risque, explication du dernier cycle (analysés, opportunités, raisons, refus, risque, horaires) :
        copie d'affichage publiée par le moteur. PATCH 25 : profils manuels supprimés -> « gestion automatique »."""
        from ..portfolio import risque_auto as RA

        return {"profil": {"actif": RA.NOM, "libelle": RA.LIBELLE, "automatique": True,
                           "description": RA.description(), "migration": database.kv_get("risque_migration"),
                           "historique": (database.kv_get("profil_historique", []) or [])[-10:][::-1]},
                "filtres_actifs": database.kv_get("filtres_actifs_simulation", []) or [],
                "explication": database.kv_get("robot_explication"),
                "source": "copie d'affichage publiée par le moteur (lecture seule)"}

    @app.get("/api/robot/refus")
    def refus_suivi(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 23 — suivi EXPÉRIMENTAL des signaux refusés (observation seule) : synthèse par motif et 60 derniers
        signaux, avec le prix à 5, 15, 30, 60 et 240 min et le résultat hypothétique après frais."""
        etat = database.kv_get("suivi_refus_simulation") or {}
        if not isinstance(etat, dict) or not etat.get("signaux") and not etat.get("cumul"):
            return {"disponible": False, "raison": "aucun signal refusé suivi pour l'instant (publication à chaque cycle)"}
        derniers = list(etat.get("signaux") or [])[-60:][::-1]
        return {"disponible": True, "resume": etat.get("resume") or {}, "signaux": derniers,
                "source": "copie d'affichage publiée par le moteur (lecture seule, observation)"}

    @app.get("/api/robot/piliers/{market}")
    def piliers(market: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        if not (3 <= len(market) <= 24) or not all(ch.isalnum() or ch == "-" for ch in market):
            raise HTTPException(422, "marché invalide")
        pil = (database.kv_get("piliers") or {}).get("marches", {}).get(market.upper())
        if pil is None:
            return {"disponible": False, "raison": "marché non analysé au dernier cycle"}
        return pil

    @app.get("/api/laboratoire")
    def laboratoire(_: Any = Depends(require_session)) -> dict[str, Any]:
        from ..analyse.filtres import describe

        b = database.kv_get("bilan_simulation") or {}
        return {"laboratoire": labo(), "filtres": describe(),
                "filtres_actifs": database.kv_get("filtres_actifs_simulation", []) or [],
                "retour_experience": database.kv_get("retour_experience"),
                "apprentissage": b.get("apprentissage") if isinstance(b, dict) else None}

    @app.get("/api/orders")
    def orders(_: Any = Depends(require_session)) -> dict[str, Any]:
        it = [dict(r) for r in database.q("SELECT id,ts,mode,market,side,order_type,amount,amount_quote,price,post_only,"
                                          "strategy,status,last_error,details FROM intents ORDER BY ts DESC LIMIT 200")]
        fl = [dict(r) for r in database.q("SELECT * FROM fills ORDER BY ts DESC LIMIT 200")]
        nat = _natures(database)
        for f in fl:
            f["nature"] = nat.get(f["id"])
        return {"intentions": it, "fills": fl}

    @app.get("/api/decisions")
    def decisions(_: Any = Depends(require_session)) -> list[dict[str, Any]]:
        rows = [dict(r) for r in database.q("SELECT * FROM decisions ORDER BY ts DESC LIMIT 200")]
        for r in rows:
            r["reasons"], r["details"] = json.loads(r["reasons"]), json.loads(r["details"])
        return rows

    @app.get("/api/flows")
    def flows(_: Any = Depends(require_session)) -> list[dict[str, Any]]:
        return [dict(r) for r in database.q("SELECT * FROM external_flows ORDER BY ts DESC LIMIT 200")]

    @app.get("/api/incidents")
    def incidents(_: Any = Depends(require_session)) -> dict[str, Any]:
        engine_audit = [{**dict(r), "source": "moteur"} for r in database.q(
            "SELECT ts,actor,action,ok,details FROM audit ORDER BY ts DESC LIMIT 100")]
        api_audit = [{**dict(r), "source": "api"} for r in adb.q(
            "SELECT ts,actor,action,ok,details FROM audit ORDER BY ts DESC LIMIT 100")]
        merged = sorted(engine_audit + api_audit, key=lambda r: int(r["ts"] or 0), reverse=True)[:100]
        return {"notifications": [dict(r) for r in database.q("SELECT * FROM notifications WHERE kind<>'transaction' ORDER BY ts DESC LIMIT 50")],
                "audit": merged}

    @app.get("/api/commands/{cid}")
    def command_status(cid: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        # résultat : journal du MOTEUR (publié dans l'affichage) ; sinon la commande attend encore
        r = database.one("SELECT id,command,status,result FROM control_commands WHERE id=?", (cid,))
        if r is None:
            p = cmds.one("SELECT id,command FROM control_commands WHERE id=?", (cid,))
            if p is None:
                raise HTTPException(404)
            return {"id": p["id"], "command": p["command"], "status": "pending", "result": None}
        d = dict(r)
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    @app.get("/api/export/operations.csv")
    def export_ops(_: Any = Depends(require_session)) -> PlainTextResponse:
        rows = [{"date_utc": utc_iso(r["ts"]), "mode": r["mode"], "marche": r["market"], "sens": r["side"],
                 "quantite": r["amount"], "prix": r["price"], "montant_eur": str(D(r["amount"]) * D(r["price"])),
                 "commission": r["fee"], "devise_commission": r["fee_currency"], "commission_eur": r["fee_eur"],
                 "ordre": r["exchange_order_id"]} for r in database.q("SELECT * FROM fills ORDER BY ts")]
        rows += [{"date_utc": utc_iso(r["ts"]), "mode": r["mode"], "marche": r["symbol"], "sens": r["kind"],
                  "quantite": r["amount"], "prix": "", "montant_eur": r["value_eur"], "commission": "",
                  "devise_commission": "", "commission_eur": "", "ordre": r["id"]}
                 for r in database.q("SELECT * FROM external_flows ORDER BY ts")]
        return PlainTextResponse(rows_to_csv(rows) or "aucune opération\n", media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=operations.csv"})

    @app.get("/api/export/fiscal")
    def export_fiscal(year: int, _: Any = Depends(require_session)) -> dict[str, Any]:
        if not 2020 <= year <= 2100:
            raise HTTPException(422, "année invalide")
        # année civile en heure de Paris (indépendant du fuseau du serveur)
        a = int(datetime(year, 1, 1, tzinfo=PARIS).timestamp() * 1000)
        b = int(datetime(year + 1, 1, 1, tzinfo=PARIS).timestamp() * 1000)
        fills = database.q("SELECT * FROM fills WHERE mode='real' AND ts<? ORDER BY ts", (b,))
        acqs, cess = [], []
        for f in fills:
            gross = D(f["amount"]) * D(f["price"])
            fee = D(f["fee_eur"] or 0)
            if f["side"] == "buy":
                acqs.append(Acquisition(f["ts"], gross + fee))
            elif f["ts"] >= a:
                snap = database.one("SELECT positions_eur, equity_eur FROM equity_snapshots WHERE mode='real' AND ts<=? "
                                    "ORDER BY ts DESC LIMIT 1", (f["ts"],))
                v = D(snap["positions_eur"]) if snap else gross
                cess.append(Cession(f["ts"], f["market"].split("-")[0], gross - fee, fee, max(v, gross)))
        res = compute_2086(acqs, cess)
        res["note_valorisation"] = ("V approximée par le dernier snapshot de positions du robot ; inclure les actifs "
                                    "numériques détenus ailleurs par le foyer.")
        return json.loads(json.dumps(res, default=str))

    # ---------------------------------------------------------------- contrôle
    @app.post("/api/control/pause")
    def pause(request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("pause", {"reason": "pause manuelle (iPhone)"}, request)

    @app.post("/api/control/emergency_stop")
    def emergency(request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("emergency_stop", {}, request)

    @app.post("/api/control/resume")
    def resume(request: Request, body: SignedFields | None = None, _: Any = Depends(require_session)) -> dict[str, Any]:
        # signature transmise telle quelle : seul le moteur peut la vérifier (reprise vers le réel)
        return command("resume", body.model_dump() if body else {}, request)

    @app.post("/api/control/deactivate_real")
    def deactivate(request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("deactivate_real", {}, request)

    @app.post("/api/control/activate_real")
    def activate_real(body: RealBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        reauth(body.password, body.code, request, "demande activation réel")
        return command("activate_real", {"password_ok": True, "confirmation": body.confirmation,
                                         **body.model_dump(exclude={"password", "confirmation"})}, request)

    @app.get("/api/command_salt")
    def command_salt(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Sel PUBLIC de dérivation de la clé de signature (la clé elle-même n'existe que côté moteur)."""
        from ..core.command_sig import ITER

        p = s.secrets_dir / "owner_command_salt"
        return {"salt": p.read_text().strip() if p.exists() else None, "iterations": ITER}

    @app.post("/api/control/liquidation_estimate")
    def liq_est(request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("liquidation_estimate", {}, request)

    @app.post("/api/control/liquidation_confirm")
    def liq_conf(body: LiquidationBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        reauth(body.password, body.code, request, "liquidation")
        return command("liquidation_confirm", {"password_ok": True, "confirmation": body.confirmation,
                                               "estimate_id": body.estimate_id,
                                               **body.model_dump(include={"signature", "sig_ts", "sig_nonce", "sig_fields"})},
                       request)

    # ------------------------------------------------------------ PATCH 14 : Opportunity Radar et haute fréquence
    # ------------------------------------------------------------ PATCH 14 (accueil) : vue globale des portefeuilles
    @app.get("/api/portefeuilles")
    def portefeuilles(periode: str = "24h", _: Any = Depends(require_session)) -> dict[str, Any]:
        """Trois portefeuilles FICTIFS INDÉPENDANTS (principal + adaptatifs 500 € et 100 €), en UNE requête : soldes,
        résultats, courbes, positions, transactions et date de démarrage. Lecture seule de la copie d'affichage :
        aucune comptabilité fusionnée (le cumul n'est qu'une somme affichée), aucun point inventé ni lissé."""
        per = {"1h": "1h", "24h": "24h", "7j": "7j", "1m": "30j", "max": "tout"}.get(periode)
        if per is None:
            raise HTTPException(400, "période inconnue")
        now = int(time.time() * 1000)
        pf, cb = portfolio(None), courbe(per, None)
        mode = pf["mode"]
        dern = database.one("SELECT cash_eur, positions_eur FROM equity_snapshots WHERE mode=? ORDER BY ts DESC LIMIT 1", (mode,))
        debut = database.one("SELECT MIN(ts) t FROM equity_snapshots WHERE mode=?", (mode,))
        fills = [dict(r) for r in database.q("SELECT id, ts, market, side, amount, price, fee_eur, mode FROM fills WHERE mode=? "
                                             "ORDER BY ts DESC LIMIT 30", (mode,))]
        cap0 = D(pf["capital_initial_eur"]) + D(pf["apports_nets_eur"])
        detail = pf.get("positions_detail") or {}
        principal = {
            "cle": "principal", "nom": "Principal", "sous_titre": "Stratégie actuelle", "capital_initial_eur": str(cap0),
            "valeur_eur": pf["equity_eur"], "resultat_eur": pf["pnl_trading_eur"],
            "rendement": pf["rendement_simple"],   # PATCH 23 : même calcul et même valorisation que /api/portfolio
            "disponible_eur": dern["cash_eur"] if dern else None, "investi_eur": dern["positions_eur"] if dern else None,
            "debut_ms": int(debut["t"]) if debut and debut["t"] else None, "debut_note": "premier instantané enregistré",
            "strategie": "Stratégie actuelle du moteur (gestion automatique du risque)",
            "positions": [{"marche": m, "quantite": d.get("quantite"), "cout_moyen_eur": d.get("cout_moyen_eur")} for m, d in detail.items()],
            "transactions": fills, "valorisation_perimee": bool(pf.get("valorisation_perimee")),
            "points": [[p["t"], p["v"]] for p in cb["points"]], "frais_eur": pf["frais_eur"]}
        # PATCH 15 : portefeuilles adaptatifs ARRÊTÉS et archivés — consultables à part, hors du total et du graphique
        arch_statut = database.kv_get("archive_adaptatifs_statut") or {}
        arch = (database.kv_get("archive_adaptatifs") or {}) if arch_statut.get("statut") == "reussi" else {}
        hf = (arch.get("derniere_publication") if arch else (database.kv_get("haute_frequence") or {}).get("adaptatif")) or {}
        cs = (arch.get("courbes") if arch else database.kv_get("adaptatif_courbes")) or {}
        debut_c = (cs.get("courbes") or {})
        dur = COURBE_PERIODES[per]
        adapt: list[dict[str, Any]] = []
        for cle, nom, sous in (("500", "Adaptatif 500", "Trading court terme"), ("100", "Adaptatif 100", "Petit capital")):
            a = (hf.get("portefeuilles") or {}).get(cle)
            c = debut_c.get(cle) or {}
            src = c.get("min") if per in ("1h", "24h") else c.get("h") if per in ("7j", "30j") else c.get("j")
            pts = [x for x in (src or []) if dur is None or x[0] >= now - dur]
            if per == "tout" and c.get("min"):     # « MAX » : jours, puis les dernières minutes (points réels)
                pts = [x for x in pts if x[0] < c["min"][-1][0]] + c["min"][-1:]
            if len(pts) > COURBE_POINTS:            # au plus ~360 points : le DERNIER point réel de chaque intervalle
                pas = max(1, (pts[-1][0] - pts[0][0]) // COURBE_POINTS + 1)
                pts = [x for i, x in enumerate(pts) if i == len(pts) - 1 or pts[i + 1][0] // pas != x[0] // pas]
            capital = (a or {}).get("capital") or float(cle)
            val = (a or {}).get("valeur_eur")
            adapt.append({
                "cle": cle, "nom": nom, "sous_titre": sous, "capital_initial_eur": str(capital), "valeur_eur": None if val is None else str(val),
                "resultat_eur": None if val is None else str(round(val - capital, 4)),
                "rendement": None if val is None else str(round(val / capital - 1, 6)),
                "disponible_eur": None if a is None else str(a.get("especes")), "investi_eur": None if a is None else str(a.get("investi_eur")),
                "debut_ms": (cs.get("debut_ms") or {}).get(cle) or (a or {}).get("debut_ms"),
                "debut_note": (cs.get("debut_note") or {}).get(cle) or (a or {}).get("debut_note"),
                "suivi_depuis_ms": min([x[0] for k in ("min", "h", "j") for x in (c.get(k) or [])[:1]], default=None),
                "strategie": "Trading adaptatif à court terme — OBSERVATION (portefeuille virtuel, aucun ordre)",
                "positions": [{"marche": m, **q} for m, q in ((a or {}).get("positions") or {}).items()],
                "transactions": list(reversed((a or {}).get("dernieres") or [])), "operations": (a or {}).get("operations"),
                "frais_eur": None if a is None else str(a.get("frais_eur")), "points": pts, "valeur_ts": (a or {}).get("valeur_ts"),
                "archive": True, "arrete_ms": arch.get("arrete_ms")})
        tous = [principal]
        archives, adapt = adapt, []
        # cumul AFFICHÉ (pas une comptabilité) : uniquement aux instants où les TROIS valeurs réelles sont connues
        # (dernière valeur relevée de chaque portefeuille, si elle a moins de 10 min) ; aucun point avant le démarrage
        cumul = []
        idx = [0] * len(adapt)
        for t, v in principal["points"]:
            tot, ok = D(str(v)), True
            for k, a in enumerate(adapt):
                serie: list[Any] = a["points"] or []
                while idx[k] + 1 < len(serie) and serie[idx[k] + 1][0] <= t:
                    idx[k] += 1
                if not serie or serie[idx[k]][0] > t or t - serie[idx[k]][0] > max(600_000, cb["intervalle_ms"] * 2):
                    ok = False
                    break
                tot += D(str(serie[idx[k]][1]))
            if ok:
                cumul.append([t, str(tot.quantize(D("0.01")))])
        vals = [x["valeur_eur"] for x in tous]
        total = sum((D(str(v)) for v in vals), D(0)) if all(v is not None for v in vals) else None
        cap = sum((D(x["capital_initial_eur"]) for x in tous), D(0))
        return {"periode": periode, "mode": mode, "maintenant_ms": now, "portefeuilles": tous, "archives": archives,
                "archive_statut": {k: arch_statut.get(k) for k in ("statut", "ts", "tentatives", "erreur")} if arch_statut else None,
                "total": {"capital_initial_eur": str(cap), "valeur_eur": None if total is None else str(total.quantize(D("0.01"))),
                          "resultat_eur": None if total is None else str((total - cap).quantize(D("0.01"))),
                          "rendement": None if total is None or cap <= 0 else str(((total - cap) / cap).quantize(D("0.000001"))),
                          "points": cumul, "depuis_ms": cumul[0][0] if cumul else None},
                "note": ("Portefeuille principal en argent RÉEL." if mode == "real" else "Portefeuille principal FICTIF (simulation).")
                        + " Les portefeuilles adaptatifs (virtuels) sont arrêtés et archivés : leurs résultats restent consultables,"
                          " aucun euro virtuel n'a été transféré.",
                "source": "valeurs réellement enregistrées (instantanés du moteur, relevés par minute des portefeuilles virtuels) — aucun point inventé"}

    # ------------------------------------------------------------ Version 2026.12 : portefeuilles EXPÉRIMENTAUX
    @app.get("/api/essai")
    def essai(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Résultats du moteur d'essai (service isolé), en LECTURE SEULE pour l'onglet IA. Ces portefeuilles sont
        fictifs, séparés et ne sont JAMAIS additionnés au portefeuille principal (ni au capital, ni au graphique)."""
        p = Path(os.environ.get("NELYQOR_ESSAI_DIR", "/essai")) / "etat.json"
        base = {"isole": True, "additionne_au_principal": False, "trading_reel": False,
                "note": "Portefeuilles expérimentaux FICTIFS, isolés en arrière-plan : leurs résultats ne sont pas "
                        "additionnés au portefeuille principal. Aucune méthode n'est déclarée rentable sur cette base."}
        try:
            e = json.loads(p.read_text())
        except (OSError, ValueError):
            return {**base, "disponible": False, "portefeuilles": [],
                    "raison": "moteur d'essai non démarré sur ce serveur (aucun résultat publié)"}
        now = int(time.time() * 1000)
        t = int(e.get("t_ms") or 0)
        m = e.get("mesures") or {}
        bras = []
        for b in e.get("bras") or []:
            nom = str(b.get("nom", ""))
            meth, _sep, cap = nom.rpartition("_")
            bras.append({k: b.get(k) for k in ("nom", "capital", "valeur", "resultat", "tresorerie", "achats", "ventes",
                                                "frais_eur", "stops_executes", "erreurs", "pause", "evaluations",
                                                "signaux", "demarrages", "depuis_ms", "positions", "baisse_max")}
                        | {"methode": meth or nom})
        return {**base, "disponible": True, "t_ms": t, "age_ms": max(0, now - t) if t else None,
                "perime": not t or now - t > 5 * 60_000, "portefeuilles": bras, "marches": e.get("marches") or [],
                "mesures": {k: m.get(k) for k in ("cycles", "erreurs_source", "livres_perimes", "surveillances",
                                                   "surveillance_s", "duree_s")}}

    # ------------------------------------------------------------ PATCH 14.1 : historique des investissements
    hist_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _positions_pf(pf: str) -> list[dict[str, Any]]:
        """Positions du portefeuille (reconstruites depuis le journal ; mémoire de 5 s pour la pagination)."""
        from . import historique as H
        c = hist_cache.get(pf)
        if c is not None and time.monotonic() - c[0] < 5:
            return c[1]
        if pf == "principal":
            mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
            xs = H.principal(database, mode)
        else:
            xs = H.adaptatif(database, pf)
        hist_cache[pf] = (time.monotonic(), xs)
        return xs

    @app.get("/api/historique")
    def historique(portefeuille: str = "principal", onglet: str = "en_cours", periode: str = "tout", page: int = 0,
                   _: Any = Depends(require_session)) -> dict[str, Any]:
        """Achats en cours / vendus d'UN portefeuille (comptabilités séparées), filtrés et paginés (20 par page)."""
        from . import historique as H
        if portefeuille not in ("principal", "500", "100") or onglet not in ("en_cours", "vendus") \
                or periode not in H.PERIODES_HIST or not 0 <= page <= 10_000:
            raise HTTPException(400, "paramètre invalide")
        now = int(time.time() * 1000)
        xs = _positions_pf(portefeuille)
        debut = H.debut_periode(periode, now)
        sel = H.filtrer(xs, onglet, debut)
        vendus = sel if onglet == "vendus" else H.filtrer(xs, "vendus", debut)
        part = sel[page * H.PAGE:(page + 1) * H.PAGE]
        return {"portefeuille": portefeuille, "onglet": onglet, "periode": periode, "page": page, "par_page": H.PAGE,
                "total": len(sel), "suivant": (page + 1) * H.PAGE < len(sel), "positions": [H.resume(p) for p in part],
                "compteurs": {"en_cours": len(H.filtrer(xs, "en_cours", debut)), "vendus": len(vendus)},
                "bilan": H.bilan(vendus), "maintenant_ms": now,
                "bilan_theses": H.bilan_theses(xs) if portefeuille == "principal" else None,
                "source": "journal enregistré du moteur (aucune valeur inventée ; « — » = non enregistré)"}

    @app.get("/api/historique/{portefeuille}/{pid}")
    def historique_detail(portefeuille: str, pid: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Fiche d'un investissement : exécutions, frais, raisons, et cours ENREGISTRÉS autour (marqueurs)."""
        if portefeuille not in ("principal", "500", "100") or not re.fullmatch(r"[A-Za-z0-9._:\-]{1,160}", pid):
            raise HTTPException(400, "paramètre invalide")
        p = next((x for x in _positions_pf(portefeuille) if x["id"] == pid), None)
        if p is None:
            raise HTTPException(404, "investissement introuvable")
        now = int(time.time() * 1000)
        t0 = min([e["ts"] for e in p["executions"] if e.get("ts")] or [now])
        t1 = p.get("cloture_ms") or now
        marge = max(3 * 3_600_000, (t1 - t0) // 4)
        a, b = t0 - marge, min(now, t1 + marge)
        pts: list[list[float]] = []
        source = None
        g = database.kv_get(f"graphique_{p['marche']}") or {}
        for iv in ("1m", "5m", "15m", "1h"):          # bougies fines publiées pour une position détenue, si elles couvrent
            bs = [[int(x[0]), float(x[4])] for x in (g.get("bougies") or {}).get(iv) or [] if a <= int(x[0]) <= b]
            if len(bs) >= 2 and bs[0][0] <= t0:
                pts, source = bs, f"bougies {iv} publiées par le moteur (clôtures)"
                break
        if not pts:
            pts = [[int(r["ts"]), float(r["close"])] for r in database.q(
                "SELECT ts, close FROM candles WHERE market=? AND interval='1h' AND ts BETWEEN ? AND ? ORDER BY ts",
                (p["marche"], a - 3_600_000, b))]
            source = "cours horaires enregistrés (clôtures 1 h)" if len(pts) >= 2 else None
        if len(pts) > 400:
            pas = (pts[-1][0] - pts[0][0]) // 400 + 1
            pts = [x for i, x in enumerate(pts) if i == len(pts) - 1 or pts[i + 1][0] // pas != x[0] // pas]
        marqueurs = [{"ts": e["ts"], "prix": e["prix"], "sens": e["sens"], "nature": e["nature"]}
                     for e in p["executions"] if e.get("ts") and e.get("prix")]
        return {"position": p, "graphique": {"points": pts if source else [], "source": source,
                                             "marqueurs": marqueurs,
                                             "note": None if source else "aucun cours enregistré sur cette période : seuls les "
                                                                         "prix d'exécution sont affichés"}}

    @app.get("/api/radar")
    def radar(_: Any = Depends(require_session)) -> dict[str, Any]:
        p = Path(os.environ.get("NELYQOR_RADAR_FILE", "/news/radar.json"))
        try:
            r = json.loads(p.read_text()) if p.exists() and p.stat().st_size < 5_000_000 else None
        except Exception:  # noqa: BLE001
            r = None
        try:
            ops = [dict(x) for x in database.q("SELECT * FROM opportunites ORDER BY ts DESC LIMIT 200")]
        except Exception:  # noqa: BLE001 — copie d'affichage antérieure au patch 14
            ops = []
        for o in ops:
            for k in ("conditions", "raisons", "execution"):
                try:
                    o[k] = json.loads(o[k] or "null")
                except ValueError:
                    o[k] = None
        hf = database.kv_get("haute_frequence") or {}
        return {"radar": r, "opportunites": ops, "haute_frequence": {"ts": hf.get("ts"), "mesures": hf.get("mesures")},
                "evenementiel": hf.get("evenementiel"), "anticipation": hf.get("anticipation"), "sorties_dynamiques": hf.get("sorties_dynamiques"), "adaptatif": hf.get("adaptatif"), "mode": (database.kv_get("radar_mode") or {}).get("mode", "observation"),
                "maintenant_ms": int(time.time() * 1000)}

    @app.get("/api/haute_frequence/{market}")
    def haute_frequence(market: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market):
            raise HTTPException(400, "marché invalide")
        hf = database.kv_get("haute_frequence") or {}
        return {"ts": hf.get("ts"), "analyse": (hf.get("marches") or {}).get(market)}

    @app.get("/api/baleines")
    def baleines(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 21 — surveillance des baleines : publication du moteur (données publiques Bitvavo), mode courant."""
        pub = database.kv_get("baleines") or {}
        mode = (database.kv_get("baleines_mode") or {}).get("mode", "observation")
        return {**pub, "mode": mode, "publie": bool(pub), "maintenant_ms": int(time.time() * 1000)}

    @app.post("/api/control/baleines_mode")
    def baleines_mode(body: BaleinesModeBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("set_baleines_mode", {"mode": body.mode}, request)

    @app.post("/api/control/radar_mode")
    def radar_mode(body: RadarModeBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("set_radar_mode", {"mode": body.mode}, request)

    # ------------------------------------------------------------ PATCH 9 : fiche détaillée d'une position
    @app.get("/api/positions/cloturees")
    def positions_cloturees(_: Any = Depends(require_session)) -> dict[str, Any]:
        mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
        return {"mode": mode, "positions": _cloturees(database, mode)[-100:][::-1]}

    @app.get("/api/positions/{market}/prix")
    def position_prix(market: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 10 — léger (quelques octets) : dernier cours publié par le moteur et heure des dernières bougies lues."""
        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market):
            raise HTTPException(400, "marché invalide")
        g = database.kv_get(f"graphique_{market}") or {}
        return {"direct": (database.kv_get("prix_direct", {}) or {}).get(market), "bougies_lues_ms": g.get("lu_ms"),
                "maintenant_ms": int(time.time() * 1000)}

    @app.get("/api/positions/{market}")
    def position_detail(market: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Données RÉELLES seulement : bougies publiées par le moteur, décision d'achat enregistrée à l'ouverture,
        état de protection relu par le moteur, ordres de protection, exécutions et positions clôturées."""
        if not re.fullmatch(r"[A-Z0-9]{1,15}-EUR", market):
            raise HTTPException(400, "marché invalide")
        mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
        ouv = [o for o in (database.kv_get("positions_ouvertures", []) or [])
               if isinstance(o, dict) and o.get("marche") == market and o.get("mode") == mode]
        stops = [{"ts": int(r["ts"]), "statut": r["status"], "type": r["order_type"], "quantite": r["amount"],
                  "declencheur": (json.loads(r["details"] or "{}") or {}).get("trigger_amount"),
                  "maj_ms": r["updated_ms"]}
                 for r in database.q("SELECT * FROM intents WHERE mode=? AND market=? AND side='sell' AND order_type IN "
                                     "('stopLoss','stopLossLimit') ORDER BY ts", (mode, market))]
        fills = [dict(r) for r in database.q("SELECT id, ts, side, amount, price, fee_eur FROM fills WHERE mode=? AND "
                                             "market=? ORDER BY ts", (mode, market))]
        nat = _natures(database)
        for f in fills:
            f["nature"] = nat.get(f["id"])
        return {"marche": market, "mode": mode, "graphique": database.kv_get(f"graphique_{market}"),
                "ouverture": ouv[-1] if ouv else None, "ouvertures": ouv[-20:],
                "protection": (database.kv_get(f"protections_{mode}", {}) or {}).get(market),
                "meta": (database.kv_get(f"position_meta_{mode}", {}) or {}).get(market),
                "stops": stops[-30:], "executions": fills[-100:], "cloturees": _cloturees(database, mode, market)[-30:][::-1],
                "frais_taux": _frais_simulation(),
                "securisation": _securisation_position(database, mode, market, ouv[-1] if ouv else None)}

    # ------------------------------------------------------------ PATCH 30 : bilans quotidiens et dossier vidéo
    @app.get("/api/bilans")
    def bilans_liste(_: Any = Depends(require_session)) -> dict[str, Any]:
        """Historique des bilans quotidiens FINAUX (tous conservés) + bilan provisoire de la journée en cours."""
        rows = database.q("SELECT jour, statut, ts, resume FROM bilans_quotidiens WHERE mode='simulation' "
                          "ORDER BY jour DESC LIMIT 400")
        prov = database.kv_get("bilan_quotidien_provisoire_simulation")
        return {"provisoire": _resume_bilan_api(prov) if prov else None,
                "finaux": [{**json.loads(r["resume"] or "{}"), "jour": r["jour"], "statut": r["statut"],
                            "genere_ms": r["ts"]} for r in rows],
                "depuis": database.kv_get("bilan_quotidien_depuis"), "capital": "FICTIF (simulation)"}

    @app.get("/api/bilans/{jour}")
    def bilan_jour(jour: str, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Bilan d'une journée (final, ou provisoire pour la journée en cours) et son dossier vidéo, régénéré à la demande
        à partir du bilan enregistré (jamais à partir de données reconstituées)."""
        from ..bilan import video as V
        b = _bilan(database, jour)
        exp = V.export(b)
        return {"bilan": V.nettoyer(b), "dossier_video": exp["dossier"], "fichiers": exp["fichiers"]}

    # ------------------------------------------------------------ PATCH 17 : diagnostic intégré
    @app.get("/api/diagnostic")
    def diagnostic(_: Any = Depends(require_session)) -> dict[str, Any]:
        """État technique en LECTURE SEULE, sans aucun secret : liste blanche de champs (jamais de clé, de mot de passe,
        de phrase, d'adresse IP ni de message d'exception brut). Chaque bloc est indépendant : une source illisible est
        dite illisible, jamais présentée comme saine."""
        now = int(time.time() * 1000)
        hb = database.kv_get("engine_heartbeat")
        etats = _etats_distincts(hb, now)
        hbd = hb or {}
        moteur = {"vivant": hb is not None and now - hb["ts"] <= 120_000 and not hbd.get("boucle_figee"),
                  "dernier_battement_age_s": round((now - hb["ts"]) / 1000, 1) if hb else None,
                  "dernier_cycle_age_s": round((now - int(hbd["last_cycle_ms"])) / 1000, 1) if hbd.get("last_cycle_ms") else None,
                  "boucle_figee": bool(hbd.get("boucle_figee")), "mode": hbd.get("mode", "simulation"),
                  "marches_suivis": hbd.get("n_markets"), "derniere_erreur": etats.get("derniere_erreur"),
                  "bougies_non_relues": etats.get("bougies_non_relues", 0),
                  # PATCH 18 (P0) : la décision d'achat tourne-t-elle vraiment ? (âge de la dernière décision évaluée)
                  "derniere_decision_age_s": round((now - int(hbd["dernier_decide_ms"])) / 1000, 1)
                  if hbd.get("dernier_decide_ms") else None,
                  "cycles_decision": hbd.get("cycles_decision"),
                  "duree_derniere_decision_s": round(int(hbd["duree_decide_ms"]) / 1000, 1)
                  if hbd.get("duree_decide_ms") is not None else None,
                  "erreurs_isolees": {k: [str(x)[:40] for x in (hbd.get("erreurs_isolees") or {}).get(k, [])][:20]
                                      for k in ("positions", "analyse")},
                  "disque": {k: (hbd.get("disque") or {}).get(k) for k in ("niveau", "libre_mo", "ecritures_suspendues")}}
        donnees = {k: etats.get(k) for k in ("etat_donnees", "donnees_fraiches", "donnees_age_s", "seuil_fraicheur_s")}
        donnees["derniere_donnee"] = paris_str(int(hbd["last_data_ms"])) if hbd.get("last_data_ms") else None
        bitvavo = {"lecture_des_prix": "en échec" if hbd.get("carnets_en_echec") else "ok" if hb else "inconnue",
                   "flux_fige": bool(hbd.get("flux_fige")), "websocket": etats.get("flux_temps_reel")}
        # moteur d'essai : même lecture que /api/essai (fichier en lecture seule), résumé
        try:
            e = json.loads((Path(os.environ.get("NELYQOR_ESSAI_DIR", "/essai")) / "etat.json").read_text())
            t = int(e.get("t_ms") or 0)
            essai: dict[str, Any] = {"demarre": True, "age_s": round((now - t) / 1000, 1) if t else None,
                                     "perime": not t or now - t > 5 * 60_000, "portefeuilles": len(e.get("bras") or []),
                                     "erreurs_source": (e.get("mesures") or {}).get("erreurs_source"),
                                     "isole": True, "additionne_au_principal": False}
        except (OSError, ValueError, TypeError):
            essai = {"demarre": False, "note": "aucun résultat publié (service « essai » arrêté ou non installé)"}
        mode = moteur["mode"]
        prot = database.kv_get(f"protections_{mode}", {}) or {}
        non_prot = sorted(m for m, x in prot.items() if isinstance(x, dict) and not x.get("protege"))
        jour = now - 86_400_000
        alertes = [{"date": paris_str(int(r["ts"])), "type": r["kind"], "gravite": r["severity"],
                    "message": str(r["message"])[:240]} for r in database.q(
                    "SELECT ts, kind, severity, message FROM notifications WHERE kind<>'transaction' ORDER BY ts DESC "
                    "LIMIT 10")]
        n_arret = database.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection' AND ts>=?", (jour,))
        protections = {"positions_suivies": len(prot), "non_protegees": non_prot,
                       "alertes_arret_protection_24h": int(n_arret["n"]) if n_arret else 0}
        du = shutil.disk_usage(s.display_file.parent if s.display_file.parent.exists() else Path("."))
        maj = lire_etat_maj(Path(os.environ.get("NELYQOR_MAJ_ETAT", "/maj/etat.json")))
        installee = (maj.get("installee") or {}) if isinstance(maj.get("installee"), dict) else {}
        c_inst = str(installee.get("commit") or "")
        version = {"version": VERSION, "commit_en_service": COMMIT[:12],
                   "commit_du_depot": c_inst[:12] or None,
                   "coherent": None if COMMIT == "inconnu" or not c_inst else c_inst.startswith(COMMIT[:12])
                   or COMMIT.startswith(c_inst[:12]),
                   "mise_a_jour_en_cours": bool(maj.get("en_cours")),
                   "agent_installe": bool(maj.get("service_installe"))}
        return {"t": paris_str(now), "version": version, "moteur_principal": moteur, "donnees_de_marche": donnees,
                "bitvavo": bitvavo, "moteur_essai": essai, "protections": protections,
                "ressources": {"disque_libre_go": round(du.free / 1e9, 2), "disque_total_go": round(du.total / 1e9, 2),
                               "charge_1min": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                               "memoire_go": _meminfo()},
                "reel": {"autorise_cote_serveur": s.real_trading_server_flag, "mode": mode},
                "dernieres_alertes": alertes,
                "note": "Diagnostic en lecture seule. Aucun mot de passe, aucune clé ni phrase n'est jamais affiché."}

    # ------------------------------------------------------------ PATCH 8 : mises à jour depuis l'iPhone
    @app.get("/api/mises_a_jour")
    def mises_a_jour(_: Any = Depends(require_session)) -> dict[str, Any]:
        """État publié par l'agent de mise à jour de l'HÔTE (fichier monté en lecture seule). L'API n'a accès ni à Docker
        ni au système : elle ne fait que relayer une demande signée au moteur, qui la transmet à l'agent."""
        return lire_etat_maj(Path(os.environ.get("NELYQOR_MAJ_ETAT", "/maj/etat.json")))

    @app.post("/api/control/mise_a_jour")
    def mise_a_jour(body: MajBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        reauth(body.password, body.code, request, "mise à jour (mot de passe et phrase)")
        return command("update_request", {"password_ok": True, "commit": body.commit,
                                          **body.model_dump(include={"signature", "sig_ts", "sig_nonce", "sig_fields"})},
                       request)

    # ------------------------------------------------------------ PATCH 14.2 : clés d'accès (Face ID)
    from .passkeys_web import PasskeysWeb
    from .passkeys_web import config as pk_config
    pkw = PasskeysWeb()

    def registre() -> list[dict[str, Any]]:
        r = database.kv_get("passkeys", []) or []
        return [x for x in r if isinstance(x, dict)]

    def pk_relais(name: str, body: PkAutoBody, request: Request, extra: dict[str, Any], action: str) -> dict[str, Any]:
        try:
            pkw.verifier_autorisation(registre(), body.autorisation, body.assertion)
        except ValueError as e:
            audit("owner", action, ip_of(request), False, {"raison": str(e)[:200]})
            raise HTTPException(403, str(e)) from e
        return command(name, {**extra, "passkey": {"autorisation": body.autorisation, "assertion": body.assertion}},
                       request)

    @app.get("/api/passkeys")
    def passkeys(_: Any = Depends(require_session)) -> dict[str, Any]:
        rp, origine = pk_config()
        return {"rp_id": rp, "origine": origine, "disponible": bool(rp),
                "cles": [{k: x.get(k) for k in ("id", "nom", "cree_ms", "revoquee_ms", "utilisee_ms")} for x in registre()]}

    @app.post("/api/passkeys/options_inscription")
    def pk_options(body: ReauthBody, request: Request, sess: Any = Depends(require_session)) -> dict[str, Any]:
        """Ajout d'une clé : mot de passe ET code à 6 chiffres exigés ici (une session ouverte ne suffit pas), puis la
        phrase de signature au moment de l'inscription (vérifiée par le moteur)."""
        reauth(body.password, body.code, request, "clé d'accès : début d'inscription")
        try:
            return pkw.options_inscription(sess.sid, [x["id"] for x in registre() if x.get("id")])
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/passkeys/inscrire")
    def pk_inscrire(body: PkInscrireBody, request: Request, sess: Any = Depends(require_session)) -> dict[str, Any]:
        try:
            v = pkw.verifier_inscription(sess.sid, body.jeton, body.credential, body.cle_publique)
        except ValueError as e:
            audit("owner", "clé d'accès : inscription refusée", ip_of(request), False, {"raison": str(e)[:200]})
            raise HTTPException(403, str(e)) from e
        except Exception as e:  # noqa: BLE001 — réponse de l'authentificateur rejetée par py_webauthn
            raise HTTPException(403, f"inscription refusée : {str(e)[:160]}") from e
        return command("passkey_enroll", {"password_ok": True, "nom": body.nom, **v,
                                          **body.model_dump(include={"signature", "sig_ts", "sig_nonce", "sig_fields"})},
                       request)

    @app.get("/api/passkeys/defi")
    def pk_defi(_: Any = Depends(require_session)) -> dict[str, Any]:
        rp, _o = pk_config()
        if not rp:
            raise HTTPException(409, "domaine non configuré (NELYQOR_DOMAIN) : clés d'accès indisponibles")
        return {"defi": pkw.nouveau_defi(), "rp_id": rp, "expire_s": 300,
                "cles": [x["id"] for x in registre() if x.get("id") and not x.get("revoquee_ms")]}

    @app.post("/api/passkeys/essai")
    def pk_essai(body: PkAutoBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return pk_relais("passkey_test", body, request, {}, "clé d'accès : essai")

    @app.post("/api/passkeys/revoquer")
    def pk_revoquer(body: PkRevoqueBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Révocation : Face ID (n'importe quelle clé active) OU mot de passe + code + phrase de signature."""
        if body.autorisation is not None and body.assertion is not None:
            return pk_relais("passkey_revoke", PkAutoBody(autorisation=body.autorisation, assertion=body.assertion),
                             request, {"cible": body.cible}, "clé d'accès : révocation")
        reauth(body.password, body.code, request, "clé d'accès : révocation (phrase)")
        return command("passkey_revoke", {"cible": body.cible, "password_ok": True,
                                          **body.model_dump(include={"signature", "sig_ts", "sig_nonce", "sig_fields"})},
                       request)

    @app.post("/api/control/mise_a_jour_faceid")
    def mise_a_jour_faceid(body: MajFaceIdBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Installation (ou retour arrière) autorisée par Face ID : l'autorisation signée par la clé d'accès porte
        l'action et le commit exacts ; le moteur PUIS l'agent de l'hôte la revérifient indépendamment."""
        if body.autorisation.get("commit") != body.commit:
            raise HTTPException(422, "l'autorisation Face ID porte sur une autre version")
        return pk_relais("update_request", body, request, {"commit": body.commit}, "mise à jour (Face ID)")

    @app.post("/api/control/essai_signature")
    def essai_signature(body: SigTestBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Diagnostic : mot de passe et code vérifiés ici, phrase de signature vérifiée par le moteur. Aucun effet."""
        reauth(body.password, body.code, request, "essai de la phrase de signature")
        return command("signature_test", body.model_dump(include={"signature", "sig_ts", "sig_nonce", "sig_fields"}), request)

    @app.post("/api/control/profil")
    def set_profil(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 25 : profils manuels supprimés. Une application ancienne qui envoie encore un profil reçoit 410 ; rien
        n'est transmis au moteur."""
        raise HTTPException(410, "les profils de risque manuels ont été supprimés : gestion automatique du risque")

    @app.post("/api/control/capital_fictif")
    def capital_fictif(body: CapitalBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        if not body.confirmation:
            raise HTTPException(422, "confirmation requise")
        return command("add_sim_capital", {"montant": body.montant.replace(",", ".")}, request)

    # ------------------------------------------------------------ PATCH 25 : mode expérimental (simulation)
    @app.get("/api/experimental")
    def experimental(_: Any = Depends(require_session)) -> dict[str, Any]:
        """État, règles, journal et bilan APRÈS FRAIS des positions expérimentales (simulation seulement)."""
        from ..portfolio import experimental as EX
        from .activite import cycles

        reglage = database.kv_get(EX.CLE_REGLAGE) or {"actif": False}
        journal = list(database.kv_get(EX.CLE_JOURNAL, []) or [])
        cyc, _m = cycles(database, "simulation")
        r = EX.REGLES
        return {"actif": bool(reglage.get("actif")), "reglage": reglage,
                "regles": {"probabilite_min": r.proba_min, "budget_fraction": str(r.budget_fraction),
                           "positions_max": r.positions_max, "multiple_max_du_minimum": r.multiple_max,
                           "perte_max_fraction": str(r.perte_max_fraction)},
                "bilan": EX.bilan(journal, cyc),
                "strategies_patch27": _strategies_p27(cyc),
                "note": "Simulation seulement. Positions marquées « expérimental », soumises au Guardian comme tout achat. "
                        "Aucun résultat n'est extrapolé."}

    def _strategies_p27(cyc: list[dict[str, Any]]) -> dict[str, Any]:
        from ..portfolio import experimental as EXP
        from ..portfolio import strategies_experimentales as SE

        r = SE.REGLES
        return {"strategies": list(SE.PRIORITAIRES), "autorisation_active": (database.kv_get(EXP.CLE_REGLAGE) or {}).get("autorisation"),
                "regles": {"budget_fraction": r.budget_fraction, "positions_max": r.positions_max,
                           "risque_par_position": r.risque_position, "risque_position_correlee": r.risque_correle,
                           "perte_max_au_stop": r.risque_max, "ecart_max": r.ecart_max},
                "references_laboratoire_eur": SE.REFERENCES_LABO,
                "registre": SE.registre(list(database.kv_get(SE.CLE_JOURNAL, []) or []), cyc),
                "statut": "EXPÉRIMENTAL : déficitaire au laboratoire, aucune rentabilité démontrée"}

    @app.post("/api/control/experimental")
    def set_experimental(body: ExperimentalBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 25 : activation seulement si le laboratoire a VALIDÉ la règle expérimentale sur données inédites
        (`experimental_valide` dans la publication du laboratoire) — mesuré sur Bitvavo réel, la règle pré-enregistrée
        perd après frais : elle reste au laboratoire. L'arrêt est toujours possible."""
        if body.actif and not body.confirmation:
            raise HTTPException(422, "confirmation requise")
        if not body.actif:
            return command("set_experimental", {"actif": False}, request)
        if body.autorisation_proprietaire:
            # PATCH 27 : autorisation DISTINCTE du propriétaire, simulation seulement : stratégies expérimentales
            # (MS_moyen, MS_pre) déficitaires au laboratoire, budget 10 %, garde principale inchangée
            mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
            if mode != "simulation":
                raise HTTPException(409, "mode expérimental réservé à la simulation")
            return command("set_experimental", {"actif": True, "autorisation": "proprietaire"}, request)
        if not (labo() or {}).get("experimental_valide"):
            raise HTTPException(409, "mode expérimental non validé par le laboratoire sur données inédites")
        return command("set_experimental", {"actif": True, "autorisation": "laboratoire"}, request)

    @app.get("/api/exploration")
    def exploration(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 29 : état, règles, journal et bilan APRÈS FRAIS de l'exploration contrôlée (simulation seulement)."""
        from ..portfolio import experimental as EX
        from ..portfolio import exploration as XP
        from .activite import cycles

        reglage = database.kv_get(XP.CLE_REGLAGE) or {"actif": False}
        journal = list(database.kv_get(XP.CLE_JOURNAL, []) or [])
        cyc, _m = cycles(database, "simulation")
        return {"actif": bool(reglage.get("actif")), "reglage": reglage, "regles": XP.resume_regles(),
                "bilan": EX.bilan(journal, cyc),
                "note": "Simulation seulement. Positions de 5 à 10 € marquées « exploration », soumises au Guardian comme "
                        "tout achat. Le seuil statistique du moteur principal n'est pas modifié. Aucun résultat n'est "
                        "extrapolé."}

    @app.get("/api/journal_decisions")
    def journal_decisions(_: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 29 : journal d'apprentissage des décisions (relevés 1/5/15/30/60 min après frais). Observation seule."""
        from ..analyse import journal_decisions as JD

        return database.kv_get(JD.CLE) or {"version": JD.VERSION, "horizons_min": list(JD.HORIZONS_MIN), "en_cours": 0,
                                           "cumul": {}, "dernieres": [],
                                           "note": "Aucune décision journalisée pour l'instant."}

    @app.post("/api/control/exploration")
    def set_exploration(body: ExplorationBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """PATCH 29 : activation par le propriétaire, avec confirmation, en simulation seulement ; arrêt toujours libre."""
        if not body.actif:
            return command("set_exploration", {"actif": False}, request)
        if not body.confirmation:
            raise HTTPException(422, "confirmation requise")
        mode = (database.kv_get("engine_heartbeat") or {}).get("mode", "simulation")
        if mode != "simulation":
            raise HTTPException(409, "exploration réservée à la simulation")
        return command("set_exploration", {"actif": True}, request)

    @app.post("/api/control/filtres")
    def set_filtres(body: FiltresBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        """Un filtre n'est activable que s'il est VALIDÉ par le laboratoire sur données inédites (le retirer est
        toujours possible). Simulation seulement ; un filtre ne peut que refuser des entrées."""
        actifs = set(database.kv_get("filtres_actifs_simulation", []) or [])
        lab = labo() or {}
        valides = {v["filtre"] for v in lab.get("verdicts_filtres", []) if isinstance(v, dict) and v.get("valide")}
        nouveaux = [f for f in body.filtres if f not in actifs]
        refuses = [f for f in nouveaux if f not in valides]
        if refuses:
            raise HTTPException(409, f"filtre non validé par le laboratoire : {', '.join(refuses)[:120]}")
        return command("set_filters", {"filtres": sorted(set(body.filtres))}, request)

    @app.post("/api/control/ack_flow")
    def ack_flow(body: AckFlowBody, request: Request, _: Any = Depends(require_session)) -> dict[str, Any]:
        return command("ack_flow", body.model_dump(), request)

    @app.exception_handler(sqlite3.OperationalError)
    async def _base_occupee(_: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        """PATCH 17 (P0) : lecture interrompue (trop longue) ou base momentanément occupée -> 503 EXPLICITE, que
        l'application affiche et réessaie ; jamais une attente sans fin."""
        log.warning("lecture de l'affichage impossible", extra={"data": {"err": str(exc)[:80]}})
        return JSONResponse({"error": "données momentanément indisponibles (serveur occupé) : nouvel essai automatique"},
                            status_code=503, headers={"Retry-After": "2", "Cache-Control": "no-store"})

    @app.exception_handler(HTTPException)
    async def http_exc(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        """PATCH 14.2 : champ invalide nommé en clair (jamais sa valeur : elle peut être un secret)."""
        champs = sorted({".".join(str(x) for x in e.get("loc", ())[1:]) or "requête" for e in exc.errors()})
        return JSONResponse({"error": f"donnée invalide ou manquante : {', '.join(champs)[:200]}"}, status_code=422)

    # ---------------------------------------------------------------- PWA
    if FRONTEND.exists():
        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(FRONTEND / "index.html")

        app.mount("/", StaticFiles(directory=FRONTEND), name="static")
    return app


def _prix_courants(database: Any) -> dict[str, tuple[Decimal, int]]:
    """PATCH 11 — derniers cours publiés par le moteur : scanner (tous marchés), puis cours en direct des positions."""
    out: dict[str, tuple[Decimal, int]] = {}
    sc = database.kv_get("scanner") or {}
    for r in sc.get("rows") or []:
        if isinstance(r, dict) and r.get("price"):
            out[str(r["market"])] = (D(str(r["price"])), int(sc.get("ts") or 0))
    for mk, v in (database.kv_get("prix_direct", {}) or {}).items():
        if isinstance(v, dict) and v.get("prix"):
            out[mk] = (D(str(v["prix"])), int(v.get("ms") or 0))
    return out


def _pnl_split(database: Any, mode: str, initial: Decimal, snap: dict[str, Any] | None,
               pnl_total: Decimal | None = None, prix: dict[str, tuple[Decimal, int]] | None = None,
               net: Decimal = D(0)) -> dict[str, Any]:
    """Bénéfices/pertes RÉALISÉS (ventes faites, frais déduits) et LATENTS (positions encore ouvertes), recalculés
    depuis le journal des exécutions de la copie d'affichage, par la même comptabilité que le moteur (coût moyen, frais
    inclus). Jamais d'estimation : non calculable => None + raison.

    PATCH 11 — SYNCHRONISATION : si une exécution ou un apport est PLUS RÉCENT que la dernière valorisation du moteur
    (un relevé par minute), cette valorisation est périmée (elle peut encore contenir une position vendue). Le capital,
    le latent et le total sont alors RECALCULÉS depuis le journal (trésorerie, quantités, coûts, frais) et les derniers
    cours publiés ; si un cours manque, ils ne sont PAS affichés comme actuels (valorisation_perimee)."""
    from ..accounting.ledger import ExternalFlow, Fill, Ledger

    out: dict[str, Any] = {"pnl_realise_eur": None, "pnl_latent_eur": None, "positions_detail": {},
                           "pnl_ecart_eur": None, "pnl_ecart_raison": None,
                           "valorisation_ts": paris_str(int(snap["ts"])) if snap else None,
                           "positions_eur": snap["positions_eur"] if snap else None,
                           "cash_eur": snap["cash_eur"] if snap else None, "pnl_note": ""}
    last_ev = 0
    try:
        led = Ledger(initial)
        events: list[tuple[int, int, Any]] = []
        for f in database.q("SELECT * FROM fills WHERE mode=?", (mode,)):
            events.append((int(f["ts"]), 1, Fill(f["ts"], f["market"], f["side"], D(f["amount"]), D(f["price"]), D(f["fee"]),
                                                 f["fee_currency"], D(f["fee_eur"]) if f["fee_eur"] else None, f["id"])))
        for fl in database.q("SELECT * FROM external_flows WHERE mode=? AND identified=1", (mode,)):
            events.append((int(fl["ts"]), 0, ExternalFlow(fl["ts"], fl["kind"], fl["symbol"], D(fl["amount"]),
                                                          D(fl["value_eur"]))))
        for ts, kind, ev in sorted(events, key=lambda e: (e[0], e[1])):
            led.apply_fill(ev) if kind == 1 else led.apply_flow(ev)
            last_ev = max(last_ev, ts)
    except (ValueError, ArithmeticError, KeyError, TypeError) as e:
        out["pnl_note"] = f"répartition réalisé/latent non calculable : {str(e)[:160]}"
        return out
    held = {s: p for s, p in led.s.positions.items() if p.qty > 0}
    out["pnl_realise_eur"] = str(led.s.realized_eur.quantize(D("0.01")))
    out["positions_detail"] = {f"{s}-EUR": {"quantite": str(p.qty), "cout_eur": str(p.cost_eur.quantize(D("0.01"))),
                                            "cout_moyen_eur": str(p.avg_cost)} for s, p in held.items()}
    cost = sum((p.cost_eur for p in held.values()), D(0))
    perimee = snap is None or last_ev > int(snap["ts"])
    if perimee and (held or snap is not None or last_ev):
        px = prix or {}
        manque = [f"{s}-EUR" for s in held if f"{s}-EUR" not in px]
        if manque:
            out.update({"pnl_latent_eur": None, "valorisation_perimee": True,
                        "pnl_note": "valorisation en cours de mise à jour : exécution plus récente que la dernière "
                                    f"valorisation du moteur, cours indisponible pour {', '.join(manque)}"})
            return out
        pos_val = sum((p.qty * px[f"{s}-EUR"][0] for s, p in held.items()), D(0))
        cash = led.s.cash.get("EUR", D(0))
        ts = max([px[f"{s}-EUR"][1] for s in held] + [last_ev])
        out["valorisation_recalculee"] = {"equity_eur": str((cash + pos_val).quantize(D("0.01"))),
                                          "positions_eur": str(pos_val.quantize(D("0.01"))),
                                          "cash_eur": str(cash.quantize(D("0.01"))), "ts": ts}
        out.update({"positions_eur": out["valorisation_recalculee"]["positions_eur"],
                    "cash_eur": out["valorisation_recalculee"]["cash_eur"], "valorisation_ts": paris_str(ts),
                    "pnl_latent_eur": str((pos_val - cost).quantize(D("0.01"))),
                    "pnl_note": "valorisation recalculée depuis le journal des exécutions (trésorerie, quantités, frais) et "
                                "les derniers cours, la valorisation du moteur étant antérieure à la dernière exécution"})
        return out
    if snap is not None:
        latent = D(snap["positions_eur"]) - cost
        out["pnl_latent_eur"] = str(latent.quantize(D("0.01")))
        out["pnl_note"] = ("total = réalisé + latent (frais déjà déduits de chacun) ; latent : valeur des positions à la "
                           "dernière valorisation du moteur, moins leur coût d'achat (frais inclus)")
        # CONTRÔLE DE COHÉRENCE : le total vient de la valorisation (équité − capital initial − apports), les composantes
        # du journal des exécutions. Un écart n'est jamais masqué : il est publié avec sa cause probable.
        if pnl_total is not None:
            gap = pnl_total - (led.s.realized_eur + latent)
            if abs(gap) >= D("0.01"):
                unident = database.one("SELECT COUNT(*) n FROM external_flows WHERE mode=? AND identified=0", (mode,))
                out["pnl_ecart_eur"] = str(gap.quantize(D("0.01")))
                out["pnl_ecart_raison"] = (
                    "mouvement d'argent non identifié (à rapprocher)" if unident and unident["n"] else
                    "valorisation du moteur et journal des exécutions divergent (frais non convertis, poussière, "
                    "flux) : vérifier l'export CSV")
    elif held:
        out["pnl_note"] = "latent non calculable : aucune valorisation publiée par le moteur"
    return out


def _state_value(raw: Any) -> str:
    if isinstance(raw, dict) and "v" in raw:
        return str(raw["v"])
    return "SIMULATION" if raw is None else "INCIDENT"


def _ct_eq(a: str, b: str) -> bool:
    import hmac

    return bool(a) and hmac.compare_digest(a, b)


def _meminfo() -> dict[str, float] | None:
    try:
        d = {}
        for line in Path("/proc/meminfo").read_text().splitlines()[:3]:
            k, v = line.split(":")
            d[k] = round(int(v.split()[0]) / 1e6, 2)
        return d
    except OSError:
        return None


def _months_since(ts_ms: int) -> float:
    return max(0.0, (time.time() * 1000 - ts_ms) / (30.44 * 86_400_000))


def _natures(database: Any) -> dict[str, str]:
    """PATCH 11 — nature de chaque exécution, d'après la quantité détenue AVANT et APRÈS (journal complet) :
    ouverture, renfort, vente partielle ou vente complète (clôture de la position)."""
    out: dict[str, str] = {}
    qte: dict[tuple[str, str], Decimal] = {}
    for f in database.q("SELECT id, mode, market, side, amount FROM fills ORDER BY ts, rowid"):
        k = (f["mode"], f["market"])
        avant = qte.get(k, D(0))
        apres = avant + D(f["amount"]) if f["side"] == "buy" else avant - D(f["amount"])
        qte[k] = apres
        if f["side"] == "buy":
            out[f["id"]] = "ouverture" if avant <= D("1e-12") else "renfort"
        else:
            out[f["id"]] = "vente_complete" if apres <= D("1e-12") else "vente_partielle"
    return out


def _bilan(database: Any, jour: str) -> dict[str, Any]:
    if not re.fullmatch(r"20\d\d-\d\d-\d\d", jour):
        raise HTTPException(400, "date invalide (AAAA-MM-JJ)")
    r = database.one("SELECT contenu FROM bilans_quotidiens WHERE jour=? AND mode='simulation'", (jour,))
    if r is not None:
        return dict(json.loads(r["contenu"]))
    prov = database.kv_get("bilan_quotidien_provisoire_simulation")
    if prov and prov.get("jour") == jour:
        return dict(prov)
    raise HTTPException(404, "aucun bilan enregistré pour cette journée (aucun bilan n'est reconstitué après coup)")


def _resume_bilan_api(b: dict[str, Any]) -> dict[str, Any]:
    f, a = b.get("finances") or {}, b.get("activite") or {}
    return {"jour": b.get("jour"), "statut": b.get("statut"), "genere_ms": b.get("genere_ms"),
            "performance_eur": f.get("performance_eur"), "performance_pct": f.get("performance_pct"),
            "capital_fin_eur": f.get("capital_fin_eur"), "achats": a.get("achats"), "ventes": a.get("ventes"),
            "operations": len(b.get("operations") or [])}


def _securisation_position(database: Any, mode: str, market: str, ouverture: dict[str, Any] | None) -> dict[str, Any]:
    """PATCH 30 — champs de la fiche : sécurisation des gains (enregistrée par le moteur) et objectif statistique
    ramené au PRIX MOYEN D'ACHAT RÉEL (avant : ramené à la dernière clôture connue au moment de la décision, qui pouvait
    être bien sous le prix d'exécution après une hausse rapide : objectif affiché SOUS le prix d'entrée)."""
    from ..execution import securisation as SG
    md = (database.kv_get(f"position_meta_{mode}", {}) or {}).get(market) or {}
    frais = float(_frais_simulation() or 0.0025)
    r = SG.Regles(frais=frais)
    cout = float(md.get("cout_unitaire") or 0) or None
    prot = (database.kv_get(f"protections_{mode}", {}) or {}).get(market) or {}
    direct = (database.kv_get("prix_direct", {}) or {}).get(market) or {}
    prix = None
    for k in ("bid", "prix", "dernier"):
        try:
            v = direct.get(k) if isinstance(direct, dict) else None
            prix = float(v) if v else prix
        except (TypeError, ValueError):
            pass
        if prix:
            break
    actif = float(prot["declencheur"]) if prot.get("protege") and prot.get("declencheur") else None
    out = SG.resume(md.get("securisation"), prix, cout, r, stop_actif=actif) if cout else \
        {"disponible": False, "note": "coût moyen pas encore enregistré par le moteur (premier cycle après la mise à jour)"}
    out["reglage"] = os.environ.get("NELYQOR_SECURISATION_GAINS", "simulation")
    out["stop_initial"] = md.get("stop_initial") or md.get("stop")
    out["stop_securise"] = md.get("stop_securise")
    obj = (((ouverture or {}).get("details") or {}).get("objectifs") or {})
    q = obj.get("favorable")
    if cout and isinstance(q, (int, float)):
        out["objectif_initial"] = {"net": q, "prix": cout * (1 + q) / (1 - frais),
                                   "positif": q > 0,
                                   "note": ("75e centile des cycles passés, NET de frais, appliqué au prix moyen d'achat "
                                            "réel ; pas un ordre" if q > 0 else
                                            "les cycles passés de cette stratégie ne donnaient pas de gain net au 75e "
                                            "centile : aucun objectif positif (achat d'exploration ou expérimental)")}
    return out


def _frais_simulation() -> str:
    """Taux de frais « taker » de la simulation (config/strategies.json) : estimations de la fiche, frais inclus."""
    try:
        cfg = json.loads((Path(__file__).resolve().parents[2] / "config" / "strategies.json").read_text())
        return str(cfg["simulation"]["fee_taker"])
    except Exception:  # noqa: BLE001
        return "0.0025"


def _cloturees(database: Any, mode: str, market: str | None = None) -> list[dict[str, Any]]:
    """Positions CLÔTURÉES reconstituées depuis le journal des exécutions (aucune estimation) : de la première
    exécution d'achat jusqu'à la vente qui ramène la quantité à zéro. Frais inclus."""
    out: list[dict[str, Any]] = []
    cur: dict[str, dict[str, Any]] = {}
    q = ("SELECT ts, market, side, amount, price, fee_eur FROM fills WHERE mode=? AND (? IS NULL OR market=?) "
         "ORDER BY ts")
    for f in database.q(q, (mode, market, market)):
        mk, a, px, fee = f["market"], D(f["amount"]), D(f["price"]), D(f["fee_eur"] or "0")
        t = cur.setdefault(mk, {"marche": mk, "ouverture_ms": int(f["ts"]), "qte": D(0), "achats_eur": D(0),
                                "ventes_eur": D(0), "frais_eur": D(0), "n": 0})
        t["n"] += 1
        t["frais_eur"] += fee
        if f["side"] == "buy":
            t["qte"] += a
            t["achats_eur"] += a * px
        else:
            t["qte"] -= a
            t["ventes_eur"] += a * px
            if t["qte"] <= D("1e-12"):
                res = t["ventes_eur"] - t["achats_eur"] - t["frais_eur"]
                out.append({"marche": mk, "ouverture_ms": t["ouverture_ms"], "cloture_ms": int(f["ts"]),
                            "achats_eur": str(t["achats_eur"].quantize(D("0.01"))),
                            "ventes_eur": str(t["ventes_eur"].quantize(D("0.01"))),
                            "frais_eur": str(t["frais_eur"].quantize(D("0.0001"))),
                            "resultat_eur": str(res.quantize(D("0.01"))),
                            "rendement": str((res / t["achats_eur"]).quantize(D("0.0001"))) if t["achats_eur"] else None,
                            "executions": t["n"]})
                cur.pop(mk)
    return out


def lire_etat_maj(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > 512 * 1024:
            raise ValueError("état trop volumineux")
        d = json.loads(path.read_text())
        if not isinstance(d, dict):
            raise ValueError("format inattendu")
        return {**d, "service_installe": True}
    except FileNotFoundError:
        return {"service_installe": False, "note": "service de mise à jour non installé sur le serveur "
                "(docs/MISE_A_JOUR_IPHONE.md, installation initiale)"}
    except Exception as e:  # noqa: BLE001
        return {"service_installe": True, "erreur": f"état illisible ({type(e).__name__})"}


DEFINITIONS_FINANCIERES = {
    "capital_engage": "capital initial du départ + apports fictifs − retraits",
    "capital_actuel": "valorisation courante : euros disponibles + positions aux derniers cours (même valeur partout)",
    "resultat": "capital actuel − capital engagé (les apports ne sont jamais comptés comme un gain)",
    "rendement_simple": "résultat ÷ capital engagé",
    "rendement_pondere": ("rendement pondéré dans le temps depuis le départ : neutralise la date et le montant des "
                          "apports ; il peut différer du rendement simple quand du capital a été ajouté en cours de route"),
}


def _instantanes_twr(database: Any, mode: str, flows: list[Any]) -> list[dict[str, Any]]:
    """PATCH 23 — instantanés pour le rendement pondéré sur TOUT l'historique, à coût borné : le dernier de chaque heure,
    le tout premier, et ceux qui encadrent chaque apport ou retrait (la sous-période se termine juste avant le flux)."""
    h = 3_600_000
    rows = {int(r["ts"]): dict(r) for r in database.q(
        "SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts IN (SELECT MAX(ts) FROM equity_snapshots "
        "WHERE mode=? GROUP BY ts / ?)", (mode, mode, h))}
    extra = [database.one("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? ORDER BY ts LIMIT 1", (mode,))]
    for f in flows:
        t = int(f["ts"])
        extra.append(database.one("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts<? ORDER BY ts DESC "
                                  "LIMIT 1", (mode, t)))
        extra.append(database.one("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts>=? ORDER BY ts "
                                  "LIMIT 1", (mode, t)))
    for r in extra:
        if r is not None:
            rows[int(r["ts"])] = dict(r)
    return [rows[t] for t in sorted(rows)]


def _twr_series(snaps: list[dict[str, Any]], flows: list[Any]) -> list[tuple[int, Decimal, Decimal]]:
    """Construit (ts, valeur_avant_flux, flux) : une sous-période se termine à chaque flux externe."""
    out: list[tuple[int, Decimal, Decimal]] = []
    fl = [(int(f["ts"]), D(f["value_eur"]) * (1 if f["kind"] == "deposit" else -1)) for f in flows]
    fi = 0
    for i, sn in enumerate(snaps):
        ts, v = int(sn["ts"]), D(sn["equity_eur"])
        f = D(0)
        while fi < len(fl) and fl[fi][0] <= ts:
            f += fl[fi][1]
            fi += 1
        if i == 0 or f != 0 or i == len(snaps) - 1:
            # la valeur du snapshot inclut déjà le flux : valeur avant flux = v - f
            out.append((ts, v - f, f))
    return out


app = create_app() if os.environ.get("NELYQOR_ROLE") == "api" else None


_IMPACTS = {"haussier", "baissier", "neutre", "indetermine"}
_IMPACTS_ANCIENS = {"negatif": "baissier", "positif": "haussier"}  # flux produit par une version précédente
_STATUTS_TRAD = {"original_fr", "traduit", "cache", "indisponible", "rejetee", "langue_non_prise_en_charge", "vide",
                 "en_attente"}
_IMPORTANCES = {"elevee", "moyenne", "faible"}


def read_lab(path: Path) -> dict[str, Any] | None:
    """Rapport du laboratoire continu (service `laboratoire`, volume en LECTURE SEULE). Contenu revalidé : dictionnaire
    JSON de taille bornée, sinon ignoré."""
    try:
        if not path.is_file() or path.stat().st_size > 5_000_000:
            return None
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    if not isinstance(d.get("verdicts_filtres", []), list):
        d["verdicts_filtres"] = []
    return d


def read_news(path: Path) -> dict[str, Any]:
    vide = {"disponible": False, "actualites": [], "regles": {}, "traduction": {"disponible": False, "moteur": None},
            "note": "Aucune actualité collectée pour l'instant (service « news » arrêté ou en démarrage)."}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return vide
    if not isinstance(raw, dict) or not isinstance(raw.get("actualites"), list):
        return vide

    def txt(v: Any, n: int) -> str:
        return v[:n] if isinstance(v, str) else ""

    def lst(v: Any, n: int, m: int) -> list[str]:
        return [x[:m] for x in v if isinstance(x, str)][:n] if isinstance(v, list) else []

    def ms(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None

    out = []
    for c in raw["actualites"][:150]:
        if not isinstance(c, dict) or not txt(c.get("titre"), 300):
            continue
        url = txt(c.get("url"), 2048)
        imp0 = txt(c.get("impact"), 20)
        imp = _IMPACTS_ANCIENS.get(imp0, imp0)
        tr: dict[str, Any] = c["traduction"] if isinstance(c.get("traduction"), dict) else {}
        fia: dict[str, Any] = c["fiabilite"] if isinstance(c.get("fiabilite"), dict) else {}
        out.append({
            "id": txt(c.get("id"), 64), "titre": txt(c.get("titre"), 300),
            "url": url if url.startswith("https://") else None, "source": txt(c.get("source"), 120),
            "editeurs": lst(c.get("editeurs"), 6, 120),
            "date_ms": c["date_ms"] if isinstance(c.get("date_ms"), int) else None,
            "date_type": txt(c.get("date_type"), 60), "cryptos": lst(c.get("cryptos"), 12, 16),
            "themes": lst(c.get("themes"), 8, 40), "extrait": txt(c.get("extrait"), 600),
            "impact": imp if imp in _IMPACTS else "indetermine",
            "importance": c.get("importance") if c.get("importance") in _IMPORTANCES else "faible",
            "analyse": lst(c.get("analyse"), 8, 200),
            # français (mise à jour « Actualités en français ») : champs facultatifs, revalidés
            "langue": txt(c.get("langue"), 12), "titre_fr": txt(c.get("titre_fr"), 400) or None,
            "extrait_fr": txt(c.get("extrait_fr"), 800) or None, "resume_fr": lst(c.get("resume_fr"), 4, 320) or None,
            "impact_explication": txt(c.get("impact_explication"), 300),
            "traduction": {"statut": tr.get("statut") if tr.get("statut") in _STATUTS_TRAD else "indisponible",
                           "moteur": txt(tr.get("moteur"), 80) or None, "raison": txt(tr.get("raison"), 120) or None},
            "fiabilite": {"officiel": bool(fia.get("officiel")),
                          "editeurs_independants": fia["editeurs_independants"]
                          if isinstance(fia.get("editeurs_independants"), int) else len(lst(c.get("editeurs"), 6, 120)),
                          "libelle": txt(fia.get("libelle"), 160)},
            "pertinence": txt(c.get("pertinence"), 20),
            "date_publication_ms": ms(c.get("date_publication_ms")), "date_recuperation_ms": ms(c.get("date_recuperation_ms")),
        })
    regles: dict[str, Any] = raw["regles"] if isinstance(raw.get("regles"), dict) else {}
    filt: dict[str, Any] = raw["filtrage"] if isinstance(raw.get("filtrage"), dict) else {}
    trad: dict[str, Any] = raw["traduction"] if isinstance(raw.get("traduction"), dict) else {}
    return {"disponible": True, "genere_ms": raw.get("genere_ms") if isinstance(raw.get("genere_ms"), int) else None,
            "actualites": out, "regles": {k: txt(v, 600) for k, v in regles.items() if isinstance(k, str)},
            "filtrage": {k: v for k, v in filt.items() if isinstance(k, str) and isinstance(v, int)},
            "traduction": {"disponible": bool(trad.get("disponible")), "moteur": txt(trad.get("moteur"), 80) or None},
            "note": "Actualités publiques collectées automatiquement ; aucune n'influence les décisions de trading."}


def _depart_public(database: Any) -> dict[str, Any] | None:
    """PATCH 22 : date, capital et version du moteur du nouveau départ de la simulation (sans chemin d'archive)."""
    d = depart_enregistre(database)
    if not d:
        return None
    return {k: d.get(k) for k in ("id", "date_utc", "ts_ms", "capital_eur", "version_moteur")}
