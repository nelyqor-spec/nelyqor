#!/usr/bin/env python3
"""Crée le hash scrypt du mot de passe propriétaire ET la clé de signature des commandes sensibles.
Usage : python scripts/set_password.py secrets/owner_password_hash [--mot-de-passe-seul | --phrase-seule]
(saisie masquée ; rien n'est affiché ni journalisé)

Deux secrets DISTINCTS (phase 4) :
- le mot de passe de connexion : il transite par l'API (connexion, ré-authentification) ;
- la PHRASE DE SIGNATURE : saisie uniquement dans l'iPhone, jamais envoyée ; la clé du moteur en est dérivée.
  Si la clé dérivait du mot de passe, une API compromise pourrait la recalculer (défaut corrigé).
Phase 7 (révocation, scripts/revoquer_acces.sh) : `--mot-de-passe-seul` ne change que le mot de passe,
`--phrase-seule` ne change que la phrase de signature (nouveau sel + nouvelle clé).
Phase 8 : IDENTIFIANT du propriétaire (2e ligne `identifiant=…` du même fichier, demandé dans un terminal ; Entrée =
garder l'actuel). Défaut R6 corrigé : la phrase est comparée au mot de passe EN VIGUEUR même en `--phrase-seule`, et
en mode `--les-deux` tout est saisi et vérifié AVANT d'écrire quoi que ce soit (les deux secrets ou aucun)."""
from __future__ import annotations

import getpass
import os
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.api.auth import USER_PREFIX, hash_password, parse_owner_secret, valid_username, verify_password  # noqa: E402,E501
from backend.core.command_sig import derive_key, new_salt  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
flags = {a for a in sys.argv[1:] if a.startswith("--")}
if flags - {"--mot-de-passe-seul", "--phrase-seule", "--les-deux"} or len(flags) > 1:
    sys.exit("options : --mot-de-passe-seul | --phrase-seule | --les-deux (défaut)")
dest = Path(args[0] if args else "secrets/owner_password_hash")
dest.parent.mkdir(parents=True, exist_ok=True)
old_hash, old_user = parse_owner_secret(dest.read_text() if dest.exists() else "")
do_pw, do_phrase = "--phrase-seule" not in flags, "--mot-de-passe-seul" not in flags

# ---- 1. SAISIE et vérifications (rien n'est écrit tant que tout n'est pas valide)
pw, user, h = "", old_user, old_hash
if do_pw:
    if sys.stdin.isatty():
        cur = f" [Entrée = garder « {old_user} »]" if old_user else ""
        typed = input(f"Identifiant du propriétaire (3 à 64 caractères : lettres, chiffres, . _ - @){cur} : ").strip()
        user = typed or old_user
        if user and not valid_username(user):
            sys.exit("Identifiant refusé : 3 à 64 caractères, lettres, chiffres, . _ - @ uniquement.")
    pw = getpass.getpass("Mot de passe (12 caractères min.) : ")
    if pw != getpass.getpass("Confirmer : "):
        sys.exit("Les mots de passe diffèrent.")
    try:
        h = hash_password(pw)
    except ValueError as e:
        sys.exit(str(e))
phrase = ""
if do_phrase:
    # clé de signature des commandes sensibles : sel public (API + moteur), clé dérivée (moteur SEUL)
    # PATCH 14.2 : forme Unicode NFC, comme l'iPhone (frontend/app.js) — même phrase, même clé, quel que soit le clavier
    phrase = unicodedata.normalize("NFC", getpass.getpass("Phrase de signature (16 caractères min., DIFFÉRENTE du mot de passe) : "))
    same = (pw and phrase == pw) or (not pw and old_hash and verify_password(phrase, old_hash))
    if len(phrase) < 16 or same:
        sys.exit("Phrase de signature refusée : 16 caractères minimum et différente du mot de passe.")
    if phrase != unicodedata.normalize("NFC", getpass.getpass("Confirmer la phrase de signature : ")):
        sys.exit("Les phrases de signature diffèrent.")

# ---- 2. ÉCRITURE (tout a été vérifié). Contre-expertise phase 8 : fichier temporaire créé DIRECTEMENT en 600
# (jamais lisible par d'autres, même un instant), puis remplacement atomique (un arrêt brutal laisse l'ancien ou le
# nouveau, jamais un fichier vide). L'API et le moteur sont recréés par revoquer_acces.sh : le nouvel inode est vu.


def _write_secret(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


if do_pw:
    _write_secret(dest, h + "\n" + (f"{USER_PREFIX}{user}\n" if user else ""))
    print(f"Mot de passe{' et identifiant' if user else ''} écrits dans {dest} (permissions 600).")
if do_phrase:
    salt = new_salt()
    _write_secret(dest.parent / "owner_command_key", derive_key(phrase, salt).hex() + "\n")
    # sel PUBLIC : écriture EN PLACE (même inode) pour le montage du sel dans Caddy (fichier lié)
    with (dest.parent / "owner_command_salt").open("w") as f:
        f.write(salt + "\n")
    print("Sel de signature et clé moteur (dérivée de la phrase) écrits (permissions 600).")
