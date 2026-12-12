"""PATCH 30 — DOSSIER VIDÉO TikTok (≈ 60 s, 9:16, 1080 × 1920) construit UNIQUEMENT à partir d'un bilan quotidien.

Aucun chiffre, aucune transaction et aucune justification ne sont inventés : chaque phrase est remplie avec les champs
du bilan ; un champ absent produit une phrase prudente (« non mesurable ») ou la phrase est omise. La mention de la
simulation (capital fictif) figure dans la voix off, à l'écran et dans la description. Rien n'est envoyé à l'extérieur :
le dossier est généré dans Nelyqor ; la vidéo elle-même est réalisée ensuite par Claude, à partir de la consigne copiée.

Le contenu exporté ne contient aucune clé, aucun identifiant, aucun secret : seuls des champs du bilan explicitement
listés ici sont repris (liste blanche), jamais un objet brut du moteur.
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date
from typing import Any

from .quotidien import heure_paris

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
        "décembre"]
MENTION = "Simulation avec un capital fictif : aucun argent réel n'est investi ni gagné."
STYLE = ("Fond sombre bleu nuit (#050B18, cartes #0B1830), accents bleu cyan (#22D3EE) pour les éléments principaux, "
         "vert (#34D399) pour les gains, rouge (#FB7185) pour les pertes, police sans empattement grasse et lisible, chiffres très "
         "grands, graphiques épurés au style de l'application Nelyqor. Aucun logo d'une marque tierce.")


def _eur(x: float | None, signe: bool = True) -> str:
    if x is None:
        return "non mesurable"
    s = f"{abs(x):,.2f}".replace(",", " ").replace(".", ",")
    return (("+" if x > 0 else "−" if x < 0 else "") if signe else ("−" if x < 0 else "")) + s + " €"


def _pct(x: float | None) -> str:
    if x is None:
        return "non mesurable"
    return ("+" if x > 0 else "−" if x < 0 else "") + f"{abs(x) * 100:.2f}".replace(".", ",") + " %"


def _n(k: int | None, mot: str) -> str:
    k = int(k or 0)
    return f"{k} {mot}{'s' if k > 1 else ''}"


def _prix(x: float | None) -> str:
    if x is None:
        return "non mesurable"
    return f"{x:.10g}".replace(".", ",") + " €"


def _nom(m: str) -> str:
    return m.split("-")[0] if m else m


def date_longue(jour: str) -> str:
    d = date.fromisoformat(jour)
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]} {d.year}"


def selection(b: dict[str, Any]) -> dict[str, Any]:
    """Opérations retenues pour la vidéo : meilleure, pire, plus gros écart au sommet (toutes issues du bilan)."""
    clos = [o for o in b.get("operations") or [] if o.get("cloturee") and o.get("resultat_net_eur") is not None]
    out: dict[str, Any] = {"meilleure": None, "pire": None, "abandon": None}
    if clos:
        m = max(clos, key=lambda o: o["resultat_net_eur"])
        p = min(clos, key=lambda o: o["resultat_net_eur"])
        out["meilleure"] = m if m["resultat_net_eur"] > 0 else None
        out["pire"] = p if p["resultat_net_eur"] < 0 else None
        ab = [o for o in clos if (o.get("abandonne_eur") or 0) > 0]
        if ab:
            out["abandon"] = max(ab, key=lambda o: o["abandonne_eur"])
    return out


def _accroche(b: dict[str, Any], sel: dict[str, Any]) -> str:
    f, a = b["finances"], b["activite"]
    perf = f.get("performance_eur")
    if a.get("achats", 0) == 0 and a.get("ventes", 0) == 0:
        return "Aujourd'hui, mon robot de trading n'a rien acheté. Et c'est peut-être sa meilleure décision."
    if perf is not None and perf > 0 and sel["meilleure"]:
        return f"Mon robot de trading a fini la journée dans le vert. Et sa meilleure affaire, c'est {_nom(sel['meilleure']['marche'])}."
    if perf is not None and perf < 0:
        return "Journée difficile pour mon robot de trading. Je vous montre tout, même ce qui n'a pas marché."
    return "Voici ce que mon robot de trading a fait aujourd'hui, sans filtre."


def construire(b: dict[str, Any]) -> dict[str, Any]:
    """Dossier vidéo complet (texte, découpage, chiffres, consignes) à partir du bilan ``b``."""
    f, a, an = b["finances"], b["activite"], b.get("analyse") or {}
    sel = selection(b)
    jour = b["jour"]
    provisoire = b.get("statut") != "final"
    perf, perf_pct = f.get("performance_eur"), f.get("performance_pct")
    chiffres = [
        {"libelle": "Résultat du jour", "valeur": _eur(perf), "detail": _pct(perf_pct)},
        {"libelle": "Capital fictif", "valeur": _eur(f.get("capital_fin_eur"), signe=False),
         "detail": f"début : {_eur(f.get('capital_debut_eur'), signe=False)}"},
        {"libelle": "Signaux détectés", "valeur": str(a.get("signaux_detectes", 0)),
         "detail": f"{_n(a.get('signaux_acceptes', 0), 'accepté')}, {_n(a.get('signaux_refuses', 0), 'refusé')}"},
        {"libelle": "Achats / ventes", "valeur": f"{a.get('achats', 0)} / {a.get('ventes', 0)}", "detail": ""},
        {"libelle": "Taux de réussite", "valeur": _pct(a.get("taux_reussite")).replace("+", ""),
         "detail": f"{_n(a.get('clotures_gagnantes', 0), 'gagnante')}, {_n(a.get('clotures_perdantes', 0), 'perdante')}"},
        {"libelle": "Frais payés", "valeur": _eur(f.get("frais_eur"), signe=False), "detail": ""},
        {"libelle": "Depuis le début de l'expérience", "valeur": _eur(f.get("performance_cumulee_eur")),
         "detail": _pct(f.get("performance_cumulee_pct"))},
    ]
    # ---------------------------------------------------------------- voix off, segment par segment
    seg_activite = (f"Aujourd'hui, il a repéré {a.get('signaux_detectes', 0)} signaux"
                    + (f" sur {a['cryptos_avec_signal']} cryptomonnaies" if a.get("cryptos_avec_signal") else "")
                    + f". Il en a accepté {a.get('signaux_acceptes', 0)} et refusé {a.get('signaux_refuses', 0)}"
                    + (f" ; au total {a.get('achats', 0)} achats et {a.get('ventes', 0)} ventes." if a.get("achats") or a.get("ventes")
                       else ". Aucun achat : les conditions n'étaient pas réunies."))
    m = sel["meilleure"]
    if m:
        seg_meilleure = (f"Sa meilleure opération : {_nom(m['marche'])}. Achat à {heure_paris(m['heure_achat_ms'])}, "
                         f"revente à {heure_paris(m['heure_vente_ms'])}, pour {_eur(m['resultat_net_eur'])} net, "
                         f"soit {_pct(m['rendement_net'])} après frais.")
    elif a.get("achats"):
        seg_meilleure = "Aucune opération clôturée n'a été gagnante aujourd'hui : rien à mettre en avant de ce côté."
    else:
        seg_meilleure = "Pas d'opération aujourd'hui : le robot a préféré attendre plutôt que de forcer un achat."
    erreurs = []
    if sel["abandon"]:
        o = sel["abandon"]
        erreurs.append(f"Sur {_nom(o['marche'])}, il est monté jusqu'à {_pct(o['gain_max_net'])}, mais il a vendu à "
                       f"{_pct(o['rendement_net'])} : environ {_eur(o['abandonne_eur'], signe=False)} rendus depuis le sommet.")
    if sel["pire"]:
        o = sel["pire"]
        erreurs.append(f"Sa pire opération : {_nom(o['marche'])}, {_eur(o['resultat_net_eur'])}.")
    if not erreurs:
        mv = an.get("mauvaises") or []
        erreurs.append(mv[0]["texte"] + "." if mv else "Pas d'erreur notable relevée aujourd'hui dans les données enregistrées.")
    seg_erreurs = "Mais il a aussi fait des erreurs. " + " ".join(erreurs)
    seg_bilan = (f"Le bilan : {_eur(perf)} sur la journée, soit {_pct(perf_pct)}, frais compris. "
                 f"Le capital fictif passe à {_eur(f.get('capital_fin_eur'), signe=False)}."
                 + (" Ces chiffres sont provisoires : la journée n'est pas terminée." if provisoire else ""))
    seg_conclusion = ("Rappel : c'est une simulation avec de l'argent fictif. Demain, on continue l'expérience pour voir "
                      "si mon robot fait mieux.")
    accroche = _accroche(b, sel)
    decoupage = [
        {"debut_s": 0, "fin_s": 5, "partie": "Accroche", "voix_off": accroche,
         "texte_ecran": "MON ROBOT DE TRADING · JOUR DU " + date_longue(jour).upper(),
         "visuel": "Gros plan sur le résultat du jour (grand chiffre coloré), léger zoom."},
        {"debut_s": 5, "fin_s": 15, "partie": "Activité du robot", "voix_off": seg_activite,
         "texte_ecran": f"{a.get('signaux_detectes', 0)} signaux · {a.get('achats', 0)} achats · {a.get('ventes', 0)} ventes",
         "visuel": "Compteurs animés (signaux, acceptés, refusés), fichier chiffres_cles.png."},
        {"debut_s": 15, "fin_s": 30, "partie": "Meilleures opérations", "voix_off": seg_meilleure,
         "texte_ecran": (f"{_nom(m['marche'])} {_eur(m['resultat_net_eur'])} ({_pct(m['rendement_net'])})" if m
                         else "Aucune opération gagnante"),
         "visuel": ("Graphique de la transaction " + f"operation_{m['marche']}.png" + " : point d'achat cyan, point de vente vert."
                    if m else "Fond sobre, texte seul.")},
        {"debut_s": 30, "fin_s": 42, "partie": "Erreurs et points faibles", "voix_off": seg_erreurs,
         "texte_ecran": " / ".join(dict.fromkeys(e["type"] for e in (an.get("mauvaises") or []))) or "Erreurs du jour",
         "visuel": ("Graphique " + f"operation_{sel['abandon']['marche']}.png" + " : sommet marqué, écart surligné en rouge."
                    if sel["abandon"] else "Liste des erreurs, texte rouge sobre.")},
        {"debut_s": 42, "fin_s": 55, "partie": "Bilan financier", "voix_off": seg_bilan,
         "texte_ecran": f"{_eur(perf)} · {_pct(perf_pct)}", "visuel": "Courbe du capital de la journée (capital_jour.png)."},
        {"debut_s": 55, "fin_s": 60, "partie": "Conclusion", "voix_off": seg_conclusion,
         "texte_ecran": "SIMULATION · CAPITAL FICTIF · À DEMAIN", "visuel": "Logo Nelyqor Trading, mention de simulation."},
    ]
    voix = " ".join(str(s["voix_off"]) for s in decoupage)
    hashtags = ["#crypto", "#trading", "#robottrading", "#bitcoin", "#intelligenceartificielle", "#bourse",
                "#investissement", "#simulation", "#nelyqor"]
    description = (f"Jour du {date_longue(jour)} : mon robot de trading crypto termine à {_eur(perf)} ({_pct(perf_pct)}). "
                   f"{a.get('achats', 0)} achats, {a.get('ventes', 0)} ventes, bonnes et mauvaises décisions expliquées. "
                   f"{MENTION} Pas un conseil en investissement. " + " ".join(hashtags))
    graphiques = [{"fichier": "capital_jour.png", "contenu": "courbe du capital fictif de la journée"},
                  {"fichier": "chiffres_cles.png", "contenu": "carte des chiffres clés"},
                  {"fichier": "operations.png", "contenu": "résultat net de chaque opération clôturée (barres)"}]
    for o in (sel["meilleure"], sel["pire"], sel["abandon"]):
        if o and not any(g["fichier"] == f"operation_{o['marche']}.png" for g in graphiques):
            graphiques.append({"fichier": f"operation_{o['marche']}.png",
                               "contenu": f"prix de {o['marche']} avec achat et vente marqués"})
    dossier = {
        "projet": "Nelyqor Trading", "jour": jour, "date_longue": date_longue(jour), "statut_bilan": b.get("statut"),
        "resume": " ".join(an.get("resume") or []) or "bilan disponible",
        "accroche": accroche, "voix_off": voix, "decoupage": decoupage, "chiffres_cles": chiffres,
        "operations_retenues": {k: _op_publique(v) for k, v in sel.items()},
        "bonnes_decisions": [x["texte"] for x in an.get("bonnes") or []],
        "mauvaises_decisions": [x["texte"] for x in an.get("mauvaises") or []],
        "graphiques": graphiques, "conclusion": seg_conclusion,
        "format": {"ratio": "9:16", "resolution": "1080 × 1920", "duree_s": 60, "sous_titres": "incrustés, gros, centrés bas"},
        "montage": [
            "Rythme rapide : un changement de plan toutes les 2 à 4 secondes, coupes nettes.",
            "Sous-titres mot à mot synchronisés sur la voix off ; chiffres clés en très grand.",
            "Gains en vert, pertes en rouge, éléments principaux en bleu cyan.",
            "Musique d'ambiance électronique discrète, volume bas sous la voix.",
            "Mention « Simulation · capital fictif » visible en permanence en haut de l'écran.",
            "Ne jamais afficher de chiffre absent de ce dossier.",
        ],
        "style": STYLE, "description_tiktok": description, "hashtags": hashtags, "mention_simulation": MENTION,
        "provisoire": provisoire,
    }
    dossier["consigne_claude"] = consigne_claude(dossier, b)
    return dossier


CHAMPS_OP = ("marche", "strategie", "heure_achat_ms", "heure_vente_ms", "prix_achat", "prix_vente", "montant_investi_eur",
             "resultat_net_eur", "rendement_net", "gain_max_net", "abandonne_eur", "motif_vente", "duree_min", "frais_eur")


def _op_publique(o: dict[str, Any] | None) -> dict[str, Any] | None:
    if not o:
        return None
    r = {k: o.get(k) for k in CHAMPS_OP}
    r["heure_achat"] = heure_paris(o.get("heure_achat_ms"))
    r["heure_vente"] = heure_paris(o.get("heure_vente_ms"))
    return r


def consigne_claude(d: dict[str, Any], b: dict[str, Any]) -> str:
    """Consigne complète à coller dans Claude : rien à calculer ni à rédiger en plus."""
    f = b["finances"]
    lignes = [
        f"Réalise une vidéo TikTok verticale pour « Nelyqor Trading », mon robot de trading de cryptomonnaies (Bitvavo), "
        f"à partir du bilan du {d['date_longue']}" + (" (bilan PROVISOIRE, journée en cours)" if d["provisoire"] else "") + ".",
        "",
        "## Format",
        f"- Vertical {d['format']['ratio']}, {d['format']['resolution']}, environ {d['format']['duree_s']} secondes.",
        f"- Sous-titres {d['format']['sous_titres']}.",
        "- Livrable : une vidéo MP4 (ou, si tu ne peux pas produire de vidéo, une page HTML animée de 60 s au même format "
        "et un fichier de sous-titres SRT).",
        "",
        "## Règles impératives",
        f"- {MENTION} Cette mention doit apparaître à l'écran et dans la voix off.",
        "- N'utilise QUE les chiffres et opérations ci-dessous. N'invente aucune transaction, aucun bénéfice, aucune "
        "justification. Si une donnée manque, ne l'affiche pas.",
        "- Ton naturel, dynamique, accessible au grand public, en français ; pas de jargon technique.",
        "- Ce n'est pas un conseil en investissement.",
        "",
        "## Données financières (capital fictif)",
    ]
    lignes += [f"- {c['libelle']} : {c['valeur']}" + (f" ({c['detail']})" if c["detail"] else "") for c in d["chiffres_cles"]]
    lignes += ["", "## Opérations sélectionnées"]
    for k, lib in (("meilleure", "Meilleure"), ("pire", "Pire"), ("abandon", "Plus gros écart au sommet")):
        o = d["operations_retenues"].get(k)
        if o:
            lignes.append(f"- {lib} : {o['marche']} ({o['strategie']}) — achat {o['heure_achat']} à {_prix(o['prix_achat'])}, "
                          f"vente {o['heure_vente']} à {_prix(o['prix_vente'])}, {_eur(o['resultat_net_eur'])} net "
                          f"({_pct(o['rendement_net'])}), sommet {_pct(o['gain_max_net'])}, motif : {o['motif_vente']}.")
    if not any(d["operations_retenues"].values()):
        lignes.append("- Aucune opération clôturée ce jour-là.")
    lignes += ["", "## Analyse des décisions", "Bonnes décisions :"]
    lignes += [f"- {x}" for x in d["bonnes_decisions"]] or ["- aucune relevée"]
    lignes += ["Mauvaises décisions :"] + ([f"- {x}" for x in d["mauvaises_decisions"]] or ["- aucune relevée"])
    lignes += ["", "## Accroche (0–5 s)", d["accroche"], "", "## Découpage seconde par seconde (voix off, texte à l'écran, visuel)"]
    for s in d["decoupage"]:
        lignes += [f"### {s['debut_s']}–{s['fin_s']} s · {s['partie']}", f"Voix off : « {s['voix_off']} »",
                   f"Texte à l'écran : {s['texte_ecran']}", f"Visuel : {s['visuel']}"]
    lignes += ["", "## Voix off complète", d["voix_off"], "", "## Graphiques fournis (dossier exporté)"]
    lignes += [f"- {g['fichier']} : {g['contenu']}" for g in d["graphiques"]]
    lignes += ["Si les fichiers ne sont pas joints, recrée ces graphiques à partir des données ci-dessus uniquement.",
               "", "## Style graphique", d["style"], "", "## Instructions de montage"]
    lignes += [f"- {x}" for x in d["montage"]]
    lignes += ["", "## Conclusion (55–60 s)", d["conclusion"], "", "## Description TikTok", d["description_tiktok"], "",
               "## Hashtags", " ".join(d["hashtags"]), "",
               f"Données : bilan {b.get('statut')} Nelyqor Trading, journée Europe/Paris {b['jour']}, généré à "
               f"{heure_paris(b.get('genere_ms'))} (heure de Paris)."]
    if f.get("notes"):
        lignes += ["Remarques sur les données : " + " ; ".join(f["notes"])]
    return "\n".join(lignes)


def markdown(d: dict[str, Any], b: dict[str, Any]) -> str:
    f, a = b["finances"], b["activite"]
    t = [f"# Nelyqor Trading — bilan du {d['date_longue']}", "", f"*{MENTION}*", "",
         f"Statut : **{b.get('statut')}** · fuseau Europe/Paris", "", "## Résultats financiers", ""]
    t += [f"| {c['libelle']} | {c['valeur']} | {c['detail']} |" for c in d["chiffres_cles"]]
    t.insert(-len(d["chiffres_cles"]), "| Mesure | Valeur | Détail |\n|---|---|---|")
    t += ["", f"- Bénéfices réalisés : {_eur(f.get('benefices_realises_eur'))}",
          f"- Pertes réalisées : {_eur(f.get('pertes_realisees_eur'))}",
          f"- Latent (positions ouvertes) : {_eur(f.get('latent_fin_eur'))}",
          f"- Drawdown du jour : {_eur(f.get('drawdown_jour_eur'), signe=False)}",
          f"- Positions encore ouvertes : {f.get('positions_ouvertes')}", ""]
    t += ["## Activité", "", f"- Signaux : {a.get('signaux_detectes')} ({a.get('signaux_acceptes')} acceptés, "
          f"{a.get('signaux_refuses')} refusés)", f"- Achats / ventes : {a.get('achats')} / {a.get('ventes')}",
          f"- Durée moyenne : {a.get('duree_moyenne_min')} min", "", "## Opérations", "",
          "| Crypto | Stratégie | Achat | Vente | Investi | Résultat net | Sommet | Motif |", "|---|---|---|---|---|---|---|---|"]
    for o in b.get("operations") or []:
        t.append(f"| {o['marche']} | {o['strategie']} | {heure_paris(o['heure_achat_ms'])} | "
                 f"{heure_paris(o['heure_vente_ms']) or 'ouverte'} | {_eur(o['montant_investi_eur'], signe=False)} | "
                 f"{_eur(o['resultat_net_eur']) if o['cloturee'] else '—'} | {_pct(o['gain_max_net'])} | "
                 f"{(o['motif_vente'] or '—').replace('|', '/')} |")
    t += ["", "## Bonnes décisions", ""] + [f"- {x}" for x in d["bonnes_decisions"]]
    t += ["", "## Mauvaises décisions", ""] + [f"- {x}" for x in d["mauvaises_decisions"]]
    t += ["", f"> {(b.get('analyse') or {}).get('avertissement', '')}", "", "## Script de la vidéo", "", d["voix_off"], ""]
    return "\n".join(t)


def csv_operations(b: dict[str, Any]) -> str:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    cols = ["marche", "strategie", "cloturee", "heure_detection", "heure_achat", "prix_achat", "montant_investi_eur",
            "objectif_initial_net", "hausse_max_brute", "gain_max_net", "baisse_max", "heure_vente", "prix_vente",
            "motif_vente", "frais_eur", "resultat_net_eur", "rendement_net", "abandonne_eur", "duree_min"]
    w.writerow(cols)
    for o in b.get("operations") or []:
        r = dict(o, heure_detection=heure_paris(o.get("heure_detection_ms")), heure_achat=heure_paris(o.get("heure_achat_ms")),
                 heure_vente=heure_paris(o.get("heure_vente_ms")))
        w.writerow(["" if r.get(c) is None else (str(r[c]).replace(".", ",") if isinstance(r[c], float) else r[c])
                    for c in cols])
    return out.getvalue()


_MASQUES = (re.compile(r"[A-Za-z0-9+/_=-]{32,}"),                      # jetons, clés, signatures
            re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),                        # adresses électroniques
            re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),                       # adresses IP
            re.compile(r"(?i)(api[_-]?key|secret|token|password|mot de passe)\s*[:=]\s*\S+"))


def nettoyer(x: Any) -> Any:
    """Défense en profondeur avant tout export : masque ce qui ressemble à une clé, un jeton, une adresse électronique
    ou une adresse IP (le bilan n'en contient pas, mais un message d'incident pourrait en citer)."""
    if isinstance(x, str):
        for m in _MASQUES:
            x = m.sub("[masqué]", x)
        return x
    if isinstance(x, dict):
        return {k: nettoyer(v) for k, v in x.items()}
    if isinstance(x, list):
        return [nettoyer(v) for v in x]
    return x


def export(b: dict[str, Any]) -> dict[str, Any]:
    """Fichiers texte du dossier (les PNG sont dessinés par l'application, à partir des mêmes données)."""
    b = nettoyer(b)
    d = construire(b)
    donnees = {"bilan": b, "dossier_video": {k: v for k, v in d.items() if k != "consigne_claude"}}
    return {"dossier": d, "fichiers": {
        "rapport.md": markdown(d, b), "donnees.json": json.dumps(donnees, ensure_ascii=False, indent=1),
        "operations.csv": csv_operations(b), "script_voix_off.txt": d["voix_off"],
        "montage.txt": "\n".join(f"{s['debut_s']}–{s['fin_s']} s · {s['partie']}\n  Texte : {s['texte_ecran']}\n  "
                                 f"Visuel : {s['visuel']}" for s in d["decoupage"]) + "\n\n" + "\n".join(d["montage"]),
        "description_tiktok.txt": d["description_tiktok"], "consigne_claude.txt": d["consigne_claude"]}}
