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

**Not built yet** (each waits on a decision of the author, so the freeze does not hide them): Experiment 2's F part
(the gate's verdicts on F's pull requests and the replayed rules) and F in Experiment 5's estimate error, since F's
pool was cut (`../../NEEDS-ME.md`, M-104); Experiment 8's January calibration and its confirmation, which as registered
would take years on this server and need a deviation (M-107). `exp5` covers A–E.

## Output

| File | Registered as |
|---|---|
| `tables/table9a_false_pass.csv` | Table 9a: false passes per rule and setting with the Monte Carlo SE, x/M over disjoint decisions and the boundary bin |
| `tables/table9a_sensitivity.csv` | The sensitivity analyses of "Simulator": independent rounds, resampled cases, version errors dropped (reported, never used to confirm) |
| `tables/exp3_detection.csv` | Fig. 3's points: block, pass, undecided per change and rule with their Monte Carlo SEs; which rule blocked; rounds and cost |
| `tables/table9b_pools.csv`, `tables/table9b_aa_b5.csv` | Table 9b, pool part: false blocks on the A/A pools at the full budget; the simulated user's and two calls' cells, one decision per A/A session at B = 5 (both descriptive) |
| `tables/exp3_bins.csv`, `tables/exp5_bins.csv` | Fig. 3's and Experiment 5's size bins: every change weighted equally, with the Monte Carlo SEs and the number of changes per cell |
| `tables/exp4_cost_rounds.csv` | Fig. 4's numbers: median and mean cost, rounds and time per decision, detection |
| `results.json` → `validation` | "Validation before use": on the runs of 03.11. and 15.11.2026, AgentiCI's verdict, round and capitals against the gate's own path (`validate.py`) |
| `results.json` → `exp3` | Experiment 3's verdict on AgentiCI's bound per setting (refuted / at its level / undetermined) |
| `results.json` → `exp4`, `figures/fig4_cost_detection.png` | Experiment 4: FS-n for n = 2..B, n*, the cost ratio with its bootstrap interval, the verdict |
| `tables/exp5_undecided.csv`, `results.json` → `exp5` | Experiment 5: undecided shares with L_team, the second budget, the error of the cost estimate, spending over the limit |
| `tables/exp6_burden.csv`, `tables/exp6_bins.csv`, `tables/exp6_boot.csv` | Experiment 6: AgentiCI and PH per change and size bin; PH's pass share minus AgentiCI's per bin with its bootstrap interval |
| `tables/exp7_sweep.csv`, `tables/exp7_retries.csv`, `results.json` → `exp7_chain` | Experiment 7 with Monte Carlo SEs and the number of changes per row; the chain's gap between (a) and (b) with a bootstrap over D's sessions |
| `results.json` → `exp8` | Experiment 8: every cell, shape and job scheme; the verdicts by its rule |
| `results.json` → `drift_dropped`, `drift_unpriced_records`, `unpriced_records` | Dropped drift pairs and jobs with their start times and reasons; records whose model has no price |
| `results.json` → `drift_jobs` | Per repository: jobs registered (84, 84, 12), jobs started, and the dates GitHub created the first and the last; after the series, registered minus started counts the slots GitHub never started |
| `results.json` → `study_skipped` | Study jobs the analysis could not read: a `run.json` without an artifact, or an unreadable `meta.json` |
| `results.json` → `changes` | Per pool: sessions, rounds, c̄_pair, the true effect with a 95 % interval over whole sessions (C's reference), version errors per side |
| `results.json` → `drift` | Experiment 1 (Q1 ρ_D and the decision, the cost of a stricter unit, design effect, REML variance split, Q2, Q3), Experiment 2 (Q4 same job and apart, validity window), Experiment 9, S05's effect over its drift-job runs beside B's |
| `figures/fig3_detection.png`, `fig5_series_*.png`, `fig6_gap.png` | Figs. 3, 5b, 6 |
| `tables/exp10_*.csv`, `results.json` → `exp10` | Experiment 10 on E with B's parameters (once, after 2 and 3 on A–D are committed): Experiment 3's verdicts and Experiment 2's (AgentiCI's false blocks on E's A/A pools at full budget, Wilson rule, against the main Q4 verdict), each replicated / contradicted / not replicated |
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
- **A side's start** is its earliest `timestamp − wall_s`, the start of its first case run; drift-job.md names the
  earliest `timestamp`, which is that case run's end, seconds to minutes later.
- **A job's start:** its earliest record over all its pairs. Its UTC date is the day in every question, and its hour
  the time of day in Q1's variance split and in Q3 (night: 18:00 to 06:00 UTC). GitHub starts the jobs hours after
  their cron slot (7 to 9 hours in late November, `../deviations.md`, 30.11.; later up to more than a day), so clock
  time and slot differ (M-109).
- **Q3's night against afternoon:** a date is paired only when it has exactly one job of each class; the other dates
  are reported (`unpaired_dates`), never overwritten.
- **Q3's jumps:** with MAD = 0 the mean absolute deviation takes its place in 3 × 1.4826 × MAD.
- **Q1's cost of a stricter unit** reads one pair (both versions, its rounds), the size of a decision's job; a drift
  job runs two pairs one after the other. Per decision: runs from two jobs cost 2 × a pair's money and minutes; the job as
  the unit costs K_pass × a pair's money and minutes, one pair per job.
- **Q4 and Table 9b at B = 5** stop every rule at 5 rounds without a money limit, the drift job's and B's A/A cells
  alike; a limit of 5.5 · c̄ would only stop earlier when rounds cost more than the mean.
- **Q4 apart** pairs side b of one unchanged pair with side c of another job's unchanged pair; the bin [0, 0.5) is the
  change pair's old side against the unchanged pair of the same job, at its measured gap. Undecided shares are reported
  per bin. The validity window is the largest measured gap in the last safe bin.
- **Experiment 9** gives the worst jobs against all jobs, with a bootstrap over days, for false blocks on the unchanged
  pair and, if S05 is worse than δ over its drift-job runs, for false passes on its pair (worst jobs among the 42 that
  carry it, ranked by the unchanged pair's mean); R03's pair is described the same way for every outcome.
- **The cases of a pair** are those of its test set (every case recorded under its `set_hash`), so a case both sides
  lost in every repetition still counts as a provider error.
- **The chain (Experiment 7)** evaluates (a) and (b) on the same draw per ordering, so (b) never merges a later
  version than (a); it reports the true effect of the last merged version against V0 and the share over δ. Its
  bootstrap over D's sessions runs n / 10 orderings per resample (100 at the registered 1 000), to keep it to hours.
- **Size bins of Experiment 4** in which FS-n* costs less weigh every change equally on both sides.
- **Records whose model has no price** count $0 and are reported (`results.json` → `unpriced_records`).
- **Q1's ρ_D** is 1 when the within-job variance is 0 (F infinite), and undefined when there is no variance at all.
- **Q2** compares the two pair types on the jobs where both pairs are complete, so its change-pair ρ_D can differ from
  Q1's, which reads every complete change pair.
- **Seeds of the drift bootstraps** are 20261124 plus 1 (Q1's variance split), 2 (Q2), 4 (Q4) and 9 (Experiment 9), so
  the questions draw separate streams; `drift-job.md` registers 20261124.
- **Blind log lines** print counts fixed by the schedule or the design (settings, pools, orderings, rows of fixed
  tables, Experiment 8's cells) or operational counts that "Blinding" allows (sessions kept, drift pairs kept, rounds
  for the cost estimate, chain sessions), never a count that depends on scores, verdicts or true sizes. Experiment 6
  prints the changes handed in, not its rows, which are the changes whose true size lies in [0, 10).
- **Experiment 10 for Experiment 2's claims.** The plan gives E's A/A pools as Experiment 2's full-budget rates and asks
  for an outcome per claim with a decisive main verdict; Experiment 2's decisive verdicts are Q4's (same job, 5 rounds).
  The code applies Experiment 2's confirmation rule (Wilson bounds against 0.05) to AgentiCI's false blocks over the
  disjoint decisions of E's A/A pools at full budget, and compares that verdict with Q4's. The budgets differ, so the
  outcome checks the claim's direction (at its level or above), not the same rate. Wilson, not Clopper–Pearson,
  because the confirmation rule names Wilson.
- **Monte Carlo SEs** of a share over orderings are `sqrt(p (1 − p) / n)`; of an equal-weight mean over changes,
  `sqrt(Σ SE²) / k`; size-bin tables combine them the same way. Experiment 7's retries weigh every change equally too.
- **Table 9b's cells at B = 5 from B's A/A sessions** carry Wilson bounds, like the drift job's Q4 cells they stand
  beside in the table; the A/A pools at full budget carry Clopper–Pearson bounds over disjoint decisions, as
  "Intervals" says.
- **REML** (Q1's variance split) uses statsmodels' MixedLM with variance components; a fit that fails is reported, not
  hidden.
