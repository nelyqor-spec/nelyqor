"""Ne pas confondre beaucoup de positions et plusieurs blocs temporels."""
from datetime import datetime, timezone

from backend.research import etude15 as E
from backend.strategies.cycle import Regles


def point(d, net):
    t = int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()*1000)
    return dict(net=net, ts_entree=t, ts_sortie=t+3_600_000, regime="range", raison="stop", barres=1)


def test_vingt_cycles_simultanes_ne_donnent_pas_un_intervalle_ni_un_verdict_robuste():
    pos = [point("2026-01-05", .01) for _ in range(20)]
    finale = E.metriques(pos, Regles(), 100, 4)
    assert finale["incertitude"] == {"blocs": 1, "ic90": None, "p_negative": None}
    assert "NON établi" in E.verdict(finale, {"esperance": .001}, True)


def test_meme_mois_utc_ne_se_coupe_pas_sur_un_multiple_de_30_jours():
    out = E.bootstrap_mensuel([point("2026-01-05",.01),point("2026-01-25",.02)])
    assert out == {"blocs":1, "ic90":None, "p_negative":None}


def test_deux_mois_utc_ne_sont_pas_fusionnes():
    out = E.bootstrap_mensuel([point("2026-01-31",-.01),point("2026-02-01",.03)])
    assert out["blocs"] == 2
    assert out["ic90"][0] < out["ic90"][1]


def test_verdict_refuse_blocs_faibles_ou_non_documentes():
    for inc in ({"p_negative":0}, {"p_negative":0, "blocs":2}):
        f = {"n":40,"esperance":.01,"incertitude":inc}
        assert "NON établi" in E.verdict(f,{"esperance":.001},True)
