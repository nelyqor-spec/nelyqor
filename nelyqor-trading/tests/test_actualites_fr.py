"""Actualités en français : traduction locale, cache persistant, contrôle de fidélité, pannes du moteur,
pertinence, doublons, obsolescence, impact (haussier, baissier, neutre, indéterminé), fiabilité, résumé, datation,
revalidation par l'API et isolation (le moteur de trading ne lit jamais les actualités)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from backend.news import traduction as T
from backend.news.enrichissement import (
    IMPACTS,
    dedoublonner,
    enrichir,
    fiabilite,
    impact,
    pertinence,
    resume,
)
from backend.news.langue import detecter

NOW = 1_800_000_000_000
H = 3_600_000
ROOT = Path(__file__).resolve().parents[1]

DICO = {
    "Exchange XYZ hacked, 40 million in bitcoin stolen": "La plateforme XYZ piratée, 40 millions en bitcoins volés",
    "Attackers drained hot wallets.": "Les attaquants ont vidé les portefeuilles chauds.",
    "SEC approves spot Ether ETF": "La SEC approuve l'ETF Ether au comptant",
    "The decision opens the door to institutional flows.": "La décision ouvre la porte aux flux institutionnels.",
    "Bitcoin price analysis: what to know this week": "Analyse du prix du bitcoin : ce qu'il faut savoir cette semaine",
}


class FauxTraducteur:
    moteur = "faux (test)"

    def __init__(self, dico=None, casse=False):
        self.dico = dico or DICO
        self.appels = 0
        self.casse = casse

    def traduire(self, textes):
        self.appels += 1
        if self.casse:
            raise RuntimeError("moteur en panne")
        return [self.dico.get(t, "texte inventé sans rapport 999") for t in textes]


def carte(titre, extrait="", **kw):
    c = {"id": titre[:10], "titre": titre, "extrait": extrait, "url": "https://www.coindesk.com/x", "source": "coindesk.com",
         "editeurs": ["coindesk.com"], "date_ms": NOW - 2 * H, "date_type": "publication", "recu_ms": NOW - H,
         "cryptos": [], "themes": [], "impact": "indetermine", "importance": "moyenne", "analyse": [], "officiel": False}
    c.update(kw)
    return c


# ------------------------------------------------------------------ langue et traduction
def test_detection_de_la_langue():
    assert detecter("Exchange XYZ hacked as the attackers drained the hot wallets") == "en"
    assert detecter("Le bitcoin dépasse un seuil symbolique selon les analystes") == "fr"
    assert detecter("BTC") == "inconnue"


def test_controle_de_fidelite_rejette_les_traductions_douteuses():
    src = "Exchange XYZ hacked, 40 million in bitcoin stolen"
    assert T.controle(src, DICO[src]) is None
    assert "nombre" in T.controle(src, "La plateforme XYZ piratée, des millions volés")  # montant perdu
    assert T.controle(src, "") == "traduction vide"
    assert T.controle(src, "vol vol vol vol vol vol vol vol vol vol") is not None
    assert T.controle("Bitcoin rises above $100,000", "Le bitcoin dépasse 100 000 $") is None  # séparateurs FR


def test_cache_persistant_evite_les_traductions_repetees(tmp_path):
    tr = FauxTraducteur()
    c1 = T.Cache(tmp_path / "t.db")
    r = T.traduire_textes(["SEC approves spot Ether ETF"], "en", tr, c1)
    assert r[0]["statut"] == "traduit" and tr.appels == 1
    c1.close()
    c2 = T.Cache(tmp_path / "t.db")  # nouveau processus : le cache est sur disque
    r2 = T.traduire_textes(["SEC approves spot Ether ETF"], "en", tr, c2)
    assert r2[0] == {"fr": DICO["SEC approves spot Ether ETF"], "statut": "cache"} and tr.appels == 1
    assert len(c2) == 1


def test_panne_ou_absence_du_moteur_rien_n_est_invente(tmp_path):
    src = ["Exchange XYZ hacked, 40 million in bitcoin stolen"]
    assert T.traduire_textes(src, "en", None, None)[0] == {"fr": None, "statut": "indisponible"}
    assert T.traduire_textes(src, "en", FauxTraducteur(casse=True), None)[0]["statut"] == "indisponible"
    rej = T.traduire_textes(["Unknown sentence about 12 tokens"], "en", FauxTraducteur(), T.Cache(tmp_path / "c.db"))
    assert rej[0]["statut"] == "rejetee" and rej[0]["fr"] is None  # sortie incohérente : rejetée, pas affichée
    assert T.traduire_textes(["Texte français"], "fr", None, None)[0] == {"fr": "Texte français", "statut": "original_fr"}
    assert T.traduire_textes(["Bitcoin steigt"], "autre", FauxTraducteur(), None)[0]["statut"] == \
        "langue_non_prise_en_charge"


def _zip(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return b.getvalue()


def test_installation_du_modele_empreinte_verifiee_et_extraction_sure(tmp_path):
    data = _zip({"translate-en_fr-1_9/model/model.bin": b"x", "translate-en_fr-1_9/sentencepiece.model": b"y"})
    sha = hashlib.sha256(data).hexdigest()
    # empreinte différente : refusé, rien d'installé ; réessai seulement après le délai
    assert T.installer(tmp_path, sha256="0" * 64, fetch=lambda u, n: data, now=1000.0) is None
    assert not (tmp_path / "modeles" / T.MODEL_NAME / ".verifie.json").exists()
    assert T.installer(tmp_path, sha256=sha, fetch=lambda u, n: data, now=1001.0) is None  # trop tôt
    d = T.installer(tmp_path, sha256=sha, fetch=lambda u, n: data, now=1000.0 + T.RETRY_AFTER_S + 1)
    assert d is not None and (d / ".verifie.json").exists()
    assert T.installer(tmp_path, sha256=sha, fetch=lambda u, n: b"jamais") == d  # déjà vérifié : pas de retéléchargement
    evil = _zip({"../evade.txt": b"x"})
    with pytest.raises(ValueError):
        T.extraire(evil, tmp_path / "x")
    assert not (tmp_path / "evade.txt").exists()
    # réseau coupé : None, jamais d'exception
    def boom(u, n):
        raise OSError("réseau coupé")
    assert T.installer(tmp_path / "b", sha256=sha, fetch=boom, now=5.0) is None


def test_empreinte_du_modele_epinglee_dans_le_code():
    assert len(T.MODEL_SHA256) == 64 and all(c in "0123456789abcdef" for c in T.MODEL_SHA256)
    assert T.MODEL_URL.startswith("https://")


def test_traduction_desactivee_pendant_les_tests():
    assert os.environ.get("NELYQOR_TRADUCTION") == "0" and T.charger(Path("/inexistant")) is None


# ------------------------------------------------------------------ pertinence, impact, fiabilité, résumé
def test_impact_quatre_classes_et_explication():
    assert impact(["Exchange XYZ hacked, 40 million in bitcoin stolen"])[0] == "baissier"
    assert impact(["SEC approves spot Ether ETF"])[0] == "haussier"
    assert impact(["Bitcoin price analysis: what to know this week"])[0] == "neutre"
    assert impact(["Bitcoin trades sideways"])[0] == "indetermine"
    i, e = impact(["Exchange hacked after it lists new token on Binance", "binance lists XYZ"])
    assert i == "indetermine" and "contradictoires" in e  # jamais de choix arbitraire
    assert impact(["La plateforme a été piratée"])[0] == "baissier"  # règles aussi en français
    assert set(IMPACTS) == {"haussier", "baissier", "neutre", "indetermine"}


def test_pertinence_crypto_contexte_hors_sujet():
    assert pertinence(carte("Bitcoin ETF sees inflows")) == "crypto"
    assert pertinence(carte("Fed keeps interest rates unchanged", officiel=True)) == "contexte"
    assert pertinence(carte("Fed keeps interest rates unchanged")) == "hors_sujet"
    assert pertinence(carte("Local football results for the weekend")) == "hors_sujet"
    assert pertinence(carte("Something", cryptos=["SOL"])) == "crypto"
    assert pertinence(carte("Whether markets rise or not")) == "hors_sujet"  # « ether » dans « whether » : non


def test_doublons_regroupes_editeurs_cumules():
    a = carte("Exchange XYZ hacked, 40 million in bitcoin stolen", editeurs=["coindesk.com"], recu_ms=NOW - 3 * H)
    b = carte("Exchange XYZ hacked: 40 million in bitcoin stolen by attackers", editeurs=["decrypt.co"], recu_ms=NOW - H)
    c = carte("Solana developers ship new client")
    out, n = dedoublonner([b, a, c])
    assert n == 1 and len(out) == 2
    g = next(x for x in out if "hacked" in x["titre"])
    assert g["editeurs"] == ["coindesk.com", "decrypt.co"] and g["recu_ms"] == NOW - 3 * H  # le plus ancien gardé


def test_fiabilite_officiel_distinct_de_corroboration():
    assert fiabilite({"officiel": True, "editeurs": ["sec.gov"]})["libelle"] == "Source officielle"
    assert "Corroborée par 3" in fiabilite({"editeurs": ["a", "b", "c"]})["libelle"]
    assert "non corroborée" in fiabilite({"editeurs": ["a"]})["libelle"]
    f = fiabilite({"officiel": True, "editeurs": ["sec.gov", "coindesk.com"]})
    assert f["officiel"] and f["editeurs_independants"] == 2 and "officielle, corroborée" in f["libelle"]
    assert "confiance" not in json.dumps(f) and "score" not in json.dumps(f)


def test_resume_court_sans_invention():
    lignes = resume("La SEC approuve l'ETF Ether au comptant", "La décision ouvre la porte aux flux institutionnels.",
                    ["ETH"], "haussier", "événement de type « ETF »", fiabilite({"editeurs": ["a", "b"]}))
    assert 2 <= len(lignes) <= 4 and lignes[0].startswith("La décision") and "ETH" in lignes[1]
    assert resume(None, None, ["BTC"], "baissier", "x", fiabilite({})) is None  # pas de traduction : pas de résumé


def test_enrichissement_complet_datation_tri_et_filtrage(tmp_path):
    feed = {"genere_ms": NOW, "actualites": [
        carte("Exchange XYZ hacked, 40 million in bitcoin stolen", "Attackers drained hot wallets.", cryptos=["BTC"],
              importance="elevee", editeurs=["coindesk.com", "decrypt.co", "theblock.co"]),
        carte("SEC approves spot Ether ETF", "The decision opens the door to institutional flows.", cryptos=["ETH"],
              officiel=True, importance="elevee", date_ms=NOW - 5 * H),
        carte("Le bitcoin se stabilise après une semaine agitée", "Les analystes restent prudents.", cryptos=["BTC"],
              importance="moyenne"),
        carte("Bitcoin price analysis: what to know this week", importance="faible"),
        carte("Old bitcoin story resurfaces", date_ms=NOW - 80 * H),            # obsolète (publication > 72 h)
        carte("Local football results for the weekend"),                          # hors sujet
        carte("Exchange XYZ hacked: 40 million in bitcoin stolen by attackers"),  # doublon
    ]}
    tr = FauxTraducteur()
    out = enrichir(feed, tr, T.Cache(tmp_path / "c.db"), NOW)
    f = out["filtrage"]
    assert f == {"recues": 7, "obsoletes": 1, "hors_sujet": 1, "doublons": 1, "affichees": 4}
    by = {c["titre_original"]: c for c in out["actualites"]}
    hack = by["Exchange XYZ hacked, 40 million in bitcoin stolen"]
    assert hack["titre_fr"] == DICO[hack["titre_original"]] and hack["extrait_fr"].startswith("Les attaquants")
    assert hack["impact"] == "baissier" and "piratage" in hack["impact_explication"]
    assert hack["url"] == "https://www.coindesk.com/x"  # lien original conservé
    assert hack["date_publication_ms"] == NOW - 2 * H and hack["date_recuperation_ms"] == NOW - H  # deux dates
    assert 2 <= len(hack["resume_fr"]) <= 4 and hack["traduction"]["statut"] == "traduit"
    etf = by["SEC approves spot Ether ETF"]
    assert etf["impact"] == "haussier" and etf["fiabilite"]["officiel"]
    fr = by["Le bitcoin se stabilise après une semaine agitée"]
    assert fr["langue"] == "fr" and fr["titre_fr"] == fr["titre_original"] and fr["traduction"]["statut"] == "original_fr"
    assert by["Bitcoin price analysis: what to know this week"]["impact"] == "neutre"
    imps = [c["importance"] for c in out["actualites"]]
    assert imps == sorted(imps, key={"elevee": 0, "moyenne": 1, "faible": 2}.get)  # classées par importance
    assert "Aucune décision" not in json.dumps(out["regles"]) and "AUCUNE décision" in out["regles"]["influence"]
    n = tr.appels
    enrichir(feed, tr, T.Cache(tmp_path / "c.db"), NOW)  # 2e passage : tout vient du cache
    assert tr.appels == n


def test_enrichissement_sans_moteur_affiche_l_original_signale(tmp_path):
    feed = {"genere_ms": NOW, "actualites": [carte("SEC approves spot Ether ETF", cryptos=["ETH"])]}
    c = enrichir(feed, None, T.Cache(tmp_path / "c.db"), NOW)["actualites"][0]
    assert c["titre_fr"] is None and c["traduction"]["statut"] == "indisponible" and c["resume_fr"] is None
    assert c["titre_original"] == "SEC approves spot Ether ETF" and c["impact"] == "haussier"


def test_service_bout_en_bout_hors_ligne(tmp_path, monkeypatch):
    from backend.events.collector import FetchResult
    from backend.news import service
    monkeypatch.setattr(service, "http_fetcher", lambda: (lambda spec: FetchResult(None, "", "réseau coupé")))
    monkeypatch.setattr(service, "_TRADUCTEUR", None)
    assert service.run_once(tmp_path) == {"n": 0}
    d = json.loads((tmp_path / "actualites.json").read_text())
    assert d["traduction"]["disponible"] is False and "langue" in d["regles"]


def test_api_revalide_les_champs_francais(tmp_path):
    from backend.api.app import read_news
    from backend.news.feed import write_feed
    p = tmp_path / "a.json"
    write_feed({"genere_ms": NOW, "actualites": [
        {"titre": "SEC approves spot Ether ETF", "titre_fr": "La SEC approuve l'ETF Ether", "impact": "haussier",
         "resume_fr": ["ligne 1", "ligne 2", 3, "ligne 4", "ligne 5"], "traduction": {"statut": "piraté", "moteur": "x"},
         "date_publication_ms": NOW - H, "date_recuperation_ms": "hier", "fiabilite": {"officiel": 1, "libelle": "ok"},
         "url": "https://example.com/a"},
        {"titre": "Ancien format", "impact": "negatif", "url": "javascript:alert(1)"}],
        "filtrage": {"recues": 3, "x": "y"}, "traduction": {"disponible": True, "moteur": "local"}}, p)
    r = read_news(p)
    a, b = r["actualites"]
    assert a["titre_fr"] == "La SEC approuve l'ETF Ether" and a["impact"] == "haussier"
    assert a["resume_fr"] == ["ligne 1", "ligne 2", "ligne 4", "ligne 5"]
    assert a["traduction"]["statut"] == "indisponible"  # statut inconnu : jamais transmis tel quel
    assert a["date_publication_ms"] == NOW - H and a["date_recuperation_ms"] is None
    assert b["impact"] == "baissier" and b["url"] is None and b["titre_fr"] is None
    assert r["filtrage"] == {"recues": 3} and r["traduction"]["disponible"] is True


def test_actualites_jamais_connectees_au_moteur():
    for f in ("backend/runner.py", "backend/portfolio/decision.py", "backend/execution/engine.py",
              "backend/guardian/guardian.py", "backend/analyse/explication.py"):
        src = (ROOT / f).read_text()
        assert "backend.news" not in src and "from ..news" not in src and "from .news" not in src, f
    comp = (ROOT / "compose.yaml").read_text()
    news = comp.split("\n  news:\n")[1].split("\n  laboratoire:\n")[0]
    assert "secrets:" not in news and "engine_data" not in news and "networks: [actualites]" in news


# ------------------------------------------------------------------ modèle RÉEL (workflow nelyqor-traduction seulement)
@pytest.mark.skipif(os.environ.get("NELYQOR_TRADUCTION_REELLE") != "1", reason="modèle réel : workflow dédié")
def test_reel_modele_local_empreinte_epinglee_et_traduction(tmp_path, monkeypatch):
    monkeypatch.setenv("NELYQOR_TRADUCTION", "1")
    tr = T.charger(tmp_path)  # téléchargement + empreinte ÉPINGLÉE + chargement CTranslate2
    assert tr is not None, "modèle non installé (empreinte, réseau ou chargement)"
    feed = {"genere_ms": NOW, "actualites": [
        carte("Exchange XYZ hacked, 40 million in bitcoin stolen", "Attackers drained hot wallets.", cryptos=["BTC"]),
        carte("SEC approves spot Ether ETF", "The decision opens the door to institutional flows.", cryptos=["ETH"])]}
    out = enrichir(feed, tr, T.Cache(tmp_path / "c.db"), NOW)
    for c in out["actualites"]:
        print(c["titre_original"], "->", c["titre_fr"], "|", c["resume_fr"])
        assert c["traduction"]["statut"] == "traduit", c["traduction"]
        assert detecter(c["titre_fr"] + " " + (c["extrait_fr"] or "")) == "fr"
        assert c["resume_fr"] and 2 <= len(c["resume_fr"]) <= 4
    assert "40" in out["actualites"][0]["titre_fr"] or "40" in out["actualites"][1]["titre_fr"]


# ------------------------------------------------------------------ cache navigateur : jamais de mélange de versions
def test_versions_coherentes_et_coquille_revalidee():
    import re
    fe = ROOT / "frontend"
    v = re.search(r'const VERSION = "([^"]+)"', (fe / "sw.js").read_text()).group(1)
    html = (fe / "index.html").read_text()
    assert f'href="app.css?v={v}"' in html and f'src="app.js?v={v}"' in html
    app = (fe / "app.js").read_text()
    imports = re.findall(r'from "\./([a-z]+\.js)(\?v=[^"]*)?"', app)
    assert imports and all(q == f"?v={v}" for _, q in imports), imports
    assert "nelyqor-shell-${VERSION}" in (fe / "sw.js").read_text()
    caddy = (ROOT / "Caddyfile").read_text()
    assert 'header @coquille Cache-Control "no-cache"' in caddy and "*.js *.css" in caddy


def test_detokenisation_sans_marques_sentencepiece():
    assert T.detok(["▁Bitcoin", "▁monte", "▁au", "-", "dessus", "▁de", "▁100", "▁000", "▁$"]) == "Bitcoin monte au-dessus de 100 000 $"
    assert "▁" not in T.detok(["▁La", "▁SEC", "▁a", "▁approuvé"])
