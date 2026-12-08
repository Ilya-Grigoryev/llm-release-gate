# Deviations from the pre-registrations

Each entry: date, which pre-registration, what changed, why, and whether data had been looked at.

## 30.11.2026 · drift-job.md · scheduled jobs start 7–9 hours late

- **What.** GitHub starts the scheduled jobs late: `23 2 * * *` (night) at about 10:40–11:50 UTC and `23 14 * * *`
  (afternoon) at about 21:50–23:10 UTC, from 25.11. on, for workbench-support and receipt-intake alike; telecom's
  `37 15 * * 1,4` started at 23:59 UTC on 26.11. The two daily jobs stay about 12 hours apart, and the afternoon job
  still carries the change pair (the workflow keys it on the cron string, not on the clock).
- **Consequence.** "Night" and "afternoon" in the plan mean the cron slot, not the time of day. Every record keeps its
  real `timestamp` and every job its `run.json`; Question 3 (time of day) uses those, not the cron.
- **Data looked at.** Only start times of jobs (`gh run list`), an operational field. No change to the schedule.

## 30.11.2026 · drift-job.md · one exit code seen before the analysis

- **What.** While building the pool dispatcher, an agent printed the `meta.json` of one drift job
  (workbench-support run 46314442761, 29.11.) and so saw the gate's exit code of that job's change pair. The value is
  not repeated here or elsewhere; no score, check or other exit code was seen.
- **Consequence.** One verdict of 42 planned change-pair jobs of one setting was seen. The analysis rules were fixed
  before (24.11.) and nothing was changed after it. `drift-status.py` and `dispatch.py` read `meta.json` only for the
  pair names and never print exit codes; nobody opens it by hand.
- **Data looked at.** That one exit code.

## 07.12.2026 · drift-job.md, preregistration.md · jobs move to Ubicloud runners

- **What.** From 07.12. about 12:48 UTC, `ci.yml`, `drift.yml` and `study.yml` of workbench-support, receipt-intake and
  telecom-support run on `ubicloud-standard-2` instead of `ubuntu-latest` (commits `8ba886e`, `74ebef1`, `79e6929`;
  only `runs-on` changed). The private repositories would have run out of GitHub minutes in December.
- **Consequence.** Same image family (`ubuntu-24.04`, Ubicloud's build of GitHub's runner images), 2 vCPU. Code, gate,
  model, cases and schedule are unchanged; cost and scores do not depend on the runner. Job duration may shift;
  `meta.json` records the runner name and image of every job, so jobs before and after the switch can be told apart.
- **Data looked at.** None: run status and setup logs of three `ci` test jobs only.

## 07.12.2026 · drift-job.md · 13 exit codes seen by a code reviewer

- **What.** A reviewer agent of the analysis code (T-116, round 8) printed the `meta.json` of a few scheduled drift jobs
  to check their start times and durations. The output held the `exit` field of each pair, so the agent saw 13 exit
  codes: 3 workbench-support jobs and 2 receipt-intake jobs (both pairs each) and 3 telecom-support jobs. The values are
  not repeated here or elsewhere; no score, check, verdict, log or `data/analysis/` file was seen.
- **Consequence.** The analysis reads no exit code: Q1 to Q4 and Experiment 9 recompute every decision from the
  records. The rules were fixed on 24.11. and the code change of this round (Q3's pairing by the job's start) follows
  the plan's wording ("Day: the UTC date of the job's start"), not the values seen. Reviewer briefs now forbid printing
  `meta.json` beyond its start fields.
- **Data looked at.** Those 13 exit codes and the start times of the same jobs.

## 07.12.2026 · preregistration.md · one result-derived count in the blind log

- **What.** The blind log of the analysis printed Experiment 6's row count, which is the number of declared changes
  whose true size lies in [0, 10) points, over all settings of B and C. The line was written by the 7-minute blind
  check and by the full blind run of 07.12., and the agent that ran them saw it while checking progress. A code
  reviewer (T-116, round 10) found it. The value is not repeated here or elsewhere.
- **Consequence.** One count of changes by size class was seen; no score, rate, verdict or per-change value. The rules
  of Experiments 2–10 were fixed before (24.11.); the analysis code changes since then followed reviewers' findings
  against the plan's text, none of which used this count. From `ce959f2` on the log prints the number of
  changes handed in instead, and the README states which log lines are allowed.
- **Data looked at.** That one count.

## 08.12.2026 · preregistration.md · no second model (Experiment 11)

- **What.** The preregistration left a second model to a decision on 11.12.2026 (Experiment 11). The author decided on
  8 December not to run it.
- **Why.** No candidate is both affordable and a credible agent. Claude has nothing cheaper than Haiku 5.5; Haiku 4.5
  costs about ten times as much per token. gpt-6-luna costs the same, but in the telecom smoke run of 24.10. its agent made
  no tool call and the simulated user solved the task. gpt-5.4-mini costs about eight times as much, and gpt-4.1-mini is
  retired on 14.01.2027, so its runs could not be repeated. The support agent calls Anthropic only, so another provider
  would also need a change to the application. The Anthropic budget of the period to 13.12. is forecast at $413 of $450,
  and the time to 23.12. goes to the registered experiments and the supervisor's four analyses (T-133).
- **Consequence.** Experiment 11 is not run. All results hold for Claude Haiku 5.5, which the thesis lists as a threat to
  external validity. Changes of the model stay in the study as changes: S12 and R09 (Sonnet 5.5 → Haiku 5.5) and S11,
  R08, Q04 and T04 (`effort: low`).
- **Data looked at.** None: no result of the pools was opened before the decision.
