# M: the clock-aware density model (E26 SPEC §7)

**Status: unsealed.** Built in PLAN Task 7. The seal is a later step that needs the user's approval. It comes before
E26's first measured rung, and the form below may still change before it. The values in this file are what the code
gives on E24's data today.

M predicts **N\***, the N at which the predicted worst-group p95 slowdown crosses 1.25 (SPEC §4.1). It predicts it
per cell and arm at shipped clocks, from planned inputs only. It is fitted on E24's rungs and scored prospectively on
E26 (§7, and the anti-goals in §2).

## Form

```
active(N) = min(48, a · busy(N) + b · calls(N))              occupancy, cells A, B, C
f(N)      = f1 − c · active(N) − d · calls(N)                 clock, cells A, B, C (shipped clocks)
p95(N)    = f(1)/f(N) · (1 + g0 + s · max(0, active(N)/48 − knee))   sharing, cell A′ (clock ratio 1)
```

- `busy(N)` and `calls(N)` are the planned busy cores and calls per second (below).
- On a pinned host, f(1)/f(N) = 1.
- **N\*** is found by bisection between the ladder's ends. If nothing crosses inside the ladder, N\* is censored
  (`>=top`, or `<bottom`) and not extrapolated.
- **The range** is the rung at or below min(N\*, N_mem) and the next rung up. At the top it is the top rung alone.
  Below the first rung it is the first two rungs, with `below_ladder` set.
- **The label:**
  - `memory_host` if N_mem comes before N\* on the ladder;
  - else `cpu` if the predicted core occupancy at the first failing rung is at least 0.80 (E24's `cpu` label);
  - else `none`;
  - `None` when no rung on the ladder is predicted to fail.

This is the brief's minimum form. Candidate changes for the user to rule on at the seal are listed under
[Weaknesses](#weaknesses-and-candidate-changes-before-the-seal).

## Inputs: planned only

`predict(params, point, arm, ladder, host, *, planned=None, mem_per_session=None)` takes:

- the fitted coefficients;
- the point, the arm and the ladder;
- the host: cores, MemTotal, pin, SMT, and optionally a warm-up and seeds;
- the planned-input cache;
- E24's sealed constants (`analysis/density-model/resource-params.json`: lifecycle CPU, reserve, floor, standby).

It never takes or opens a rung's measured counters. `test_predict_uses_planned_inputs_only` checks this in two ways:
it asserts the signature, and it watches every file `predict` opens (`clock_points.csv` and E24's `runs/` must not
appear). The test was mutation-checked: when `predict` was made to read `clock_points.csv`, it failed.

**Planned busy cores and calls/s** (`planned.py`, cache `planned_inputs.json`):

- Per-session figures from the driver's plan are multiplied by N. This is the same per-session assumption E24's
  resource model makes (`analysis/density-model/README.md`, "The resource model").
- Busy cores = the work share + the arm's lifecycle CPU (0.031 core-s) × the calls that pay it:
  - every call for sbx;
  - cold restarts for lease;
  - none for resident and the `host` arm.
- The figures come from the repo-root replica `analysis/density-model/schedule/` (`population.evaluate` over
  `schedule`, and `schedule -plan`), through what E24 already ran and committed:

| point | source | coverage |
|---|---|---|
| `default` | `analysis/density-model/out/planning/warmup.json` | N = 128 probe, seeds 1–3, warm-ups 1200, 3600, 7200 s |
| `lowduty` | E24 `predictions.json` model block, cell C. `48 / N_cpu` gives cores per session: resident's is the work share; sbx's minus resident's, ÷ 0.031, gives calls/s; lease's the same way gives cold restarts | N = 256, seed 1, 3600 s |
| `default`, lease cold restarts | the same, cell A | N = 256, seed 1, 1200 s |
| `pin2700`, `lowduty-pin2700` | `same_as` their base point. The pinned library's per-class CPU share is within 1.7% of the shipped library's, and the plan fills a call's work time | approximation |
| `midduty` (D) | none yet | bring-up step |

A lookup falls back in this order:

1. a missing seed takes the mean of that warm-up's seeds;
2. a warm-up between two recorded ones is interpolated linearly (E24's `-repeat` rungs ran at 2400 s);
3. a warm-up past the recorded range takes the nearest one.

Every prediction lists how its planned figures were found (`planned_how`).

**Bring-up step (real inputs, not run here: the corpora are not local).** These must be run before the seal, on a
host that has the corpora and the built `schedule` binary:

- `midduty`, which D needs;
- `pin2700` and `lowduty-pin2700`, with `library-pin2700.json`, to replace `same_as`;
- `lowduty` at seeds 1–3 and 7200 s.

```bash
(cd analysis/density-model/schedule && go build -o schedule .)
cd experiments/e26-clock-cells/analysis/clock-model
python3 -I planned.py replica --point midduty --corpus <midduty corpus.jsonl> --warmups 3600,7200 --seeds 1,2,3
python3 -I planned.py replica --point lowduty-pin2700 --corpus <lowduty corpus.jsonl> \
    --library ../../../e24-density-model/library/library-pin2700.json --warmups 3600,7200 --seeds 1,2,3
python3 -I fit.py && python3 -I predict.py
```

## Fit data

The fit data is `experiments/e26-clock-cells/analysis/e24-gap/clock_points.csv`, one row per E24 rung. Each rung's
warm-up comes from its committed `params.json`.

- **Occupancy and clock:** cells A, B and C, 45 rows.
  - These include the 7 information rungs (resident N256–512-info and the two power-test rungs). They are measured
    at shipped clocks and extend the range to an occupancy of 0.95.
  - Active cores = (core_occ_lo + core_occ_hi) / 2 × 48.
  - The clock is fitted on each rung's measured active cores and measured calls/s. Calls/s is the wake-up proxy.
- **Sharing:** cell A′, 26 rows. The target is the worst-group p95 − 1 against the measured occupancy. The knee comes
  from a grid over the measured occupancies, refined by golden section.

**Fitted on E24** (`fit-params.json`):

| part | parameters | rows | residual |
|---|---|---|---|
| occupancy | a = 1.0603, b = −0.2987 | 45 | rmse 1.50 cores |
| clock | f1 = 3778 MHz, c = 12.36 MHz/core, d = 15.68 MHz per call/s | 45 | rmse 44 MHz |
| sharing | g0 = 0.1519, s = 3.844, knee = 0.7439 | 26 | rmse 0.065 |

f1 = 3778 MHz is against E24's measured N = 1 busy clock of 3763 MHz. The model uses its own f(1).

**The C-state check (not fitted).** E24 has turbostat residency on 7 rungs. This table gives the clock fit's residual
on each rung's measured inputs:

| rung | calls/s | C1 % | C1E % | C6 % | MHz measured | MHz fit | residual |
|---|---|---|---|---|---|---|---|
| A resident N256-info | 5.61 | 0.01 | 4.89 | 72.3 | 3419 | 3428 | −9 |
| A resident N320-info | 6.63 | 0.01 | 6.00 | 60.7 | 3268 | 3294 | −26 |
| A resident N384-info | 8.67 | 0.01 | 6.63 | 56.8 | 3221 | 3228 | −7 |
| A resident N448-info | 10.59 | 0.01 | 7.57 | 46.9 | 3192 | 3124 | +68 |
| A resident N512-info | 11.52 | 0.01 | 6.23 | 28.9 | 3132 | 3034 | +98 |
| B resident N256-pwr | 5.31 | 31.1 | – | 20.4 | 3400 | 3414 | −14 |
| C sbx N1024-pwr | 16.18 | 49.2 | – | 23.5 | 3427 | 3378 | +49 |

The proxy holds within 30 MHz up to N = 384. Above that the linear clock term under-predicts the clock, by 68 and
98 MHz. The power-test rungs' shallow-state shares (C1 31–49%) are not something calls/s can see. SPEC §12 says M's
clock term rests on this proxy, and that E26's own residency captures allow an M2 refit.

## The memory term

N_mem = (MemTotal − reserve − floor − standby depth × standby MiB) ÷ memory per session. This is E24 SPEC §10.2's
formula, with reserve 8192, floor 1536 and standby 2 × 20 MiB (`resource-params.json`).

Memory per session is E24's *measured* VM memory per session. The source is
`experiments/e24-density-model/results/RESULTS.md`, column "VM MiB per session" (summed session-VM memory ÷ N, the
window median). Every row with a valid VM mapping is used, and the median is taken per base point (`MEM_ROWS` in
`predict.py`):

| base point (E24 cells) | resident | sbx (summed, standbys included) | lease |
|---|---|---|---|
| lowduty (C) | 106 MiB (N768 s1, s2) | 20.15 MiB (4 rows) | 39.9 MiB (N512 s2, N768 s3) |
| default (A, B, A′) | 93.75 MiB (20 rows) | 21.0 MiB (15 rows) | 61.7 MiB (10 rows) |

- The `host` arm has no VM, so it has no N_mem.
- D's point has no measured figure, so it gets none. SPEC §7 asks for N_mem only for C′.

## In-sample predictions on E24 (information, not a score)

M is fitted on these cells, so they say only how well it fits. Measured values are from the gap analysis
(`../e24-gap/NOTE.md` §2 and §3): N_max at 1.25 on the per-seed reading, and the pooled crossing N\* with its call
bootstrap.

| cell | arm | M's N\* | M's range | M's label | E24 N_max | E24 pooled N\* (interval) |
|---|---|---|---|---|---|---|
| A | resident | 226 | [192, 256] | none | 192 | 242 (201 – >256) |
| A | sbx | 225 | [192, 256] | none | 192 | 230 (193–242) |
| A | lease | 226 | [192, 256] | none | 192 | 244 (220 – >256) |
| B | resident | 226 | [192, 256] | none | 256 | 274 (222–289) |
| C | resident | 702 | [512, 768] | none | 768 | 863 (<768 – 919) |
| C | sbx | 690 | [512, 768] | none | 768 | 837 (<768 – 937) |
| C | lease | 701 | [512, 768] | none | 512 (pooled 768) | 879 (744–921) |
| A′ | resident | 466 | [448, 512] | cpu | 448 | 483 (406–494) |
| A′ | sbx | 462 | [448, 512] | cpu | 448 | 470 (463–483) |
| A′ | lease | 466 | [448, 512] | cpu | 448 | 499 (480–512) |

Every E24 N_max falls in M's range. Against the pooled N\*, M is:

- 2–7% low in A;
- 17% low in B;
- 18–20% low in C;
- 2–7% low in A′.

M labels A′ `cpu` because it over-predicts A′'s occupancy (see Weaknesses). E24 labelled A′'s fails `none`.

## Current predictions for E26 (unsealed, `predictions-M.json`)

| cell | arm | N\* | N_mem | range | label |
|---|---|---|---|---|---|
| C′ | resident-inf | >=3072 | 1710 | [1536, 1792] | memory_host |
| C′ | sbx | 3011 | 8993 | [2560, 3072] | none |
| C′ | lease | >=3072 | 4542 | [3072, 3072] | None (no fail on the ladder) |
| D | all three | pending | | | needs `midduty`'s planned inputs (bring-up) |
| H | host | 226 | – | [224, 256] | none |

## Scored on, and not

- **Scored** (SPEC §7): in range or out, with signed ladder steps, and N\* against M's N\*.
  - **D**, the main score;
  - **C′**;
  - **H**, after its extension (the `host` arm: no lifecycle CPU, guest overhead zero) is sealed before H;
  - **X1's SMT-off rungs**, after the SMT-off extension (the sharing term at 48 logical CPUs) is sealed before X1.
    `predict` refuses `smt: false` until then;
  - **E28**, with E28's platform inputs sealed before its first rung. M and M2 (refitted on E24 + E26) are scored
    separately there.
- **Not scored:** T, X2-base and X1's SMT-on baselines. They repeat E24's conditions, so they are in-sample.

## Weaknesses and candidate changes before the seal

1. **b < 0.** The occupancy fit gives calls/s a negative weight. The cause is cell C, where measured active cores
   run below the planned work share (C N768: 9.1 measured against 12.3 planned). Because C has the high
   calls-to-work ratio, b absorbs the difference. The fit is not wrong for E24's two points, but it may not
   transfer to D's duty. Candidates:
   - b fixed at 0;
   - a per-point scale on the work share.
2. **The occupancy term does not transfer to the pin.**
   - On A′, M over-predicts active cores by 5–10 at N ≥ 320 (N448 s1: 39.4 against 32.2 measured). Part of this
     is the `same_as` planned figures; part is that loaded shipped-clock windows run hotter than the pin.
   - This makes A′'s predicted knee come early, and its label `cpu`. For C′ (pinned) it biases sbx's and lease's
     N\* low.
   - Candidate: fit the occupancy term on A′ too, with a pin term, once `pin2700`'s real planned inputs exist.
3. **The sharing intercept g0 = 0.152 is A′'s pooled flat level.** It sits above cell C's base (about 0.13), which
   is why C comes out low. The brief's consumer "E24's per-class N = 1 spread from the calibrations" is not a
   separate input here: g0 carries the base tail. Candidate: a per-arm base from each arm's N = 1 long-call p95
   (A′: resident 1.010, sbx 1.070, lease 1.056).
4. **The planned-input approximations listed above:**
   - pinned = base point;
   - lowduty from one seed;
   - interpolated 2400 s;
   - nearest for 7200 s.

   All are bring-up items.
5. **Unmodelled:**
   - the lease's real admission budget (`memory_budget`);
   - resident memory growth past the 3600 s at which E24's 106 MiB was measured. C′ runs resident at 7200 s, and
     SPEC §6.1 plans for 106–150 MiB, so resident's N_mem of 1710 may be high;
   - the sbx per-session figure already includes standbys, so subtracting the standby term again double-counts
     40 MiB.

## Run

```bash
cd experiments/e26-clock-cells/analysis/clock-model
python3 -I planned.py recorded           # planned_inputs.json from E24's committed planning
python3 -I fit.py --report /tmp/in-sample.json   # fit-params.json; in-sample rows and the C-state check
python3 -I predict.py                    # predictions-M.json (E26 cells, pending items, E24 in-sample)
python3 -m pytest -q .
```
