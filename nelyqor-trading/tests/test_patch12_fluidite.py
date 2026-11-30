"""PATCH 12 — fluidité : garanties de sécurité de la couche réseau et de la navigation (statique, sur le code livré).
Les mesures de performance et le parcours iPhone sont dans scripts/perf_pwa.cjs et scripts/fonctionnel_pwa.cjs."""
from __future__ import annotations

from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "frontend" / "app.js").read_text()


def test_cache_memoire_seulement_jamais_pour_session_commandes_ni_sel():
    assert "const CACHE = new Map()" in JS and "localStorage.setItem(\"cache" not in JS   # mémoire seulement
    for p in ("commands", "command_salt", "export", "session"):
        assert p in JS[JS.index("const SANS_CACHE"):JS.index("const SANS_CACHE") + 200], p
    assert "finally { CACHE.clear(); }" in JS                 # toute commande (POST) invalide le cache
    assert "CACHE.clear(); generation++" in JS                # déconnexion : rien ne reste en mémoire


def test_donnees_anciennes_signalees_et_relues():
    assert "Données d'il y a" in JS and "actualisation" in JS and "FRAIS_MS" in JS
    assert "api(`/api/commands/${id}`, { frais: true })" in JS   # confirmation du moteur : toujours lue en direct


def test_navigation_sans_conflit_ni_double_envoi_et_stop_prioritaire():
    assert "if (gen !== generation) return;" in JS            # un rendu plus récent annule le plus ancien
    assert "scrollPar[" in JS                                  # défilement conservé par onglet
    assert 'path !== "/api/control/emergency_stop" && cmdsEnCours.has(path)' in JS
    assert "if (el.dataset.occupe) return;" in JS             # double pression ignorée
    assert "if (aMoi()) sheet(txt); else toast(txt);" in JS   # la feuille d'arrêt d'urgence n'est jamais écrasée
    assert "en attente de la confirmation du moteur" in JS    # aucune réussite annoncée avant le moteur
