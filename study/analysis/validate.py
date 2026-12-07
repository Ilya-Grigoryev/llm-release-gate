"""Validation before use (preregistration, "Simulator"): on the runs recorded on 03.11.2026 (model comparison) and
15.11.2026 (demo pull requests), the simulator's AgentiCI verdict, deciding round and capitals equal those the gate's
own path gives: compare.load_arm and compare.pair, gate.all_runs, mean.capitals and mean.first, gate.check_runs with
criterion.whole_runs. No drift-job score is read. Pairs with error records are reported apart: there the study's
exclusions (a version error scores 0, a provider error drops the case) differ from the gate's (it reads error-free
records only) by design."""

import math
from pathlib import Path

from analysis import pools, rules
from llm_release_gate import compare, criterion, gate, mean
from llm_release_gate.prices import load_prices

DELTA, ALPHA, K_C = 0.05, 0.05, 5


def pairs_of(runs: Path) -> list[tuple[str, Path, Path, str]]:
    """(name, base, candidate, repository) of the recorded pairs of 03.11. and 15.11."""
    out = []
    for d in sorted((runs / "2026-11-15").glob("*/release-gate-*")):
        if (d / "base.jsonl").is_file() and (d / "candidate.jsonl").is_file():
            repo = d.parent.name.split("-pr")[0]
            out.append(
                (
                    f"{d.parent.name}/{d.name}",
                    d / "base.jsonl",
                    d / "candidate.jsonl",
                    repo,
                )
            )
    e007 = runs / "2026-11-03-e007"
    for app, repo in (
        ("receipt", "receipt-intake"),
        ("workbench", "workbench-support"),
        ("telecom", "telecom-support"),
    ):
        b, c = e007 / f"{app}-sonnet.jsonl", e007 / f"{app}-haiku.jsonl"
        if b.is_file() and c.is_file():
            out.append((f"e007/{app}", b, c, repo))
    return out


def gate_path(base: Path, cand: Path) -> tuple[str, int | None, list, int]:
    """The gate's own verdict on rounds 1..k as the adaptive gate reaches it: inconclusive before K_c; from K_c on the
    first look (from run 2) at which a side crossed, the checks read once on rounds 1..K_c."""
    pairs = compare.pair(compare.load_arm(base), compare.load_arm(cand))
    b = {k: gate.all_runs(x) for k, (x, _) in pairs.items()}
    c = {k: gate.all_runs(y) for k, (_, y) in pairs.items()}
    obs = mean.observations(b, c)
    steps = mean.capitals(obs, (1 - DELTA) / 2, ALPHA / 2)
    k = len(obs)
    if k < K_C:
        return "undecided", None, steps, k
    cb, cc = gate.check_runs(pairs)
    cb, cc = ({key: v[:K_C] for key, v in side.items()} for side in (cb, cc))
    if cb and criterion.whole_runs(cb, cc, alpha=ALPHA / 2).outcome == "block":
        return "block", K_C, steps, k
    for t in range(K_C, k + 1):
        outcome, _ = mean.first(steps[:t], ALPHA / 2, 2)
        if outcome != "inconclusive":
            return outcome, t, steps, k
    return "undecided", None, steps, k


def run(runs: Path, apps: Path) -> dict:
    rows = []
    for name, b, c, repo in pairs_of(runs):
        recs_b, recs_c = pools.read(b), pools.read(c)
        errors = any(
            r.get("error") is not None or r.get("score") is None
            for r in recs_b + recs_c
        )
        try:
            expected, at, steps, k = gate_path(b, c)
        except compare.Mismatch as e:
            rows.append({"pair": name, "skipped": str(e)[:120]})
            continue
        seq, why = pools.pair_rounds(
            name, recs_b, recs_c, k, load_prices(apps / repo / "prices.yaml")
        )
        d = rules.agentici(
            seq, rules.Params(delta=DELTA, alpha=ALPHA, budget=k, limit=None)
        )
        mine_steps = mean.capitals(rules.ys(seq), (1 - DELTA) / 2, ALPHA / 2)
        same_caps = len(mine_steps) == len(steps) and all(
            math.isclose(x, y, rel_tol=1e-12, abs_tol=1e-12)
            for s1, s2 in zip(mine_steps, steps)
            for x, y in zip(s1, s2)
        )
        rows.append(
            {
                "pair": name,
                "rounds": k,
                "errors": errors,
                "dropped": why,
                "verdict_equal": d.outcome == expected,
                "round_equal": (d.rounds if d.outcome != "undecided" else None) == at,
                "capitals_equal": same_caps,
            }
        )
    clean = [r for r in rows if "skipped" not in r and not r["errors"]]
    return {
        "pairs": len(rows),
        "skipped": sum("skipped" in r for r in rows),
        "with_errors": sum(r.get("errors", False) for r in rows),
        "clean": len(clean),
        "clean_all_equal": sum(
            r["verdict_equal"] and r["round_equal"] and r["capitals_equal"]
            for r in clean
        ),
        "rows": rows,
    }
