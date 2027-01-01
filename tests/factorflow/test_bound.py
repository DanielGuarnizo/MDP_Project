"""What no mapping can beat (targets/rowsplit/bound.py), against designs of the space and against a count by hand."""
import itertools
import math
import random

import numpy as np
import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
import design_space as D
from targets.rowsplit import bound, floorplan as F
from targets.rowsplit import target as T

BOARD = T.board("alveo-u55c")


@pytest.mark.parametrize("loops, most", [((3, 4, 5), 60), ((7, 1, 6), 50), ((1, 1, 1), 9), ((9, 2, 3), 20)])
def test_how_few_iterations_are_left(loops, most):
    ways = [(math.prod(w), math.prod(-(-n // k) for n, k in zip(loops, w))) for w in itertools.product(*(range(1, n + 1) for n in loops))]
    at_once, left = bound._left(loops, most)
    for n in range(1, most + 1):                                # the fewest of any way that runs at most n at the same time
        assert min(v for k, v in ways if k <= n) == left[at_once <= n].min()
    assert sorted(left, reverse=True) == list(left) and len(set(left)) == len(left)


@pytest.mark.parametrize("seed", range(4))
def test_no_design_goes_below_what_no_mapping_beats(seed):
    """On random layers, for random structures of the space: some with very few or many channels, positions or taps."""
    rng, looked = random.Random(seed), 0
    while looked < 20:
        wl = D.parse_layer(dict(M=rng.choice([1, 2, 6, 64, 128, 512]), C=rng.choice([1, 3, 6, 16, 64, 512]), P=rng.choice([5, 14, 56, 224]), Q=rng.choice([3, 14, 56, 224]),
                                R=rng.choice([1, 3, 5]), S=rng.choice([1, 3, 5])))
        space, least = T.params(wl), bound.no_mapping_beats(wl, BOARD)
        assert least["score"] == pytest.approx(D.time_per_free_board(least["time_ms"], least["share"]))
        every = list(T.structures({**space, **{k: [v] for k, v in rng.choice(T.arrays(space, wl)).items()}}, wl))
        for q in rng.sample(every, min(5, len(every))):
            g = T.grid(q, space, wl, BOARD)
            share = max(float(np.min(v)) for v in (g.wires, *D.shares_of(g.resources, BOARD).values()))           # of a design that had the least of everything
            assert D.time_per_free_board(g.time_ms.min(), share) >= least["score"] * (1 - 1e-9)
            looked += 1


@pytest.mark.parametrize("M, C, P, Q, R, S, best", [(64, 64, 56, 56, 3, 3, (0.169813, 0.5509)), (128, 128, 28, 28, 3, 3, (0.169733, 0.551418))])
def test_the_bound_is_near_what_is_found(M, C, P, Q, R, S, best):
    """For a layer whose loops divide well only the feeders, the links and the time to start keep a design from it: a bound much lower would say nothing."""
    least = bound.no_mapping_beats(D.parse_layer(dict(M=M, C=C, P=P, Q=Q, R=R, S=S)), BOARD)
    assert 1 < D.time_per_free_board(*best) / least["score"] < 1.05 and 2_000 < least["pes"] < 3_500


@pytest.mark.parametrize("M, C, P, Q, R, S", [(1, 64, 256, 256, 3, 3), (2, 64, 388, 388, 1, 1)])
def test_a_layer_that_mostly_reads_is_held_back_by_the_wires_of_its_ports(M, C, P, Q, R, S):
    """Few products with every number that comes: twice the ports halve the time, until their wires fill the region beside the memory."""
    least = bound.no_mapping_beats(D.parse_layer(dict(M=M, C=C, P=P, Q=Q, R=R, S=S)), BOARD)
    wires = lambda n: F.least_wires(0.0, *F.platform_wires(n))           # noqa: E731
    assert least["share"] == pytest.approx(wires(least["ports"])) and least["ports"] / 32 < least["share"] < wires(32)
