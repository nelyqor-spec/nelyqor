"""Détection simple de la langue d'un texte court (titre, extrait) : français, anglais, autre ou inconnue.

Méthode transparente : proportion de mots-outils propres à chaque langue. Suffisant pour décider s'il faut traduire
(les sources du robot publient en français ou en anglais) ; dans le doute, « inconnue » (jamais de traduction forcée).
"""
from __future__ import annotations

import re

_FR = set("le la les un une des du de et est sont pour dans sur avec par au aux ce cette ces qui que pas plus "
          "selon après avant entre leur leurs été être fait sous vers chez ou mais donc en à il elle son sa ses "
          "nous vous ont était va millions milliards hausse baisse".split())
_EN = set("the a an of and is are for in on with by to from this that these which who not more after before "
          "between their been be has have was were its as at will says said over into amid".split())
_DE = set("der die das und ist sind für mit von auf nicht ein eine den dem zu".split())
_ES = set("el los las y es son para con por del una un se que en".split())
_WORD = re.compile(r"[a-zàâäéèêëîïôöùûüÿçœæ']+", re.IGNORECASE)


def detecter(text: str) -> str:
    words = [w.lower().strip("'") for w in _WORD.findall(text or "")]
    if len(words) < 3:
        return "inconnue"
    scores = {k: sum(1 for w in words if w in s) for k, s in (("fr", _FR), ("en", _EN), ("de", _DE), ("es", _ES))}
    if re.search(r"[éèêàùçœ]", text or ""):
        scores["fr"] += 1
    best = max(scores, key=lambda k: scores[k])
    if scores[best] == 0:
        return "inconnue"
    ranked = sorted(scores.values(), reverse=True)
    if ranked[0] == ranked[1]:
        return "inconnue"
    return best if best in ("fr", "en") else "autre"
