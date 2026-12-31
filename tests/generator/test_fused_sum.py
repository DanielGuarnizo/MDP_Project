"""The fused sum of products: the C functions, compiled as software, against the software model, and both against the exact sum."""
import subprocess
from fractions import Fraction

import numpy as np
import pytest

from tests import common  # noqa: F401  (puts src on sys.path)
from generator import fused_sum
from generator.layer_data import tree

LUT_LANES = (0, 5, 16)         # lanes whose small products are made in LUTs
CHANNELS = 3                   # two that share DSPs, and one alone
GROUPS = (1, 2, 3, 4, 8)       # that a drain adds


def _program(functions, words_in, results, body) -> str:
    """A program that reads words_in fp32 words at a time and writes the 64-bit words r[0 .. results - 1] that `body` makes of them."""
    return "\n".join([functions, "#include <stdio.h>", "int main(void) {", f"    unsigned in[{words_in}]; unsigned long long r[{results}];",
                      f"    while (fread(in, 4, {words_in}, stdin) == {words_in}) {{", *body, f"        fwrite(r, 8, {results}, stdout);", "    }", "}"])


def _every(name, a, b) -> str:
    return ", ".join(f"{name}[{i}]" for i in range(a, b))


def _group(lut_lanes) -> str:
    """The columns of CHANNELS channels: 16 activations and each channel's 16 weights -> f_word() of each."""
    low = []
    for m in range(CHANNELS):
        for i in range(16):
            unit = fused_sum.small_unit(i, m, CHANNELS, lut_lanes)
            if unit != "two":
                low.append(f"        low[{m}][{i}] = f_{unit}(a[{i}], w[{m}][{i}]);")
            elif m % 2 == 0:
                low.append(f"        low[{m}][{i}] = low[{m + 1}][{i}] = f_two(a[{i}], w[{m}][{i}], w[{m + 1}][{i}]);")
    sums = [line for m in range(CHANNELS) for line in (
        "        for (int i = 0; i < 8; i++) p[i] = f_pair(a[2 * i], w[{0}][2 * i], a[2 * i + 1], w[{0}][2 * i + 1]);".format(m),
        f"        t = f_top({_every('p', 0, 8)});",
        *[f"        y[{i}] = f_align(f_{fused_sum.high_unit(i, m, CHANNELS, lut_lanes)}(f_keep(a[{i}]), v[{m}][{i}], low[{m}][{i}], p[{i // 2}]), t);" for i in range(16)],
        f"        r[{m}] = f_word(f_total(f_part0({_every('y', 0, 8)}, f_power(t)), f_part1({_every('y', 8, 16)}), f_count({_every('y', 0, 16)})));")]
    return _program(fused_sum.group_functions(CHANNELS, lut_lanes), 16 * (CHANNELS + 1), CHANNELS, [
        f"        unsigned w[{CHANNELS}][16], v[{CHANNELS}][16], p[8], y[16], t; unsigned long long a[16], low[{CHANNELS}][16];",
        "        for (int i = 0; i < 16; i++) a[i] = f_take(in[i]);",
        f"        for (int i = 0; i < {16 * CHANNELS}; i++) {{ unsigned long long x = f_load(in[16 + i]);",
        "            w[i / 16][i % 16] = (unsigned)x & 255 | (unsigned)(x >> 26) << 8; v[i / 16][i % 16] = (unsigned)(x >> 8) & 0x3FFFF; }", *low, *sums])


def _drain(groups) -> str:
    """The sum so far, then each group's sum and power -> the new sum."""
    n = groups + 1
    largest = ", ".join(f"f_largest({', '.join(f'in[{2 + 2 * i}]' for i in some)})" for some in fused_sum.powers(groups))
    return _program(fused_sum.drain_functions(groups), 1 + 2 * groups, 1, [
        f"        unsigned long long p[{n}], y[{n}]; unsigned t;", f"        for (int i = 0; i < {groups}; i++) p[i] = f_keep(f_sum(in[1 + 2 * i], in[2 + 2 * i]));",
        f"        p[{groups}] = f_keep(f_before(in[0])); t = f_top({largest}, p[{groups}]);", f"        for (int i = 0; i < {n}; i++) y[i] = f_align(p[i], t);",
        f"        r[0] = f_round(f_shift(f_size(f_add({_every('y', 0, n)}, f_scale(t)))));"])


def _compiled(folder, text):
    (folder / "unit.c").write_text(text)
    subprocess.run(["gcc", "-O2", "-Wall", "-Wno-parentheses", "-o", folder / "unit", folder / "unit.c"], check=True)

    def run(words):            # (word, sum) -> (result, sum)
        out = subprocess.run([folder / "unit"], input=np.ascontiguousarray(words.T).tobytes(), capture_output=True, check=True).stdout
        return np.frombuffer(out, np.uint64).reshape(words.shape[1], -1).T
    return run


@pytest.fixture(scope="module", params=LUT_LANES)
def group(request, tmp_path_factory):
    run = _compiled(tmp_path_factory.mktemp("group"), _group(request.param))

    def sums(x, w):            # w: (channel, lane, sum) -> (channel, sum): the sums, their powers
        words = run(np.concatenate([x, *w]).astype(np.float32))
        return words.astype(np.uint32).astype(np.int32).astype(np.int64), (words >> np.uint64(32)).astype(np.int64)
    return sums


@pytest.fixture(scope="module", params=GROUPS)
def drain(request, tmp_path_factory):
    run = _compiled(tmp_path_factory.mktemp("drain"), _drain(request.param))

    def new(before, sums):     # one pass; before: fp32, sums: (sums, powers) of each group
        words = [before.view(np.uint32)] + [v.astype(np.int64).astype(np.uint32) for pair in sums for v in pair]
        return run(np.stack(words))[0].astype(np.uint32).view(np.float32)
    new.groups = request.param
    return new


def _cases(n):
    """{kind: (activations, weights)}: n sums of 16 products each."""
    rng = np.random.default_rng(3)
    normal, uniform = (lambda s=1.0: rng.normal(0, s, (16, n))), (lambda a, b: rng.uniform(a, b, (16, n)))
    half = rng.normal(0, 1, (2, 8, n))
    order = rng.permuted(np.tile(np.arange(16)[:, None], n), axis=0)
    pick = lambda a: np.take_along_axis(a, order, 0)                                                                 # noqa: E731
    power = lambda a, b: 2.0 ** rng.integers(a, b, (16, n))                                                           # noqa: E731
    cases = {"gaussian": (normal(), normal(.1)), "after a ReLU": (uniform(0, 6) * (uniform(0, 1) > .5), normal(.05)),
             "integers": (rng.integers(-1000, 1000, (16, n)), rng.integers(-500, 500, (16, n))),
             "wide exponents": (normal() * power(-30, 31), normal() * power(-30, 31)),
             "cancelling": (pick(np.concatenate([half[0], half[0]])), pick(np.concatenate([half[1], -half[1]]))),
             "one sign": (uniform(0, 1), uniform(0, 1)), "one sign, gaussian": (np.abs(normal()), np.abs(normal(.05))),
             "nearly equal": (uniform(.9, 1), uniform(.9, 1)),
             "tiny": (normal() * power(-63, -57), normal() * power(-66, -59)), "huge": (normal() * power(60, 65), normal() * power(58, 63))}
    return {k: (x.astype(np.float32), w.astype(np.float32)) for k, (x, w) in cases.items()}


def _channels(w):
    """Each channel's weights: the case's own, turned by some sums, so that two that share a DSP differ."""
    return np.stack([np.roll(w, 5 * m, 1) for m in range(CHANNELS)])


def _turned(v, k):
    return np.roll(v, 7 * k + 1, 1)


def _passes(x, w, passes, groups):
    """[[(activations, weights) of a group] of a pass]: the case's sums, turned so that no two are the same."""
    return [[(_turned(x, g + groups * p), _turned(w, g + groups * p)) for g in range(groups)] for p in range(passes)]


def test_a_group_in_c_and_in_software_agree_to_the_bit(group):
    for name, (x, w) in _cases(20000).items():
        w = _channels(w)
        for m, (total, power) in enumerate(zip(*group(x, w))):
            right = fused_sum.column(x, w[m])
            assert (total == right[0]).all() and (power == right[1]).all(), (name, m)


def test_a_drain_in_c_and_in_software_agree_to_the_bit(drain):
    for name, (x, w) in _cases(4000).items():
        c, software = np.zeros(4000, np.float32), None                      # a first pass adds to zero
        for pairs in _passes(x, w, 3, drain.groups):
            sums = [fused_sum.column(*pair) for pair in pairs]
            c, software = drain(c, sums), fused_sum.accumulate(software, sums)
            assert c.tobytes() == software.tobytes(), name


def test_an_input_that_is_no_finite_number_gives_no_number_in_its_own_sum_only(group):
    """A weight that is not finite is the sign of the operand that two channels share: the other channel's sum must not see it."""
    x, w = np.ones((16, 4), np.float32), np.ones((CHANNELS, 16, 4), np.float32)
    x[3, 0], w[0, 8, 1], w[1, 15, 2] = np.inf, np.nan, -np.inf
    expected = np.array([[1, 1, 0, 0], [1, 0, 1, 0], [1, 0, 0, 0]], bool)
    for m, sums in enumerate(zip(*group(x, w))):
        for v in (sums, fused_sum.column(x, w[m])):
            assert ((v[1] == fused_sum.NOT_FINITE) == expected[m]).all()
            for result in (fused_sum.accumulate(None, [v]), fused_sum.accumulate(np.ones(4, np.float32), [v, v]) - 17):
                assert (np.isnan(result) == expected[m]).all() and (result[~expected[m]] == 16).all()


def test_sums_that_leave_the_range_of_fp32():
    one = lambda v: np.full((16, 1), v, np.float32)                                                                   # noqa: E731
    big, small = fused_sum.column(one(2.0 ** 70), one(2.0 ** 60)), fused_sum.column(one(2.0 ** -70), one(2.0 ** -70))
    assert fused_sum.accumulate(None, [big]) == np.inf and fused_sum.accumulate(None, [(-big[0], big[1])]) == -np.inf
    assert fused_sum.accumulate(None, [small]).tobytes() == np.zeros(1, np.float32).tobytes()                  # a positive zero
    assert np.isnan(fused_sum.accumulate(np.full(1, np.inf, np.float32), [small]))


@pytest.mark.parametrize("passes, groups", [(1, 1), (4, 1), (4, 2), (4, 4), (16, 2)])
def test_its_error_is_on_average_no_larger_than_with_fp32_additions(passes, groups, capsys):
    """Mean error of an output's sum, in units of the last place of its largest product. The sums are exact fractions. fp32 additions: a
    tree over the 16 products, a tree over the groups, and the passes in turn."""
    n = 3000 // (passes * groups)
    with capsys.disabled():
        print(f"\n  {f'{passes} x {groups}':20} fp32 additions, fused")
        for name, (x, w) in _cases(n).items():
            if name in ("tiny", "huge"):              # there the results leave the range of fp32
                continue
            data, fp32, fused = _passes(x, w, passes, groups), np.float32(-0.0), None
            for pairs in data:
                fp32 = fp32 + tree([tree([np.float32(a * b) for a, b in zip(*pair)]) for pair in pairs])
                fused = fused_sum.accumulate(fused, [fused_sum.column(*pair) for pair in pairs])
            error = np.zeros((2, n))
            for i in range(n):
                parts = [Fraction(float(a)) * Fraction(float(b)) for pairs in data for x_, w_ in pairs for a, b in zip(x_[:, i], w_[:, i])]
                unit_of = max(map(abs, parts)) / 2 ** 24 or 1
                error[:, i] = [float(abs(Fraction(float(v[i])) - sum(parts)) / unit_of) for v in (fp32, fused)]
            fp32, fused = error.mean(1)
            print(f"  {name:20} {fp32:.3f}, {fused:.3f}")
            assert fused <= fp32
