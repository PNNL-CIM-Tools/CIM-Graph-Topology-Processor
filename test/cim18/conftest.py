"""cim18v17 fixtures, all in ``test/test_models``.

``IEEE13_CDPSM/`` and ``IEEE13_tiered/`` are copies of the CIMTBL-Models fixtures of the same names
(https://github.com/PNNL-CIM-Tools/CIMTBL-Models, ``distribution/IEEE/IEEE13_CDPSM`` and
``tiered_tso_dso/IEEE13``); ``node_breaker_substation.cimtbl`` is hand-written for this repo.

``cimtables.load_model`` writes the profile and model scope into the process environment; each load
here restores it afterwards, so the cim17 tests (which select ``cimhub_2023``) are not affected.
"""
import os
from pathlib import Path

import pytest

TEST_MODELS = Path(__file__).parents[1] / 'test_models'
IEEE13 = TEST_MODELS / 'IEEE13_CDPSM' / 'IEEE13_CDPSM.cimtbl'
TIER2 = TEST_MODELS / 'IEEE13_tiered' / 'tier2_switch_delimited.cimtbl'
NODE_BREAKER = TEST_MODELS / 'node_breaker_substation.cimtbl'

_ENVIRONMENT = ('CIMG_CIM_PROFILE', 'CIMG_MODEL_AUTHORITY', 'CIMG_MODEL_NAME')


def load(path: Path):
    """``cimtables.load_model(path)``, with the process environment put back afterwards."""
    import cimtables
    from cimgraph.core.env_vars import get_cim_profile
    with pytest.MonkeyPatch.context() as env:
        for name in _ENVIRONMENT:
            if name in os.environ:
                env.setenv(name, os.environ[name])
            else:
                env.delenv(name, raising=False)
        model = cimtables.load_model(path)
    get_cim_profile.cache_clear()
    return model


@pytest.fixture
def ieee13():
    """A fresh IEEE13_CDPSM FeederModel (the builders change the model they are given)."""
    return load(IEEE13)


@pytest.fixture
def node_breaker():
    """A fresh node-breaker substation NodeBreakerModel."""
    return load(NODE_BREAKER)
