# The study's analysis

One command builds every registered table and figure of `study/preregistration.md` (data sets B–E, Experiments 2–8
and 10) and `study/drift-job.md` (data set A, Experiments 1, 2 and 9) from the recorded runs:

```sh
uv run python study/analyze.py --out data/analysis/RUN            # registered sizes: 1 000 orderings, 2 000 resamples
uv run python study/analyze.py --out data/analysis/RUN --blind --orderings 20 --boot 20 --synthetic 0.002
uv run python study/analyze.py --out data/analysis/E --only 10 --main data/analysis/RUN/results.json   # E, once
```

`--blind` prints only counts and the sha256 of each file written; the REML fits catch statsmodels' warnings (they
print fitted numbers) and only count them, in every mode: the check that the code runs on the real pools
before it is frozen (tag `study/analysis-1`, before 14.12.2026). Until then nobody opens the output. `--only 3,4,drift`
runs part of it; Experiment 10 runs only when named (`--only 10 --main …`), once, after Experiments 2 and 3 are
committed; `--workers` sets the processes (default 2: the server has 3.8 GB). Inputs: `data/runs/study/` (the
dispatcher's copies), `data/runs/drift/` (`fetch-drift.sh`), `study/schedule.csv`, and each application's
`prices.yaml` in `../apps/`.

## Output

| File | Registered as |
|---|---|
| `tables/table9a_false_pass.csv` | Table 9a: false passes per rule and setting, with x/M over disjoint decisions and the boundary bin |
| `tables/table9a_sensitivity.csv` | The sensitivity analyses of "Simulator": independent rounds, resampled cases, version errors dropped (reported, never used to confirm) |
| `tables/exp3_detection.csv` | Fig. 3's points: block, pass, undecided per change and rule; which rule blocked; rounds and cost |
| `tables/table9b_pools.csv`, `tables/table9b_aa_b5.csv` | Table 9b, pool part: false blocks on the A/A pools at the full budget; the simulated user's and two calls' cells, one decision per A/A session at B = 5 (both descriptive) |
| `tables/exp3_bins.csv`, `tables/exp5_bins.csv` | Fig. 3's and Experiment 5's size bins: every change weighted equally, with the number of changes per cell |
| `tables/exp4_cost_rounds.csv` | Fig. 4's numbers: median and mean cost, rounds and time per decision, detection |
| `results.json` → `validation` | "Validation before use": on the runs of 03.11. and 15.11.2026, AgentiCI's verdict, round and capitals against the gate's own path (`validate.py`) |
| `results.json` → `exp3` | Experiment 3's verdict on AgentiCI's bound per setting (refuted / at its level / undetermined) |
| `results.json` → `exp4`, `figures/fig4_cost_detection.png` | Experiment 4: FS-n for n = 2..B, n*, the cost ratio with its bootstrap interval, the verdict |
| `tables/exp5_undecided.csv`, `results.json` → `exp5` | Experiment 5: undecided shares with L_team, the second budget, the error of the cost estimate, spending over the limit |
| `tables/exp6_burden.csv`, `tables/exp6_bins.csv`, `tables/exp6_boot.csv` | Experiment 6: AgentiCI and PH per change and size bin; PH's pass share minus AgentiCI's per bin with its bootstrap interval |
| `tables/exp7_sweep.csv`, `tables/exp7_retries.csv`, `results.json` → `exp7_chain` | Experiment 7; the chain's gap between (a) and (b) with a bootstrap over D's sessions |
| `results.json` → `exp8` | Experiment 8: every cell, shape and job scheme; the verdicts by its rule |
| `results.json` → `drift_dropped`, `drift_unpriced_records`, `unpriced_records` | Dropped drift pairs and jobs with their start times and reasons; records whose model has no price |
| `results.json` → `drift` | Experiment 1 (Q1 ρ_D and the decision, design effect, REML variance split, Q2, Q3), Experiment 2 (Q4 same job and apart, validity window), Experiment 9 |
| `figures/fig3_detection.png`, `fig5_series_*.png`, `fig6_gap.png` | Figs. 3, 5b, 6 |
| `tables/exp10_*.csv`, `results.json` → `exp10` | Experiment 10 on E with B's parameters (once, after 2 and 3 on A–D are committed): verdicts and replicated / contradicted / not replicated |
| `MANIFEST.txt` | sha256 of every file |

## Modules

| Module | What |
|---|---|
| `pools.py` | sessions B–E from `meta.json` and `schedule.csv`; rounds after the registered exclusions; cost at the application's prices; true effects |
| `rules.py` | AgentiCI (the gate's `mean.capitals`/`mean.first`, `criterion.whole_runs`, `gate.plan`), RC, PH, FS-n; single run, fixed n, stored baseline, McNemar, confidence bound |
| `simulate.py` | orderings (seed 20261214 + the change's position, `pools.ORDER`), independent rounds, disjoint decisions, the bootstrap resample |
| `experiments.py` | settings and parameters (K_pass, B, L_pair, L_team, τ, S̄_release), Experiments 2 (pools), 3–7, 10 |
| `drift.py` | data set A: Experiments 1, 2 (Q4) and 9 |
| `synthetic.py` | Experiment 8 |
| `stats.py` | Clopper–Pearson, Wilson, percentile intervals |
| `validate.py` | validation before use on the runs of 03.11. and 15.11.2026 |

## Choices made in the code (not in the plan)

- **The gate's functions.** `mean.py` is unchanged since the freeze tag `v0.1.0-dev.22`; in `criterion.py` only
  `floor`, `weak`, `runs_to_block` and `first_block` changed since, not `whole_runs`. The package's functions are therefore
  the freeze tag's. `test_rules.py` checks AgentiCI's loop against the gate's own (`pr.buy` with `gate.main`) on recorded
  answers: verdict and rounds equal.
- **As the gate decides.** Before K_c the verdict is inconclusive; from K_c on, the rule on the mean decides at the first
  look from run 2 at which a side crossed (`mean.decide`, `min_runs=2`), and the checks, read once on rounds 1..K_c, block
  whatever the mean did.
- **The time model** of "Definitions" gives every decision a time: per session it uses, the session's wall time × rounds
  used from it / 5.
- **The rule on checks in canonical order.** The test splits whole runs, so its verdict does not depend on which round is
  which; the rounds are passed in the order (session, repetition), which lets the verdict be cached per set of rounds; the cache is keyed by the rounds' results, since the chain and
  the sensitivity analyses reuse round names with other content.
  With more than 2 000 splits the gate's random splits (seed 0) are drawn over positions, and the canonical order fixes
  them too.
- **Experiment 8's rule on checks** is vectorised for complete runs; `test_synthetic.py` checks it against
  `criterion.whole_runs` on random sets.
- **c̄_release** of support alone, receipts with one call and telecom comes from the drift job's unchanged pairs up to
  30.11.2026, of the simulated user and receipts with two calls from their first A/A session; `results.json` →
  `checks.L_team_vs_F` sets L_team beside the values F's commits used.
- **Experiment 5's second budget** continues the same sequence with twice the money limit and B more rounds (a re-run
  of the job, `pr.resume`).
- **Bootstraps.** Experiment 4's cost ratio (and quality gap), Experiment 6's difference per size bin and Experiment 7's
  chain gap are bootstrapped as "Intervals" says; the sweep and the retries are reported as point estimates over the
  orderings, with the number of changes each rests on.
- **Experiment 8's effects** are found by bisection on the expected scores (Gauss–Hermite, 60 nodes, for `all`; closed
  form for `mean`); `test_synthetic.py` checks that each shape hits μ.
- **Classes and size bins** read one size per change, `-100 × Δ` rounded to 9 digits, so a break of exactly 5 points
  is worse than δ and falls in the boundary bin.
- **A job's start:** its earliest record over all its pairs. Its UTC date is the day in every question, and its hour
  the time of day in Q1's variance split and in Q3 (night: 18:00 to 06:00 UTC). The jobs start 7 to 9 hours after their cron slot
  (`../deviations.md`, 30.11.), so clock time and slot differ.
- **Q3's night against afternoon:** a date is paired only when it has exactly one job of each class; the other dates
  are reported (`unpaired_dates`), never overwritten.
- **Q3's jumps:** with MAD = 0 the mean absolute deviation takes its place in 3 × 1.4826 × MAD.
- **The chain (Experiment 7)** evaluates (a) and (b) on the same draw per ordering, so (b) never merges a later
  version than (a); it reports the true effect of the last merged version against V0 and the share over δ.
- **Records whose model has no price** count $0 and are reported (`results.json` → `unpriced_records`).
- **REML** (Q1's variance split) uses statsmodels' MixedLM with variance components; a fit that fails is reported, not
  hidden.
