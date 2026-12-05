"""Ne pas estimer le pas historique à partir de bougies futures."""
import numpy as np
import pandas as pd
import pytest

from backend.data.resample import resample_ohlc
from backend.data.resample_strict import resample_ohlc_strict
from backend.research.etude15 import preparer
from backend.research.signals import aggregate_daily

H=3_600_000
COLS=("open","high","low","close","volume")

def scene(*hours):
    return pd.DataFrame({k:np.ones(len(hours)) for k in COLS},
                        index=pd.Index(np.asarray(hours,dtype=np.int64)*H))


def test_futur_plus_dense_ne_change_pas_le_premier_bloc_incomplet():
    prefix=scene(0,2)
    full=pd.concat([prefix,scene(*range(4,16))])
    assert resample_ohlc(prefix,"4h").iloc[0].close==1
    assert np.isnan(resample_ohlc(full,"4h").iloc[0].close)
    p=resample_ohlc_strict(prefix,"4h",pas_source_ms=H)
    q=resample_ohlc_strict(full,"4h",pas_source_ms=H)
    pd.testing.assert_series_equal(p.iloc[0],q.iloc[0])
    assert p.iloc[0].isna().all() and q.iloc[1].volume==4


def test_seule_bougie_n_est_pas_un_bloc_complet():
    assert resample_ohlc_strict(scene(0),"4h",pas_source_ms=H).iloc[0].isna().all()


def test_bougie_avec_ohlcv_partiel_ne_compte_pas():
    df=scene(0,1,2,3)
    df.loc[H,"low"]=np.nan
    assert resample_ohlc_strict(df,"4h",pas_source_ms=H).iloc[0].isna().all()


@pytest.mark.parametrize("hours", [(0,1,1,3),(0,2,1,3),(.5,1.5,2.5,3.5)])
def test_refuse_doublons_desordre_ou_hors_grille(hours):
    df=scene(0,1,2,3)
    df.index=pd.Index([int(h*H) for h in hours])
    with pytest.raises(ValueError,match="grille source"):
        resample_ohlc_strict(df,"4h",pas_source_ms=H)


def test_refuse_ratio_non_entier():
    with pytest.raises(ValueError,match="non multiple"):
        resample_ohlc_strict(scene(0,1,2),"75min",pas_source_ms=H)


def test_deux_appelants_utilisent_cadence_reelle():
    assert preparer(scene(0,2),"4h","1h").empty


# PATCH 16 (consolidation) : backend/research/signals.py appartient aux recherches FIGÉES de la phase 5 ; le correctif
# Dote correspondant n'est pas appliqué pour préserver la reproductibilité des générations figées. Défaut connu,
# documenté dans docs/PATCH16_CONSOLIDATION_RECHERCHES.md. strict=True : toute modification du fichier figé échoue ici.
@pytest.mark.xfail(strict=True, reason="signals.py figé (phase 5) : pas de base_ms, défaut connu et documenté")
def test_signals_fige_cadence_reelle():
    d=scene(*range(0,24,2))
    assert aggregate_daily(d,0,"stricte").iloc[0].isna().all()
    assert aggregate_daily(d,0,"stricte",base_ms=2*H).iloc[0].volume==12
