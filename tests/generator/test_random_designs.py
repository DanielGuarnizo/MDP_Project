"""Random legal designs of FactorFlow's space, on random small layers: the C of each, run as software, must give the layer's output. So the generator
builds what FactorFlow may choose, and not only what it has chosen so far."""
import json
import random

import pytest

from tests.factorflow import common  # noqa: F401  (puts FactorFlow on sys.path)
from tests.generator.test_whole_design import exact

import design_space as D
from targets.rowsplit import spec, target as T
from targets.rowsplit.hardware import columns_turn, input_pixels, picks, pixel_channels, pixels_a_beat, strip

FUSED = dict(fused_sum=[True], grp_ctrl=["flow"], port_loaders=[True], port_streams=[True])
ONE_STATE = dict(FUSED, one_state=[True], weights_on_demand=[True], narrow_pixels=[False], drain_blocks=[False])
FORMS = {"fused": dict(FUSED, one_state=[False]), "one state": dict(ONE_STATE, one_state_ports=[False]), "one state ports": dict(ONE_STATE, one_state_ports=[True]),
         "flow": dict(fused_sum=[False], grp_ctrl=["flow"]), "blocks": dict(fused_sum=[False], grp_ctrl=["shared", "nd"]),
         "shared taps": dict(ONE_STATE, one_state_ports=[True], tiles=[1]), "tiles": dict(ONE_STATE, one_state_ports=[True], strips=[1], taps_per_afeed=[1]),
         "tiles of shared taps": dict(ONE_STATE, one_state_ports=[True], strips=[1]),
         "any channels": dict(ONE_STATE, one_state_ports=[True]), "rows at once": dict(ONE_STATE, one_state_ports=[True]),
         "wide stores": dict(ONE_STATE, one_state_ports=[True]), "rows at once, wide stores": dict(ONE_STATE, one_state_ports=[True]),
         "blocks inside": dict(ONE_STATE, one_state_ports=[True], m_inside=[True], tiles=[1]), "blocks inside tiles": dict(ONE_STATE, one_state_ports=[True], m_inside=[True], strips=[1]),
         "columns at once": dict(ONE_STATE, one_state_ports=[True]), "rows and columns at once": dict(ONE_STATE, one_state_ports=[True]),
         "columns at once, blocks inside": dict(ONE_STATE, one_state_ports=[True], m_inside=[True]),
         "small pixels": dict(ONE_STATE, one_state_ports=[True]), "small pixels in chunks": dict(ONE_STATE, one_state_ports=[True]), "small pixels, columns at once": dict(ONE_STATE, one_state_ports=[True]),
         "columns at once, turned": dict(ONE_STATE, one_state_ports=[True]), "rows and columns at once, turned": dict(ONE_STATE, one_state_ports=[True]),
         "odd stores": dict(ONE_STATE, one_state_ports=[True]), "odd stores, columns at once": dict(ONE_STATE, one_state_ports=[True])}
MORE = {"shared taps": ("taps_per_afeed",), "tiles": ("tiles",), "tiles of shared taps": ("taps_per_afeed", "tiles"), "rows at once": ("out_rows",),
        "wide stores": ("wide_store",), "rows at once, wide stores": ("out_rows", "wide_store"), "blocks inside tiles": ("tiles",),
        "columns at once": ("out_columns", "wide_store"), "rows and columns at once": ("out_rows", "out_columns", "wide_store"), "columns at once, blocks inside": ("out_columns", "wide_store"),
        "small pixels, columns at once": ("out_columns", "wide_store"), "columns at once, turned": ("out_columns", "wide_store"),
        "rows and columns at once, turned": ("out_rows", "out_columns", "wide_store"), "odd stores": ("wide_store",), "odd stores, columns at once": ("out_columns", "wide_store")}                          # the parameters that have more than their least
ANY_CHANNELS = ("blocks inside", "blocks inside tiles", "any channels", "rows at once", "wide stores", "rows at once, wide stores",
                "columns at once", "rows and columns at once", "columns at once, blocks inside", "small pixels", "small pixels in chunks", "small pixels, columns at once",
                "columns at once, turned", "rows and columns at once, turned", "odd stores", "odd stores, columns at once")


def _chunks_end_in_words(q, wl) -> bool:
    """Whether the pixels of a chunk, one of several, end in the middle of a memory word."""
    part = strip(q, wl)
    return pixels_a_beat(q, part) > 1 and wl["C"] > pixel_channels(q, part) and input_pixels(q, part) % pixels_a_beat(q, part) > 0


def _draw(rng, form) -> tuple:
    """A point, and the layer it is for. Units of one cycle: the C of the others is written for units that come later."""
    some = lambda values, n: rng.sample(values, min(n, len(values)))                                                 # noqa: E731
    while True:
        wl = D.parse_layer(dict(M=rng.choice([4, 6, 8, 12, 16, 24, 32]), C=rng.choice([1, 2, 3, 4, 5, 6, 8, 12, 16, 20, 24, 40, 48]) if form in ANY_CHANNELS else 16 * rng.choice([1, 2, 3, 4, 6, 8]), P=rng.randint(3, 16), Q=rng.randint(1 if "ports" in form else 3, 18),
                                R=rng.choice([1, 2, 3, 5]), S=rng.choice([1, 2, 3, 5])))
        space = {**T.params(wl), "unit_cycles": [1], "pe": ["vendor"], **FORMS[form]}
        space.update(groups=[g for g in space["groups"] if g <= 8], cols=[c for c in space["cols"] if c <= 12])
        space.update({k: [v for v in space[k] if v > (k != "wide_store")] for k in MORE.get(form, ())})
        if form.startswith("small pixels"):
            space["split"] = [s for s in space["split"] if s.count("x") == 3]
        if not all(space.values()):
            continue
        space = {k: some(v, 3) if k not in ("split", "taps_per_afeed", "lanes", "wide_store") or form not in (*MORE, *ANY_CHANNELS) else v for k, v in space.items()}
        structures = [q for _, q in zip(range(2000), T.structures(space, wl)) if ("turned" not in form or columns_turn(q, wl)) and ("in chunks" not in form or _chunks_end_in_words(q, wl)) and ("odd" not in form or (n := picks(q, wl)) & n - 1)]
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
