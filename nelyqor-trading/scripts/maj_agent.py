#!/usr/bin/env python3
"""PATCH 8 — agent de mise à jour de l'HÔTE, déclenché depuis l'iPhone (service systemd, hors conteneurs).

Chaîne : iPhone (mot de passe + code à 6 chiffres + signature du propriétaire) -> API (ré-authentification, relais
seulement : aucun accès à Docker ni au système) -> moteur (vérifie la signature, garde UNE demande dans sa base) -> CET
agent, qui relit la demande, puis :
 1. revérifie lui-même la signature HMAC du propriétaire (clé secrets/owner_command_key), sa fraîcheur (5 min) et
    l'absence de rejeu ;
 2. vérifie que la version demandée est EXACTEMENT un commit de origin/main (récupéré de GitHub en HTTPS) et que les
    tests GitHub Actions de CE commit sont réussis (nelyqor-trading obligatoire ; recette Docker et incidents réussies
    si elles ont été lancées) — ou, pour un commit de documentation seule, ceux de son dernier ancêtre testé ;
 3. lance scripts/mise_a_jour.sh --appliquer <commit> (réutilisé tel quel : sauvegarde vérifiée, image précédente
    conservée, construction séparée, redémarrage, contrôle de santé, RETOUR AUTOMATIQUE en cas d'échec, refus d'une
    version qui changerait la valeur par défaut du drapeau du réel) ;
 4. publie la progression et l'historique dans <NELYQOR_MAJ_DIR>/etat.json (monté en LECTURE SEULE dans l'API) et
    notifie le propriétaire du résultat.
Aucune commande arbitraire : la seule donnée reprise de la demande est un identifiant de commit de 40 hexadécimaux,
passé en argument (jamais à un shell). Un verrou empêche deux installations simultanées.

Usage (root, depuis le dépôt) : python3 scripts/maj_agent.py [cycle|verifier]
"""
# ruff: noqa: S603, S607, S310 — commandes FIXES en liste (jamais de shell) ; seul un commit de 40 hexadécimaux vérifié
# est repris de la demande ; URL GitHub fixe (HTTPS en production)
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("NELYQOR_UPDATE_DIR") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.core.command_sig import verify  # noqa: E402 — bibliothèque standard seulement
from backend.core.passkey import verifier_assertion  # noqa: E402 — bibliothèque standard (cryptography si présente)

DIR = Path(os.environ.get("NELYQOR_MAJ_DIR", "/var/lib/nelyqor/maj"))
STATE = Path(os.environ.get("NELYQOR_UPDATE_STATE", "/var/lib/nelyqor"))
BRANCH = os.environ.get("NELYQOR_UPDATE_BRANCH", "main")
GITHUB_API = os.environ.get("NELYQOR_MAJ_GITHUB_API", "https://api.github.com")
DEPOT = os.environ.get("NELYQOR_MAJ_DEPOT", "nelyqor-spec/nelyqor")
REQUIS = ("nelyqor-trading",)  # tests complets : obligatoires pour toute version
# recette Docker / incidents : lancées seulement si le code exécuté change ; si présentes, elles doivent avoir réussi
SI_PRESENTS = ("nelyqor-deploy-check", "nelyqor-incident-check")
KEY_FILE = Path(os.environ.get("NELYQOR_MAJ_KEY_FILE", str(ROOT / "secrets" / "owner_command_key")))
VERIF_EVERY_S = int(os.environ.get("NELYQOR_MAJ_VERIF_S", "1800"))
SHA = re.compile(r"[0-9a-f]{40}")
LIRE_DEMANDE = ["docker", "compose", "exec", "-T", "engine", "python", "-c",
                "import sqlite3; r = sqlite3.connect('file:/engine/engine.db?mode=ro', uri=True).execute("
                "\"select v from kv where k='maj_demande'\").fetchone(); print(r[0] if r else '')"]
LIRE_PASSKEYS = ["docker", "compose", "exec", "-T", "engine", "python", "-c",
                 "import sqlite3; r = sqlite3.connect('file:/engine/engine.db?mode=ro', uri=True).execute("
                 "\"select v from kv where k='passkeys'\").fetchone(); print(r[0] if r else '[]')"]
ETAPES = (("1/4", "Sauvegarde vérifiée des données"), ("2/4", "Conservation de la version en service"),
          ("3/4", "Construction puis redémarrage des services"), ("4/4", "Vérification du fonctionnement"),
          ("retour automatique", "Échec : restauration automatique de la version précédente"))


def git(*a: str) -> str:
    return subprocess.run(["git", *a], cwd=ROOT, check=True, capture_output=True, text=True, timeout=120).stdout.strip()


def cmd(var: str, defaut: str) -> list[str]:
    return shlex.split(os.environ.get(var, defaut))


def lire_etat() -> dict[str, Any]:
    try:
        return json.loads((DIR / "etat.json").read_text())
    except Exception:  # noqa: BLE001
        return {}


def ecrire_etat(**maj: Any) -> dict[str, Any]:
    e = {**lire_etat(), **maj, "maj_ms": int(time.time() * 1000)}
    e["historique"] = historique()
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = DIR / "etat.json.tmp"
    tmp.write_text(json.dumps(e, ensure_ascii=False, indent=1))
    tmp.chmod(0o644)
    os.replace(tmp, DIR / "etat.json")
    return e


def historique() -> list[dict[str, str]]:
    try:
        lignes = (STATE / "versions.log").read_text().splitlines()[-20:]
    except FileNotFoundError:
        return []
    out = []
    for ln in reversed(lignes):
        c = ln.split("\t")
        if len(c) >= 4:
            out.append({"date": c[0], "de": c[1], "vers": c[2], "statut": c[3]})
    return out


def info(sha: str) -> dict[str, str]:
    d, s = git("log", "-1", "--format=%cI%x09%s", sha).split("\t", 1)
    return {"commit": sha, "court": sha[:12], "date": d, "sujet": s}


def runs_github(sha: str) -> dict[str, str]:
    """Conclusion du DERNIER passage de chaque workflow pour ce commit exact (API publique de GitHub, sans jeton)."""
    req = urllib.request.Request(f"{GITHUB_API}/repos/{DEPOT}/actions/runs?head_sha={sha}&per_page=50",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "nelyqor-maj"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 — URL fixe (HTTPS en production)
        runs = json.load(r).get("workflow_runs", [])
    out: dict[str, str] = {}
    for run in sorted(runs, key=lambda x: str(x.get("created_at", ""))):
        out[str(run.get("name"))] = str(run.get("conclusion") or run.get("status"))
    return out


def approbation(sha: str) -> tuple[bool, str]:
    """(approuvée, explication) : tests réussis pour CE commit, ou commit de documentation seule après un commit testé."""
    try:
        runs = runs_github(sha)
    except Exception as e:  # noqa: BLE001
        return False, f"résultats des tests GitHub injoignables ({type(e).__name__}) : installation refusée"
    etat = {w: runs.get(w) for w in REQUIS + SI_PRESENTS if w in REQUIS or w in runs}
    if all(v == "success" for v in etat.values()):
        return True, "tests réussis sur GitHub pour cette version exacte (" + ", ".join(etat) + ")"
    if any(v not in (None, "success") for v in etat.values()):
        return False, "tests GitHub non réussis ou en cours : " + ", ".join(f"{k} = {v or 'absent'}" for k, v in etat.items())
    for anc in git("rev-list", "--first-parent", "--max-count=30", f"{sha}~1").split():
        fichiers = git("diff", "--name-only", anc, sha).split()
        if not all(f.endswith(".md") or "/docs/" in f or f.startswith("docs/") for f in fichiers):
            break
        try:
            r = runs_github(anc)
        except Exception:  # noqa: BLE001
            break
        if all(r.get(w) == "success" for w in REQUIS) and all(r.get(w) in (None, "success") for w in SI_PRESENTS):
            return True, f"documentation seule depuis {anc[:12]}, dont les tests GitHub sont réussis"
    return False, "aucun résultat de tests GitHub pour cette version : installation refusée"


def verifier() -> dict[str, Any]:
    """Versions installée et disponible (dernier commit de origin/main) ; rien n'est modifié."""
    git("fetch", "-q", "origin", BRANCH)
    tip, cur = git("rev-parse", "FETCH_HEAD"), git("rev-parse", "HEAD")
    modifs = [ln.split(" ", 1) for ln in git("log", "--format=%h %s", "--no-merges", f"{cur}..{tip}").splitlines()[:40]]
    ok, why = approbation(tip) if tip != cur else (True, "déjà installée")
    prec = precedente(cur)
    return ecrire_etat(installee=info(cur), disponible={**info(tip), "approuvee": ok, "approbation": why,
                       "modifications": [{"commit": c, "sujet": s} for c, s in modifs], "a_jour": tip == cur},
                       precedente=info(prec) if prec else None, verifie_ms=int(time.time() * 1000))


def precedente(cur: str) -> str | None:
    """PATCH 14 — version d'où vient la DERNIÈRE mise à jour réussie arrivée sur la version en service (journal des
    versions) : c'est la cible du retour arrière proposé sur l'iPhone. None si aucune."""
    for h in historique():
        if h["statut"] == "ok" and cur.startswith(h["vers"]):
            try:
                return git("rev-parse", f"{h['de']}^{{commit}}")
            except subprocess.CalledProcessError:
                return None
    return None


def lire_demande() -> dict[str, Any] | None:
    lire = shlex.split(os.environ["NELYQOR_MAJ_LIRE_DEMANDE"]) if os.environ.get("NELYQOR_MAJ_LIRE_DEMANDE") else LIRE_DEMANDE
    r = subprocess.run(lire, cwd=ROOT, capture_output=True, text=True, timeout=60)
    txt = r.stdout.strip()
    if r.returncode != 0 or not txt:
        return None
    d = json.loads(txt)
    return d if isinstance(d, dict) else None


def domaine() -> tuple[str, str]:
    """(RP ID, origine) : configuration de l'HÔTE (.env du dépôt), jamais une valeur venant de l'API ou du moteur."""
    dom = os.environ.get("NELYQOR_DOMAIN", "")
    if not dom:
        try:
            for ln in (ROOT / ".env").read_text().splitlines():
                if ln.strip().startswith("NELYQOR_DOMAIN="):
                    dom = ln.split("=", 1)[1].strip().strip("'\"")
        except OSError:
            pass
    dom = dom.lower()
    return dom, os.environ.get("NELYQOR_PASSKEY_ORIGIN") or (f"https://{dom}" if dom else "")


def _json_fichier(nom: str, defaut: Any) -> Any:
    try:
        return json.loads((DIR / nom).read_text())
    except Exception:  # noqa: BLE001
        return defaut


def registre_cles() -> list[dict[str, Any]]:
    """Clés d'accès du moteur (lecture seule), CONTRE-VÉRIFIÉES ici : seules comptent celles dont l'inscription est
    signée par la phrase du propriétaire (vérifiée avec la clé de l'hôte). Les révocations vues sont mémorisées
    localement (jamais oubliées, même si la base du moteur était altérée) ; compteurs tenus par l'agent lui-même."""
    lire = shlex.split(os.environ["NELYQOR_MAJ_LIRE_PASSKEYS"]) if os.environ.get("NELYQOR_MAJ_LIRE_PASSKEYS") else LIRE_PASSKEYS
    r = subprocess.run(lire, cwd=ROOT, capture_output=True, text=True, timeout=60)
    reg = json.loads(r.stdout.strip() or "[]") if r.returncode == 0 else []
    reg = [e for e in reg if isinstance(e, dict)] if isinstance(reg, list) else []
    revoquees = set(_json_fichier("passkeys_revoquees.json", []))
    nouv = revoquees | {str(e.get("id")) for e in reg if e.get("revoquee_ms")}
    if nouv != revoquees:
        (DIR / "passkeys_revoquees.json").write_text(json.dumps(sorted(nouv)))
    tout = int(_json_fichier("passkeys_tout_revoque_ms", 0) or 0)   # scripts/passkeys_admin.py revoquer-hote tout
    nouv |= {str(e.get("id")) for e in reg if tout and int(e.get("cree_ms") or 0) <= tout}
    compteurs = _json_fichier("passkeys_compteurs.json", {})
    return [{**e, "sign_count": int(compteurs.get(str(e.get("id")), 0)),
             "revoquee_ms": e.get("revoquee_ms") or (1 if str(e.get("id")) in nouv else None)} for e in reg]


def verifier_preuve(d: dict[str, Any], key: bytes | None, deja: list[str], commit: str) -> tuple[str | None, str | None]:
    """(raison du refus ou None, action) — signature HMAC (phrase) OU autorisation Face ID, revérifiée ICI."""
    did = str(d.get("id") or "")
    if isinstance(d.get("passkey"), dict):
        pk = d["passkey"]
        a = pk.get("autorisation") if isinstance(pk.get("autorisation"), dict) else {}
        rp, origine = domaine()
        why, e, compteur = verifier_assertion(registre_cles(), a, pk.get("assertion"), cle_hmac=key, rp_id=rp,
                                              origine=origine, now_ms=int(time.time() * 1000), nonces_utilises=set(deja),
                                              actions={"installer", "revenir"})
        if why is None and (a.get("commit") != commit or a.get("nonce") != did):
            why = "l'autorisation Face ID ne correspond pas à la version demandée"
        if why is None and e is not None and compteur:
            c = _json_fichier("passkeys_compteurs.json", {})
            c[str(e.get("id"))] = compteur
            (DIR / "passkeys_compteurs.json").write_text(json.dumps(c))
        return (f"autorisation Face ID refusée : {why}" if why else None), str(a.get("action") or "")
    sig = d.get("signature") if isinstance(d.get("signature"), dict) else {}
    why = verify(key, "update_request", sig, int(time.time() * 1000), set(deja))
    if why is None and (sig.get("sig_fields") or {}).get("commit") != commit:
        why = "la version signée ne correspond pas à la version demandée"
    return (f"signature du propriétaire refusée : {why}" if why else None), None


def traitees() -> list[str]:
    try:
        return list(json.loads((DIR / "demandes_traitees.json").read_text()))
    except Exception:  # noqa: BLE001
        return []


def alerte(titre: str, msg: str) -> None:
    subprocess.run([*cmd("NELYQOR_MAJ_ALERT_CMD", "bash scripts/alerte.sh"), titre, msg], cwd=ROOT,
                   capture_output=True, timeout=60)


def refuser(d: dict[str, Any], raison: str) -> int:
    ecrire_etat(en_cours=False, derniere={"id": d.get("id"), "commit": d.get("commit"), "resultat": "refusee",
                                          "raison": raison, "fin_ms": int(time.time() * 1000)})
    alerte("Mise a jour refusee", raison[:200])
    return 2


def traiter() -> int:
    d = lire_demande()
    if not d:
        return 0
    did, commit = str(d.get("id") or ""), str(d.get("commit") or "")
    deja = traitees()
    if not did or did in deja:
        return 0
    (DIR / "demandes_traitees.json").write_text(json.dumps((deja + [did])[-500:]))  # jamais traitée deux fois
    if not SHA.fullmatch(commit):
        return refuser(d, "identifiant de version invalide")
    try:
        key = bytes.fromhex(KEY_FILE.read_text().strip())
    except Exception:  # noqa: BLE001
        key = None
    try:
        why, action = verifier_preuve(d, key, deja, commit)
    except Exception as e:  # noqa: BLE001 — preuve illisible : refus (jamais d'installation par défaut)
        why, action = f"autorisation illisible ({type(e).__name__})", None
    if why is not None:
        return refuser(d, why)
    try:
        git("fetch", "-q", "origin", BRANCH)
        subprocess.run(["git", "merge-base", "--is-ancestor", commit, "FETCH_HEAD"], cwd=ROOT, check=True,
                       capture_output=True, timeout=60)
    except subprocess.CalledProcessError:
        return refuser(d, f"la version {commit[:12]} ne fait pas partie de origin/{BRANCH} (non approuvée)")
    cur = git("rev-parse", "HEAD")
    retour = commit == precedente(cur)   # PATCH 14 : retour à la version précédente (déjà installée avec succès)
    if action is not None and (action == "revenir") != retour:   # PATCH 14.2 : l'action autorisée doit être exacte
        return refuser(d, "l'action autorisée (" + ("retour arrière" if action == "revenir" else "installation")
                       + ") ne correspond pas à cette version : refus")
    if not retour:
        ok, why = approbation(commit)
        if not ok:
            return refuser(d, why)
    debut = int(time.time() * 1000)
    journal: list[str] = []
    ecrire_etat(en_cours=True, progression={"etape": "Démarrage", "n": 0, "sur": 4, "debut_ms": debut, "journal": []},
                derniere={"id": did, "commit": commit, "resultat": "en_cours", "debut_ms": debut})
    p = subprocess.Popen([*cmd("NELYQOR_MAJ_UPDATER", "bash scripts/mise_a_jour.sh"),
                          *(["--revenir", commit] if retour else ["--appliquer", commit])],
                         cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    etape, n = "Démarrage", 0
    assert p.stdout is not None
    for ligne in p.stdout:
        journal = (journal + [ligne.rstrip()[:200]])[-30:]
        for i, (motif, lib) in enumerate(ETAPES):
            if motif in ligne:
                etape, n = lib, min(i + 1, 4)
        ecrire_etat(progression={"etape": etape, "n": n, "sur": 4, "debut_ms": debut, "journal": journal})
    rc = p.wait()
    apres = git("rev-parse", "HEAD")
    if rc == 0 and apres == commit:
        res, msg = "reussie", (f"retour à la version {commit[:12]} réussi" if retour else
                               f"version {commit[:12]} installée et vérifiée")
    elif apres == cur:
        res, msg = "echec_restauree", f"échec de la version {commit[:12]} : version précédente {cur[:12]} restaurée"
    else:
        res, msg = "echec_intervention", "échec et restauration non confirmée : intervention requise (docs/RUNBOOKS.md)"
    ecrire_etat(en_cours=False, progression={"etape": "Terminé" if res == "reussie" else "Échec", "n": 4, "sur": 4,
                                             "debut_ms": debut, "journal": journal},
                derniere={"id": did, "commit": commit, "resultat": res, "raison": msg, "debut_ms": debut,
                          "fin_ms": int(time.time() * 1000)})
    alerte("Mise a jour reussie" if res == "reussie" else "Mise a jour en echec", msg)
    try:
        verifier()
    except Exception as e:  # noqa: BLE001 — l'installation est terminée ; seule la vérification suivante a échoué
        ecrire_etat(erreur_verification=f"{type(e).__name__}")
    return 0 if res == "reussie" else 1


def main(argv: list[str]) -> int:
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / ".verrou", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # une seule installation à la fois
        except BlockingIOError:
            print("agent déjà en cours : rien à faire")
            return 0
        mode = argv[1] if len(argv) > 1 else "cycle"
        rc = traiter() if mode == "cycle" else 0
        if mode == "verifier" or int(time.time() * 1000) - int(lire_etat().get("verifie_ms") or 0) > VERIF_EVERY_S * 1000:
            try:
                verifier()
            except Exception as e:  # noqa: BLE001
                ecrire_etat(erreur_verification=f"{type(e).__name__} : {str(e)[:150]}")
        return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
