# Closing the FactorFlow chapter: a mapping that is feasible by construction

**Goal.** One entry point that takes `(workload, precision, device)` and returns a mapping which is
(a) **implementable** by our codegen, (b) **buildable and routable** on the U55C, and (c) **priced by
a latency model that matches the board**. Any mapping FF returns must satisfy (a) and (b) *by
construction* — not by a human remembering to run a gate afterwards.

Written 2026-10-10 after auditing both resource models. Status quo and evidence first, because every
number below is either measured on a routed design or explicitly flagged as not.

---

## 1. Where FactorFlow stands today (audited, not assumed)

**FF's hardware model has no notion of silicon.** Its level types carry:

| level | fields |
|---|---|
| `MemLevel` | `size`, `read/write_bandwidth`, `value_access_energy`, `factors_constraints`, `bypasses` — all in **operands** |
| `FanoutLevel` | `mesh` (lanes), `dims`, `pe_to_pe` |
| `ComputeLevel` | `mesh`, `compute_energy`, `cycles` |

No DSP, no LUT, no RAMB36, no URAM, no wire. `levels.py:940` enforces exactly one physical rule:
`factors.fullProduct() <= mesh`.

**A resource model does exist** — `FactorFlow/resource_model.py` (added 2026-09-26, commits
`db39d62`, `912b952`): device budgets, a `pe_to_pe`-dependent interconnect cost, `estimate()`,
`feasibility_penalty()`, and a mesh-fill model. It is reached from `model.py:180`. It does not close
the question, for five separate reasons:

1. **It is off.** `Settings.RESOURCE_FEASIBILITY_IN_WART = False` by default.
2. **It is soft, and silent.** It multiplies `Wart` by `1/worst**4` rather than rejecting, and the
   call site is `try: ... except Exception: pass`. A cost model that can vanish without a message is
   worse than no cost model, because the search still reports success.
3. **Its calibration is stale by four design generations.** Measured against the routed 192-PE
   design (`systolic_m16db`, kernel figures, platform excluded):

   | resource | `resource_model.py` | `feasibility.py` (ours) | **measured** | FF's error |
   |---|---|---|---|---|
   | LUT | 132,672 | 268,882 | **262,870** | **0.50x — under** |
   | DSP | 384 | 978 | **840** | **0.46x — under** |
   | FF (registers) | 93,312 | not modelled | **321,160** | **0.29x — under** |
   | BRAM tiles | 0 | 254 | **326** | **0 — not modelled** |

   Its LUT headroom is 60% of the device where our measured routability line is **30%**. Net effect:
   **`resource_model.py` would authorise 1,131 PEs; measurement authorises 196.** Even switched on,
   it is 5.8x optimistic — it would have passed the 4,096-lane design's successor without complaint.
4. **It is blind to on-chip memory.** `model.py` calls `estimate(arch)` with `on_chip_operands = 0`,
   so BRAM is always 0; and where it does convert, it uses 1,024 fp32 words per RAMB36 against the
   correct 1,152 (`36*1024/32`), which `feasibility.py` already has right.
5. **The mesh is an input, not a search variable.** No mapper writes `.mesh`; `spatialUtilization`
   *rewards* filling whatever mesh it is handed. So the only thing choosing 12x16 today is
   `gen_ff_arch.py` — **outside** FF, before it runs.

**The root problem is not any one of those. It is that two models of the same device exist**
(`src/codegen/feasibility.py` and `FactorFlow/resource_model.py`), they disagree by 2-3x on every
resource, and the one FF consults is the one with less evidence behind it.

---

## 2. Everything we know that belongs in the model

### Device and platform
| | value | provenance |
|---|---|---|
| device | 1,303,680 LUT, 2,607,360 FF, 9,024 DSP, 2,016 BRAM, 960 URAM | Vivado platform report, `xcu55c-fsvh2892-2L-e` |
| Vitis shell | 107,889 LUT, 136,116 FF | "fixed" column of in-shell routed reports |
| routable LUT fraction | **0.30** | ≤17% routed, ≥35% failed (4x4, 8x8 pass; 16x16 failed after 32 h; broadcast refused at 41.6% on *wires*, 86.85% vertical) |
| achieved clock | 107.5-111.1 MHz across 7 builds | board; **not predictable** — +86 BRAM cost 3% (#128) |

### Per-PE cost by precision
| precision | LUT/PE | DSP/PE | provenance |
|---|---|---|---|
| fp32 | 950 (lone PE), **1,193 in-mesh** | **4** OOC, **4.38 in-mesh** | synthesised OOC; in-mesh from the routed 192-PE design |
| int8 | 120 | 1 | **INFERRED** from the DSP48E2 27x18 width; AMD packs 2 int8 MACs/DSP, so 1 is likely 2x conservative |
| fp16 | 300 | 1 | **INFERRED** |

The gate refuses `int8`/`fp16` unless `--allow-unmeasured`. **Keep that refusal.**

### Ground truth: designs that actually routed
| PEs | kernel LUT | DSP | BRAM | FF | clock | note |
|---|---|---|---|---|---|---|
| 96 (12x8) | 182,813 | 433 | 0 | — | 104.6 | `systolic_nb_fix`, bit-exact 10-02 |
| **192 (12x16)** | **262,870** | **840** | **326** | **321,160** | **111.1** | `systolic_m16db`, bit-exact, 100.6x |

`MEASURED_ROUTED` currently holds only the first row, so `extrapolation_note(192)` still fires on
every build we actually ship.

### Structural constraints our codegen imposes (not FF's)
- **rows must divide `C*R*S`**, **cols must divide `M`** — violating it made the drain write only
  channels 0..39 (#75). Enforced today in `HACC/gen_run_config.py`, i.e. three layers away from the
  search that could satisfy it for free.
- a level's bandwidth is capped by its size: `tiles*2` words/cycle, `tiles = size/1,152`
  (`check_level_consistency`). The shipped `arch_alveo_u55c_conv` declared 16x more than its own
  size could deliver (#68).
- `physical_ports` is fixed and must not be reduced.

### On-chip memory that physically exists and is declared nowhere
The drain holds `16 cols x 2 buffers x 3,136 words = 100,352 fp32 words` in BRAM
(`(* ram_style = "block" *)`, `sdrain.v`), 326 tiles measured. Our arch files are named `*_nobram*`
and declare **no** on-chip `MemLevel` — true on 2026-10-02, false since the double-buffered drain
(#120). URAM: 0 used, 960 available, modelled by nobody.

### What the board actually costs, which FF does not model at all
```
measured (8 board points, m16db, corrected timer):
    cycles = 55,964 + 180.5*n_pass + 1.1159*work          (work = MACs/N_PE)
FF's prediction for the same mapping:
    temporal_iterations = MACs/N_PE = 602,112             (fetch and drain priced at ZERO)
measured: 762,557  ->  FF is 1.27x optimistic
```
The 55,964 intercept still contains XRT launch/wait time (#128), so it must not be allowed to drive
mapping choices until the hardware cycle counter exists.

---

## 3. Design principles for the fix

1. **One resource model, ours.** `src/codegen/feasibility.py` is calibrated, versioned with its
   evidence, and has a provenance flag per constant. FF must *import* it, not duplicate it.
2. **Feasibility is a constraint, not a score.** An unbuildable mapping must be **unreachable**, not
   merely unattractive. A quartic penalty still returns one as "best" if nothing feasible scores
   higher, and nothing in the output says so.
3. **The mesh is a search variable.** "Workload in, feasible mapping out" is impossible while a
   human picks `--rows 12 --cols 16` first.
4. **Three gates, three owners, named separately** — resource ("can silicon hold it"), structural
   ("can our codegen emit it"), latency ("how fast will it be"). Conflating them is how a mapping
   that was arithmetically valid wrote 40 of 64 output channels.
5. **Every constant declares `measured | inferred | extrapolated`**, and the gate refuses to act on
   anything but `measured` unless explicitly overridden. This already exists for precision; extend
   it to the whole model.
6. **Never swallow the cost model.** Replace `except Exception: pass` with a hard failure.

---

## 4. Work items, ordered, each independently testable

**STATUS 2026-10-10 17:xx — W1, W2, W4, W6, W7, W8 DONE and committed; W3 done and it
turned out to be free; W5 done in closed form. See BOTTLENECK_LOG #129.**

| # | change | files | risk |
|---|---|---|---|
| **W1** [DONE `575b5c3`] | Make `FactorFlow/resource_model.py` a **thin adapter** over `codegen.feasibility`: delete `U55C`, `LUT_PER_PE_*`, `DSP_PER_FP32_MUL`, `FF_PER_PE_*`, `DEFAULT_HEADROOM`; import `DEVICE`, `PE_COST`, `CALIB`, `ROUTABLE_LUT_FRACTION`. Keep the `pe_to_pe` interconnect *shape*, which ours lacks. | `resource_model.py` | low, mechanical |
| **W2** [DONE `ab73b9a`] | Refit `CALIB` on the current generation; add the 192-PE `MEASURED_ROUTED` point; add **FF/registers** as a fourth gated resource (measured 1,672/PE, the model says 486). | `feasibility.py` | low |
| **W3** [DONE `d38100f` — and it changes nothing in the mapping] | Cost on-chip memory for real: pass `on_chip_operands = cols*2*n_pos (+ mirror if enabled)`, fix RAMB36 to 1,152 fp32 words, and fix the BRAM under-prediction (254 vs 326). Then either **declare the drain accumulator as a `MemLevel`** or record in the arch why it is deliberately hidden. | `feasibility.py`, `gen_ff_arch.py`, arch files | medium — changes what FF tiles |
| **W4** [DONE `575b5c3` — gate off fills 4,096 PEs, gate on fills 96] | Turn the penalty into a **hard constraint**: `Arch.feasible()` consulted in the mappers' candidate acceptance; soft penalty demoted to a tiebreaker; `RESOURCE_FEASIBILITY_IN_WART` defaults **True**; the `try/except` removed. | `model.py`, `mappers/*`, `settings.py` | medium — touches the search loop |
| **W5** [DONE `ab73b9a` — closed form, no FF run per candidate] | **Search the mesh.** Enumerate `(rows, cols)` with `rows \| C*R*S`, `cols \| M`, `rows*cols <= budget(precision)`; run FF per candidate; rank on the **board** model. Promote the free-mesh search already in `gen_ff_arch.py` (it independently picks 12x16) to the entry point. | new `codegen/plan.py` | medium |
| **W6** [DONE `ab73b9a`] | Add `board_latency(mapping)` = `55,964 + 180.5*n_pass + 1.1159*work`, flagged that the intercept is contaminated, and rank candidates on it instead of `Wart`. Keep `Wart`/EDP for energy questions only — `value_access_energy` is still a 65 nm SRAM placeholder, so **energy numbers are not trustworthy**. | `codegen/plan.py`, `model.py` | low |
| **W7** [DONE `ab73b9a` + mk_deploy.sh] | **One entry point:** `python -m codegen.plan --config config.json` prints the chosen mesh, the mapping, a resource verdict with provenance per line, the predicted board cycles, and writes `arch.py` + `FF_output.txt` + `provenance.json` that `mk_deploy.sh` consumes directly — replacing its hardcoded f-string (#127's remaining plumbing). | new + `mk_deploy.sh` | low |
| **W8** [DONE `ab73b9a` — 16 + 3 tests] | Tests that pin the whole chapter: (a) `arch_alveo_u55c_conv`'s 4,096 lanes **must be refused**; (b) for ex12/fp32 the planner **must** return 12x16/192 PEs and the shipped mapping; (c) resource prediction within 10% of every `MEASURED_ROUTED` point; (d) int8 refused without the override; (e) a level whose bandwidth exceeds its size refused; (f) `rows \| C*R*S` and `cols \| M` hold for every returned mapping. | `tests/test_ff_feasibility.py` | low |

**Order:** W1+W2 first (they make everything downstream honest and are nearly free), then W8(c,d,e)
to lock the calibration, then W4, then W5+W6+W7, then W3 last because it changes what FF tiles and
therefore can move the mapping.

---

## 5. What this will still not do — state it in the output, not in a comment

- **Routability stays statistical.** 0.30 is a line between ≤17% successes and ≥35% failures.
  `m16db` sits at 94.8% of that line and routed; the next design might not. The planner must print
  the margin, not a boolean.
- **The clock is not predictable.** 107.5-111.1 MHz observed, and +86 BRAM cost 3% (#128). So
  candidates can be ranked in **cycles**, never in ms.
- **The latency intercept is contaminated** by XRT launch/wait until the hardware cycle counter
  exists. Rank on the slope terms; report the intercept separately.
- **int8/fp16 remain inferred.** One OOC PE synthesis per precision removes that, and nothing else
  will.
- **Energy remains untrustworthy** (placeholder 65 nm SRAM access energies). Rank on latency only.

---

## 6. Definition of done

`python -m codegen.plan --config tests/.../ex12/config.json` returns 12x16, 192 PEs and the shipped
mapping; the same command on a 4,096-lane request refuses with a named resource and a number; every
constant in the verdict carries its provenance; `mk_deploy.sh` consumes the planner's output instead
of an f-string; and `tests/test_ff_feasibility.py` fails if any of that regresses.

At that point "FF proposes a feasible mapping" is a property of the toolchain, enforced on every run,
rather than a fact that happened to be true once for one mesh on 2026-10-10.


---

## Outcome (2026-10-10)

Done, and recorded in BOTTLENECK_LOG #129:

- **W1** one resource model. `FactorFlow/resource_model.py` imports `codegen.feasibility`; its own
  copy had been 0.50x on LUT, 0.46x on DSP, 0.29x on registers and 0 on BRAM.
- **W2** refit on the two designs that routed; it now reproduces both exactly, and registers are
  gated for the first time (1,672/PE measured against FF's 486).
- **W3** the drain's accumulator is declared, and the experiment that justified doing it also showed
  it is **free**: same mesh, same spatial mapping, `C:16, P:56, Q:56` move one level down and fill
  the level to exactly its declared capacity.
- **W4** hard constraint, demonstrated on `arch_alveo_u55c_conv`: gate off the mapper fills 4,096
  PEs and reports success; gate on it fills 96 and names the binding resource.
- **W5/W6/W7** `codegen.plan` ranks meshes in closed form on the board model, refuses to let a
  predicted gain inside the model's own 13.4% error displace the measured shape, and `mk_deploy.sh`
  gates before writing and records the prediction in `provenance.json`.
- **W8** 19 tests.

**One item on the "what this will still not do" list moved.** The fixed term is no longer suspected
XRT overhead: measured directly, the per-invocation floor is ~10,000 cycles (~90 us), so the
55,964-cycle intercept is curvature from the missing `n_mb` term, not launch cost. `plan.py` carries
the validity domain explicitly.

**Still open:** int8/fp16 inferred (one OOC PE synthesis each); the clock unpredictable; energy
untrustworthy; and every coefficient from one mesh — building the planner's runner-up, 3x64, is the
experiment that would calibrate the cols direction.
