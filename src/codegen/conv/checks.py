from __future__ import annotations

import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from mapping_types import MappingInfo
from codegen.conv.dim_spec import SADimSpec


# =========================
# Static checks
# =========================

def _tiling_completeness_check(mapping: MappingInfo, name: str) -> str:
    """Verify product of tile factors equals total dim size for every dim.

    Returns a human-readable summary string.
    Raises ValueError if any dim's product doesn't match dims[d].
    """
    tiling = mapping.tiling
    dims   = mapping.dims
    parts  = []
    for d in sorted(dims):
        total   = int(dims[d])
        factors = [int(til[d]) for til in tiling.values() if d in til]
        prod    = math.prod(factors) if factors else 1
        if prod != total:
            raise ValueError(
                f"[tiling_check] {name}: dim {d}: tile-factor product {prod} != dims[{d!r}]={total} "
                f"(per-level factors: {factors})"
            )
        if len(factors) > 1:
            parts.append(f"{d}:{total}={'x'.join(str(f) for f in factors)}")
        else:
            parts.append(f"{d}:{total}")
    return "  ".join(parts)


def _compute_expected_mops(mapping: MappingInfo, spec: SADimSpec) -> Dict[str, Any]:
    """Derive expected MOP counts analytically from mapping dims and SA spec.

    Keys returned:
      mac      = M*P*Q*C*R*S          (total multiply-accumulate ops)
      out      = M*P*Q                 (total output writes)
      sa_q_fac = product of Q factors in SA levels
      wt_rtl   = wt_ideal              (AXI DRAM->BRAM reads; preload fetches each once)
      wt_ideal = M*C*R*S              (unique weights, no P re-reads)
      in_ideal = C*(P+R-1)*(Q+S-1)   (unique input activations)
      onchip_wt_rtl = mac // sa_q_fac  (BRAM->register weight_tile fills, Phase 1)

    NOTE on the two weight counters. `wt_rtl` counts the *AXI* reads that fill
    `gb_weight` from DRAM -- that is genuinely 1.0x ideal. `onchip_wt_rtl` counts
    the *on-chip* `gb_weight -> weight_tile` fills in Phase 1, which is a different
    and much larger number because the preload sits inside the P/Q loops even
    though weights do not depend on P or Q. Measured on ex12_u55c: 14,450,688
    versus wt_ideal 36,864 (392x). FactorFlow's own model expects 294,912
    (`WRegister W_W` in FF_output.txt), i.e. FF already allows an 8x re-fetch for
    this mapping, so realistic headroom against FF is ~49x, not 392x.
    """
    d = mapping.dims
    M = int(d["M"]); P = int(d["P"]); Q = int(d["Q"])
    C = int(d.get("C", 1)); R = int(d.get("R", 1)); S = int(d.get("S", 1))

    mac      = M * P * Q * C * R * S
    out      = M * P * Q
    wt_ideal = M * C * R * S
    in_ideal = C * (P + R - 1) * (Q + S - 1)

    sa_q_fac = math.prod(f for dm, f, _ in spec.all_dims if dm == 'Q') or 1
    # After GlobalBuffer preload: each weight/input loaded exactly once from AXI
    wt_rtl = wt_ideal
    in_rtl = in_ideal

    # On-chip Phase-1 weight fills. Phase 1 runs once per temporal (non-SA)
    # iteration and copies N_W = N_PE/sa_q_fac elements, so the total is
    # (mac / N_PE) * (N_PE / sa_q_fac) = mac / sa_q_fac.
    onchip_wt_rtl = mac // sa_q_fac

    exp = {
        'mac': mac,
        'out': out,
        'wt_rtl': wt_rtl,
        'wt_ideal': wt_ideal,
        'in_rtl': in_rtl,
        'in_ideal': in_ideal,
        'sa_q_fac': sa_q_fac,
        'onchip_wt_rtl': onchip_wt_rtl,
    }
    exp['ff'] = _ff_expectations(mapping, sa_q_fac)
    return exp


# FactorFlow level/field that each injected counter must be compared against.
# Established by reading FF's own MOP propagation (FactorFlow/model.py:24-52):
# FF computes TOTAL MOPs across all spatial instances, and a level's writes are
# the reads of the level above it (`w_writes = last_w_reads`, model.py:39).
_COUNTER_TO_FF = {
    # One weight is read from the PE's own register per MAC, so WRegister.W_R is
    # FF's MAC count. Verified == M*P*Q*C*R*S on all 21 CONV experiments.
    #
    # Do NOT use OutRegister.Out_W here: FF adds the level-above refills into it
    # (`out_writes += last_out_reads`, FactorFlow/model.py:45), so on the
    # GlobalBuffer architectures it over-counts -- ex12 reports 119,218,176
    # against 115,605,504 real MACs, which shows up as a spurious 0.97x gap.
    'mac':       ('WRegister',   'W_R'),
    'out':       ('DRAM',        'Out_W'),   # writeback to off-chip
    'wt_rtl':    ('DRAM',        'W_R'),     # off-chip weight reads
    'in_rtl':    ('DRAM',        'In_R'),    # off-chip input reads
    'onchip_wt': ('WRegister',   'W_W'),     # PE weight-register fills
    # PE input-register fills -- the exact analogue of onchip_wt. Our counter
    # increments once per PE per iteration (the read sits inside the full SA
    # unroll), which is already FF's total-across-instances unit, so unlike
    # onchip_wt it needs no sa_q_fac conversion.
    'onchip_in': ('InRegister',  'In_W'),
}


def _ff_expectations(mapping: MappingInfo, sa_q_fac: int) -> Dict[str, Any]:
    """FactorFlow's own predicted traffic, plus the unit conversion needed to
    compare it against the counters injected into the generated C.

    THE UNIT PROBLEM (this is the whole reason this function exists).
    FF counts TOTAL memory operations across every spatial instance, so
    `WRegister W_W` is one fill per (PE, weight). The generated kernel does not
    have a per-PE weight array: `weight_tile` holds N_PE / sa_q_fac entries
    because the Q-fanout lanes all read the same weight
    (emit_kernel.py:85,107-109). So `__onchip_wt_count` counts fills of the
    SHARED array and must be multiplied by `sa_q_fac` to reach FF's unit.

    Getting this wrong is not academic: compared raw, ex6_u55c reports 288 vs
    FF's 288 and looks perfectly faithful, when converted it is 1,728 vs 288 --
    a 6x gap, exactly its DRAM P:6 loop. The apparent match was a coincidence
    between two different denominators.

    Cross-check that validates both the parse and the unit, verified to hold on
    all 21 CONV experiments:

        FF WRegister W_W  ==  FF DRAM W_R * sa_q_fac

    i.e. FF models each PE's weight register as filled exactly ONCE per distinct
    weight delivered from DRAM, with zero temporal re-fetch. Any gap we measure
    against it is therefore pure codegen redundancy.

    The other four counters are DRAM/OutRegister totals with no spatial sharing,
    so they compare directly with no conversion.
    """
    ff_mops = getattr(mapping, 'ff_mops', None) or {}
    out: Dict[str, Any] = {
        'available': bool(ff_mops),
        'sa_q_fac': sa_q_fac,
        'levels': sorted(ff_mops),
        'predicted': {},
        'consistent': None,
    }
    if not ff_mops:
        return out

    for key, (lvl, fld) in _COUNTER_TO_FF.items():
        # A missing level means the ARCHITECTURE lacks it (GlobalBuffer is
        # absent on alveo-u55c-conv); a bypassed operand is present as 0.
        val = ff_mops.get(lvl, {}).get(fld)
        if val is not None:
            out['predicted'][key] = val

    # Validation identity: a level's weight FILLS equal the weight READS of the
    # nearest ENCLOSING level that stores weights, times the Q-fanout (each
    # Q lane needs its own register copy).
    #
    # Must walk the hierarchy, NOT hardcode DRAM: once an on-chip buffer level
    # exists (BRAM on alveo-u55c-conv), weights flow DRAM -> BRAM -> WRegister
    # and the feeding level is BRAM. Measured on ex6_u55c under the BRAM-bearing
    # architecture: BRAM.W_R 96 * 6 = 576 = WRegister.W_W, while DRAM.W_R 48 * 6
    # = 288 -- the old DRAM-based identity is simply wrong there. It survived on
    # ex12_u55c only because that mapping happens to give BRAM.W_R == DRAM.W_R.
    levels = list(getattr(mapping, 'spatial_levels', []) or [])
    wreg_w = ff_mops.get('WRegister', {}).get('W_W')
    feeder, feeder_w = None, None
    if 'WRegister' in levels:
        for lvl in reversed(levels[:levels.index('WRegister')]):
            w = ff_mops.get(lvl, {}).get('W_R')
            if w:                      # nonzero => this level actually stores weights
                feeder, feeder_w = lvl, w
                break
    if feeder_w is not None and wreg_w is not None:
        out['consistent'] = (feeder_w * sa_q_fac == wreg_w)
        out['feeder_level'] = feeder
    return out


def _ff_gap(measured: int, key: str, expected: Dict[str, Any]) -> "tuple[int, float] | None":
    """Return (ff_value, gap) for one counter, converting into FF's unit.

    Only `onchip_wt` needs conversion: multiply by sa_q_fac to turn fills of the
    shared `weight_tile` into per-PE register fills. See _ff_expectations.
    """
    ff = expected.get('ff') or {}
    ref = (ff.get('predicted') or {}).get(key)
    if not ref:
        return None
    if key == 'onchip_wt':
        measured = measured * int(ff.get('sa_q_fac') or 1)
    return ref, measured / ref


# =========================
# MOP counter injection
# =========================

def _inject_mop_counters(sa_c: str) -> str:
    """Post-process SA C string to add 4 runtime MOP counters and a printf.

    Injections:
    1. #include <stdio.h> before #define DTYPE
    2. Four static long long globals before void top_level(
    3. ++__wt_read_count before switch(weight_port_index)  [Phase 1 / gb_weight preload]
    4. ++__mac_count after accumulator[...] += product[...]  [Phase 2b]
    5. ++__out_write_count before each dram_output_p{i}[...] = ...  [writeback]
    6. ++__in_read_count before switch(input_port_index)  [Phase 2a / gb_input preload]
    7. printf("[mop_counters] ...") before the final closing }

    Callable replacements are used for all re.sub calls so that the regex
    engine never processes backslash sequences in the replacement text
    (which would corrupt C escape sequences such as the literal backslash-n
    inside the printf format string).
    """
    text = sa_c

    # 1. stdio.h
    text = text.replace('#define DTYPE float',
                        '#include <stdio.h>\n#define DTYPE float', 1)

    # 2. Global counters before void top_level(
    counters = (
        'static long long __mac_count = 0;\n'
        'static long long __wt_read_count = 0;\n'
        'static long long __out_write_count = 0;\n'
        'static long long __in_read_count = 0;\n'
        'static long long __onchip_wt_count = 0;\n'
        'static long long __onchip_in_count = 0;\n'
    )
    text = text.replace('void top_level(', counters + 'void top_level(', 1)

    # 3. Weight read counter — before switch(weight_port_index) in Phase 1
    def _add_wt(m):
        ind = m.group(1)
        return ind + '++__wt_read_count;\n' + ind + m.group(2)

    text = re.sub(r'([ \t]+)(switch\(weight_port_index\))', _add_wt, text)

    # 3b. ON-CHIP weight fill counter — the Phase-1 `gb_weight -> weight_tile`
    # read. This is the one that exposes the P/Q re-fetch redundancy; the AXI
    # counter above cannot see it. Anchoring on `weight_tile ... = gb_weight`
    # is deliberate and load-bearing:
    #   - it excludes the file-scope `static DTYPE gb_weight[...]` declaration
    #     (injecting a statement there would be a compile error, surfacing as
    #     the confusing "instrumented compile FAILED"),
    #   - and it excludes the AXI preload's
    #     `case i: gb_weight[...] = dram_weight_pN[...]` lines, which would
    #     double-count against __wt_read_count.
    # LHS brackets use `*` not `+`: the emitter permits an unsubscripted
    # `weight_tile` if every SA dim lands on Q.
    # ---- 6th counter: on-chip gb_input -> compute reads (Phase 2a) ----
    # Mirrors the weight counter. The input index depends on C, P, Q and S but
    # NEVER on M (emit_kernel.py:285), while the read sits inside the fully
    # unrolled M lane loop -- so each distinct input is re-read once per M lane.
    # This is the exact symmetric twin of the weight-preload defect: the
    # generator already excludes Q from `weight_tile` because weights are
    # Q-independent, but has no `input_tile` excluding M.
    #
    # Anchored on the `DTYPE input_value = gb_input[...]` statement, which only
    # the SA compute body emits. Deliberately NOT matching the AXI fill
    # (`gb_input[_gc][_gr][_gw] = ...`, counted by __in_read_count) nor the
    # file-scope `static DTYPE gb_input[...]` declaration.
    def _add_onchip_in(m):
        ind = m.group(1)
        return ind + '++__onchip_in_count;\n' + ind + m.group(2)

    # Anchored on the Phase-1b preload statement `input_tile[...] = gb_input[...]`,
    # exactly mirroring the weight anchor. Must NOT match the AXI fill
    # (`gb_input[_gc][_gr][_gw] = ...`, counted by __in_read_count) nor the
    # file-scope `static DTYPE gb_input[...]` declaration. LHS uses * not + so an
    # unsubscripted input_tile would still match.
    text = re.sub(
        r'([ \t]+)(input_tile(?:\[[^\]]*\])* = \w+_input(?:\[[^\]]*\])+;)',
        _add_onchip_in, text,
    )

    def _add_onchip_wt(m):
        ind = m.group(1)
        return ind + '++__onchip_wt_count;\n' + ind + m.group(2)

    text = re.sub(
        r'([ \t]+)(weight_tile(?:\[[^\]]*\])* = \w+_weight(?:\[[^\]]*\])+;)',
        _add_onchip_wt, text,
    )

    # 4. MAC counter — after accumulator[...] += product[...];
    def _add_mac(m):
        ind = m.group(1)
        return ind + m.group(2) + '\n' + ind + '++__mac_count;'

    text = re.sub(
        r'([ \t]+)(accumulator(?:\[[^\]]*\])+ \+= product(?:\[[^\]]*\])+;)',
        _add_mac, text,
    )

    # 5. Output write counter — before each dram_output_p{i}[...] = ...;
    def _add_out(m):
        ind = m.group(1)
        return ind + '++__out_write_count;\n' + ind + m.group(2)

    text = re.sub(r'([ \t]+)(dram_output_p\d+\[)', _add_out, text)

    # 6. Input read counter — before switch(input_port_index) [Phase 2a / gb_input preload]
    def _add_in(m):
        ind = m.group(1)
        return ind + '++__in_read_count;\n' + ind + m.group(2)

    text = re.sub(r'([ \t]+)(switch\(input_port_index\))', _add_in, text)

    # 7. Printf before the final closing } — rfind avoids regex backslash issues
    # The \\n in the format string is a literal backslash-n (C escape for newline).
    printf_stmt = (
        '    printf("[mop_counters] mac=%lld out=%lld wt=%lld in=%lld'
        ' onchip_wt=%lld onchip_in=%lld\\n",'
        ' __mac_count, __out_write_count, __wt_read_count, __in_read_count,'
        ' __onchip_wt_count, __onchip_in_count);'
    )
    last_brace = text.rfind('\n}')
    if last_brace != -1:
        text = text[:last_brace] + '\n' + printf_stmt + '\n}'

    return text


# =========================
# Runtime MOP check
# =========================

def _mop_runtime_check(out_dir: Path, name: str, sa_c: str,
                        expected: Dict[str, Any]) -> None:
    """Compile instrumented SA kernel with testbench, run, verify MOP counts.

    Compares actual (mac, out, wt) counters against expected values.
    Prints PASS with P-redundancy ratio on success; raises ValueError on mismatch.
    """
    instr_c = _inject_mop_counters(sa_c)
    tb = out_dir / "testbench_common.c"

    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        instr_src = Path(tmp) / "top_level_sa_instr.c"
        instr_exe = Path(tmp) / "cpu_sa_instr"
        instr_src.write_text(instr_c)

        r = subprocess.run(
            ["gcc", "-O0", "-o", str(instr_exe), str(instr_src), str(tb), "-lm"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"[mop_check] {name}: instrumented compile FAILED\n{r.stderr}"
            )

        r = subprocess.run([str(instr_exe)], capture_output=True, text=True)

        # Must match the new field too: the old regex is unanchored, so leaving
        # it would silently keep passing while ignoring onchip_wt entirely.
        m = re.search(
            r'\[mop_counters\] mac=(\d+) out=(\d+) wt=(\d+) in=(\d+)'
            r' onchip_wt=(\d+) onchip_in=(\d+)', r.stdout
        )
        if not m:
            raise RuntimeError(
                f"[mop_check] {name}: no [mop_counters] line in output\n"
                f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}"
            )

        actual_mac = int(m.group(1))
        actual_out = int(m.group(2))
        actual_wt  = int(m.group(3))
        actual_in  = int(m.group(4))
        actual_onchip_wt = int(m.group(5))
        actual_onchip_in = int(m.group(6))

        errors = []
        if actual_mac != expected['mac']:
            errors.append(f"mac: got {actual_mac}, expected {expected['mac']}")
        if actual_out != expected['out']:
            errors.append(f"out: got {actual_out}, expected {expected['out']}")
        if actual_wt != expected['wt_rtl']:
            errors.append(
                f"wt_rtl: got {actual_wt}, expected {expected['wt_rtl']}"
            )
        # in_rtl is NOT asserted against in_ideal any more. `in_ideal` assumes
        # every input is read exactly once, which only held while the generator
        # staged the WHOLE tensor on-chip. Now that the scratchpad is a tile
        # sized from the mapping, adjacent tiles share halo rows/columns that are
        # legitimately re-read (ex12_u55c: 286,720 vs in_ideal 215,296). FF
        # models the same effect -- it predicts 237,568, not 215,296 -- so the
        # meaningful comparison is the FF-fidelity gap below, not this constant.
        if actual_in != expected['in_rtl']:
            print(
                f"[mop_check] {name}: NOTE in_rtl={actual_in} vs in_ideal "
                f"{expected['in_rtl']} -- expected with tile reloading (halo re-reads)."
            )
        # onchip_wt is deliberately NOT a hard failure. `onchip_wt_rtl` is
        # derived from how the generator currently emits the loop nest
        # (mac // sa_q_fac), so asserting it would only pin the present
        # behaviour in place and would fail the moment the preload is hoisted
        # -- the very change we are working towards. The FF-fidelity gap below
        # is the meaningful number; this stays as a drift warning.
        if actual_onchip_wt != expected['onchip_wt_rtl']:
            print(
                f"[mop_check] {name}: NOTE onchip_wt={actual_onchip_wt} "
                f"differs from the current-codegen model "
                f"{expected['onchip_wt_rtl']} (mac // sa_q_fac) -- expected if "
                f"the Phase-1 preload was moved."
            )

        if errors:
            raise ValueError(f"[mop_check] {name}: FAIL -- " + ", ".join(errors))

        wt_gap = expected['wt_rtl'] / expected['wt_ideal']
        in_gap = expected['in_rtl'] / expected['in_ideal']
        onchip_gap = actual_onchip_wt / expected['wt_ideal']
        print(
            f"[mop_check] {name} sa: PASS  "
            f"(mac={actual_mac}, out={actual_out}, "
            f"wt_rtl={actual_wt} vs ideal={expected['wt_ideal']} [{wt_gap:.1f}x wt-gap], "
            f"in_rtl={actual_in} vs ideal={expected['in_ideal']} [{in_gap:.1f}x in-gap])"
        )
        print(
            f"  on-chip:  weight_tile fills={actual_onchip_wt} "
            f"vs ideal={expected['wt_ideal']} "
            f"[{onchip_gap:.0f}x on-chip wt-gap]"
            + ("  <-- Phase-1 preload is inside the P/Q loops"
               if onchip_gap > 1.5 else "")
        )

        _report_ff_fidelity(
            name,
            {'mac': actual_mac, 'out': actual_out, 'wt_rtl': actual_wt,
             'in_rtl': actual_in, 'onchip_wt': actual_onchip_wt,
             'onchip_in': actual_onchip_in},
            expected,
        )


def _report_ff_fidelity(name: str, measured: Dict[str, int],
                        expected: Dict[str, Any]) -> None:
    """Print how faithfully the generated C realises the mapping FactorFlow chose.

    `gap = measured / FF_predicted`, each counter converted into FF's unit first
    (see _ff_expectations). 1.00x means the generated kernel moves exactly the
    data FF's model says the mapping requires.

    This never raises. Per the approved plan the gap is a reported number, not a
    gate: some mappings cannot be made exact within the on-chip register budget,
    and blocking on them would stop the pipeline generating anything at all.
    """
    ff = expected.get('ff') or {}
    if not ff.get('available'):
        print(f"  ff-fidelity: SKIP ({name}: no MOP table in FF_output.txt)")
        return
    if ff.get('consistent') is False:
        # FF WRegister W_W should equal DRAM W_R * sa_q_fac on every mapping.
        # If it does not, our unit conversion is not valid for this mapping and
        # any gap printed from it would be meaningless.
        print(f"  ff-fidelity: SKIP ({name}: FF W_W != DRAM W_R * sa_q_fac, "
              f"unit conversion unverified)")
        return

    rows = []
    for key in ('mac', 'out', 'wt_rtl', 'in_rtl', 'onchip_wt', 'onchip_in'):
        if key not in measured:
            continue
        got = _ff_gap(measured[key], key, expected)
        if got is None:
            continue
        ref, gap = got
        lvl, fld = _COUNTER_TO_FF[key]
        rows.append((key, f"{lvl}.{fld}", measured[key], ref, gap))

    if not rows:
        print(f"  ff-fidelity: SKIP ({name}: no comparable FF fields)")
        return

    # A gap > 1 means the kernel moves MORE data than the mapping calls for --
    # codegen redundancy, the defect we are hunting. A gap < 1 means it moves
    # LESS: the generated code is better than FF's model (e.g. it stages a
    # tensor on-chip once where FF models a re-read). Both are divergences from
    # the mapping and both are worth seeing, but only the first is a bug.
    worst = max(r[4] for r in rows)
    best = min(r[4] for r in rows)
    if worst <= 1.001 and best >= 0.999:
        verdict = "EXACT"
    elif worst <= 1.001:
        verdict = f"{1/best:.0f}x BETTER-THAN-FF (no redundancy)"
    else:
        verdict = f"{worst:.0f}x WORST-GAP"
    print(f"  ff-fidelity [{name}]: {verdict}   (gap = measured / FF, in FF's units)")
    for key, field, meas, ref, gap in rows:
        if gap > 1.001:
            flag = "  <-- MORE than mapping" if gap >= 2 else "  <- more than mapping"
        elif gap < 0.999:
            flag = "  (better than FF's model)"
        else:
            flag = ""
        note = ""
        if key == 'onchip_wt':
            note = f"  [x sa_q_fac={ff.get('sa_q_fac')} to reach FF's per-PE unit]"
        print(f"    {key:<11s} {field:<18s} measured={meas:<14,d} "
              f"FF={ref:<14,d} gap={gap:>8.2f}x{flag}{note}")


# =========================
# Structure check
# =========================

def _verify_sa_structure(spec: SADimSpec, sa_text: str, name: str, extra_specs=None,
                          mapping: Optional[MappingInfo] = None,
                          expected: Optional[Dict[str, Any]] = None) -> None:
    """Verify generated SA C text matches the mapping's PE structure.

    Checks:
    1. DTYPE acc line exists and bracket product == spec.N_PE
    2. DTYPE product line has same bracket shape as acc
    3. 'reduction' appears in text OR spec.N_red == 1

    Optional info printed when mapping/expected are provided.
    """
    acc_match = re.search(r'DTYPE\s+accumulator(\[\d+\])+', sa_text)
    p_match   = re.search(r'DTYPE\s+product(\[\d+\])+',   sa_text)

    if not acc_match:
        raise ValueError(
            f"[verify_sa] {name}: 'DTYPE accumulator[...]' not found in generated SA code"
        )

    acc_nums  = [int(x) for x in re.findall(r'\[(\d+)\]', acc_match.group(0))]
    code_N_PE = math.prod(acc_nums)

    # The accumulator carries one extra leading dimension per output loop that
    # FactorFlow places INSIDE the innermost reduction run: each such iteration
    # produces a distinct output, but all of them must survive the reduction
    # loops enclosing them. ex12_u55c: OutRegister M:2 inside WRegister C:4,R:3,
    # so the shape product is 2 x N_PE, not N_PE.
    acc_extra = math.prod(sp[1] for sp in (extra_specs or [])) or 1
    expected_prod = spec.N_PE * acc_extra

    if code_N_PE != expected_prod:
        raise ValueError(
            f"[verify_sa] {name}: accumulator shape product={code_N_PE} != expected "
            f"{expected_prod} (N_PE {spec.N_PE} x acc_extra {acc_extra}) "
            f"(accumulator brackets: {acc_nums}, spec.all_dims={spec.all_dims})"
        )

    if not p_match:
        raise ValueError(
            f"[verify_sa] {name}: 'DTYPE product[...]' not found in generated SA code"
        )

    p_nums = [int(x) for x in re.findall(r'\[(\d+)\]', p_match.group(0))]
    # `product` is a per-iteration temporary living entirely inside the innermost
    # loop, so it carries only the SA lane dims -- never the accumulator's extra
    # leading dims (which exist to survive the enclosing reduction loops).
    # Compare against the accumulator with that prefix stripped.
    acc_sa_nums = acc_nums[len(extra_specs or []):]
    if p_nums != acc_sa_nums:
        raise ValueError(
            f"[verify_sa] {name}: product shape {p_nums} != accumulator SA dims {acc_sa_nums} "
            f"(accumulator {acc_nums}, {len(extra_specs or [])} extra leading dims)"
        )

    if spec.N_red > 1 and 'reduction' not in sa_text:
        raise ValueError(
            f"[verify_sa] {name}: N_red={spec.N_red} > 1 but no 'reduction' comment in SA code"
        )

    print(f"[struct_check] {name} sa: PASS  "
          f"({spec.N_PE}-PE, N_red={spec.N_red} x N_out={spec.N_out})")

    if mapping is not None:
        tiling_summary = _tiling_completeness_check(mapping, name)
        print(f"  tiling:   {tiling_summary}")

    if expected is not None:
        wt_gap = expected['wt_rtl'] / expected['wt_ideal']
        in_gap = expected['in_rtl'] / expected['in_ideal']
        print(
            f"  expected: MACs={expected['mac']}  out={expected['out']}  "
            f"wt_rtl={expected['wt_rtl']}  wt_ideal={expected['wt_ideal']}  "
            f"in_rtl={expected['in_rtl']}  in_ideal={expected['in_ideal']}  "
            f"({wt_gap:.1f}x wt-gap  {in_gap:.1f}x in-gap)"
        )
        onchip_gap = expected['onchip_wt_rtl'] / expected['wt_ideal']
        print(
            f"  on-chip:  weight_tile fills={expected['onchip_wt_rtl']}  "
            f"({onchip_gap:.0f}x vs wt_ideal)"
        )


# =========================
# CPU golden check
# =========================

def _cpu_golden_check(out_dir: Path, name: str) -> None:
    tb = out_dir / "testbench_common.c"
    for variant in ("seq", "sa"):
        src = out_dir / f"top_level_{variant}.c"
        exe = out_dir / f"cpu_{variant}"
        r = subprocess.run(
            ["gcc", "-O2", "-o", str(exe), str(src), str(tb), "-lm"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"[cpu_check] {name} {variant}: compile FAILED\n{r.stderr}"
            )
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        ok = "SUCCESS" in r.stdout
        print(f"[cpu_check] {name} {variant}: {'PASS' if ok else 'FAIL'}")
        if not ok:
            raise RuntimeError(
                f"[cpu_check] {name} {variant}: golden mismatch\n{r.stdout}"
            )
