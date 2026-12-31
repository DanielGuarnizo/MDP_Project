"""Random legal designs of FactorFlow's space, on random small layers: the C of each, run as software, must give the layer's output. So the generator
builds what FactorFlow may choose, and not only what it has chosen so far."""
import json
import random

import pytest

from tests.factorflow import common  # noqa: F401  (puts FactorFlow on sys.path)
from tests.generator.test_whole_design import exact

import design_space as D
from targets.rowsplit import spec, target as T

FUSED = dict(fused_sum=[True], grp_ctrl=["flow"], port_loaders=[True], port_streams=[True])
ONE_STATE = dict(FUSED, one_state=[True], weights_on_demand=[True], narrow_pixels=[False], drain_blocks=[False])
FORMS = {"fused": dict(FUSED, one_state=[False]), "one state": dict(ONE_STATE, one_state_ports=[False]), "one state ports": dict(ONE_STATE, one_state_ports=[True]),
         "flow": dict(fused_sum=[False], grp_ctrl=["flow"]), "blocks": dict(fused_sum=[False], grp_ctrl=["shared", "nd"])}


def _draw(rng, form) -> tuple:
    """A point, and the layer it is for. Units of one cycle: the C of the others is written for units that come later."""
    some = lambda values, n: rng.sample(values, min(n, len(values)))                                                 # noqa: E731
    while True:
        wl = D.parse_layer(dict(M=rng.choice([4, 6, 8, 12, 16, 24, 32]), C=16 * rng.choice([1, 2, 3, 4, 6, 8]), P=rng.randint(3, 16), Q=rng.randint(1 if "ports" in form else 3, 18),
                                R=rng.choice([1, 2, 3, 5]), S=rng.choice([1, 2, 3, 5])))
        space = {**T.params(wl), "unit_cycles": [1], "pe": ["vendor"], **FORMS[form]}
        space.update(groups=[g for g in space["groups"] if g <= 8], cols=[c for c in space["cols"] if c <= 12])
        space = {k: some(v, 3) for k, v in space.items()}
        structures = [q for _, q in zip(range(2000), T.structures(space, wl))]
        for q in some(structures, 4):
            axes = T.axes_of(q, space, wl)
            if all(axes):
                p = {**q, **T.SIZING, **{k: v for a in axes for k, v in rng.choice(a).items()}}               # at the fastest clock: no C depends on it
                return {n: p[n] for n in space}, wl


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("seed", range(12))
def test_a_random_design_is_exact(tmp_path, form, seed):
    p, wl = _draw(random.Random(f"{form} {seed}"), form)
    assert T.legal(p, wl) is None
    exact(tmp_path, json.loads(json.dumps(spec.write(p, wl, T.board("alveo-u55c"), wl))))
