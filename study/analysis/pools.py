"""Recorded sessions B-E as rounds (preregistration, "Definitions", "Exclusions").

A session is one CI job; a round is repetition t of both versions. Per side and round: the case scores (a version
error scores 0; a case with a provider error, or no record, is dropped from that round on both sides), the results of
every (case, check) (None for a version error, as the gate's check_runs gives it), the cost at the application's
prices and the record times. A side's round with provider errors in more than 10 % of the cases is dropped with its
partner; a session that keeps fewer than 4 of its rounds, has no usable record, shows a config_hash other than its
tag's, or got different models for one requested name is dropped.
"""

import csv
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from llm_release_gate.gate import record_cost
from llm_release_gate.pipeline import is_alias
from llm_release_gate.prices import load_prices

PROVIDER = re.compile(
    r"^Fatal|stopped during backoff|\bexit 75\b"
)  # as study/dispatch.py
SETTINGS = {  # schedule.csv's setting -> (repository, pipeline directory, case score)
    "solo": ("workbench-support", "support", "all"),
    "chat": ("workbench-support", "support", "all"),
    "chain": ("workbench-support", None, "all"),
    "rc1": ("receipt-intake", "sroie-image", "mean"),
    "rc2": ("receipt-intake", "sroie-steps", "mean"),
    "tel": ("telecom-support", "telecom", "all"),
}
# the changes in the order of the preregistration, which seeds their orderings; A/A pools follow the changes
ORDER = (
    [("solo", f"S{i:02}") for i in range(1, 17)]
    + [("chat", c) for c in ("S03", "S05", "S06", "S08", "S09", "S11", "S13")]
    + [("rc1", f"R{i:02}") for i in range(1, 10)]
    + [("rc2", f"Q{i:02}") for i in range(1, 6)]
    + [("tel", f"T{i:02}") for i in range(1, 5)]
    + [(s, "AA") for s in ("solo", "chat", "rc1", "rc2")]
)
Key = tuple[str, str]  # (case, check)
UNPRICED = [0]  # records whose model has no price at the application's prices
SKIPPED: list[
    str
] = []  # study jobs the last load could not read: no artifact, or an unreadable meta.json


@dataclass(frozen=True)
class Side:
    """One version's run in one round."""

    scores: dict[str, float]  # case -> score; version errors 0
    hits: dict[Key, bool | float | None]  # (case, check) -> result; None: not scored
    fields: dict[
        str, int
    ]  # case -> checks scored (the trials of a case run for receipts)
    cost: float
    start: float  # POSIX seconds: earliest record start (timestamp - wall_s)
    end: float
    version_errors: int

    @property
    def score(self) -> float:
        return sum(self.scores.values()) / len(self.scores)


@dataclass(frozen=True)
class Round:
    session: str
    index: int  # repetition
    base: Side
    cand: Side

    @property
    def cost(self) -> float:
        return self.base.cost + self.cand.cost


@dataclass
class Session:
    id: str
    data: str  # B, C, D, E
    setting: str
    change: str  # S01 ... or AA, chain
    run: str  # repository/run id/attempt
    rounds: list[Round] = field(default_factory=list)
    chain: dict[str, list[Side]] = field(
        default_factory=dict
    )  # D: version -> sides by repetition
    dropped: str | None = None
    start: float = 0.0
    end: float = 0.0

    @property
    def wall(self) -> float:
        return self.end - self.start


def restrict(x: Side, cases: set[str]) -> Side:
    """The side over `cases` only: both sides of a comparison must score the same cases."""
    return replace(
        x,
        scores={c: v for c, v in x.scores.items() if c in cases},
        hits={k: v for k, v in x.hits.items() if k[0] in cases},
        fields={c: v for c, v in x.fields.items() if c in cases},
    )


def matched(name: str, t: int, b: Side, c: Side) -> Round | None:
    """A round of two sides over the cases both scored; None if they share none."""
    common = b.scores.keys() & c.scores.keys()
    return Round(name, t, restrict(b, common), restrict(c, common)) if common else None


def _ts(r: dict) -> tuple[float, float]:
    end = datetime.fromisoformat(r["timestamp"]).timestamp()
    return end - (r.get("wall_s") or 0.0), end


def set_cases(files: Iterable[Path]) -> dict[str, set[str]]:
    """set_hash -> every case recorded under it: the set's cases, also those no side of a session recorded."""
    out = defaultdict(set)
    for f in files:
        for r in read(f):
            if r.get("set_hash") and r.get("case"):
                out[r["set_hash"]].add(r["case"])
    return out


def cases_of(records: list[dict], by_set: dict[str, set[str]] | None) -> list[str]:
    """The cases a pair must have: those of its one test set if known, else those recorded."""
    hs = {r.get("set_hash") for r in records if r.get("set_hash")}
    if by_set and len(hs) == 1 and (h := hs.pop()) in by_set:
        return sorted(by_set[h] | {r["case"] for r in records if r.get("case")})
    return sorted({r.get("case") for r in records if r.get("case")})


def provider(r: dict | None) -> bool:
    return r is None or bool(PROVIDER.search(r.get("error") or ""))


def read(path: Path) -> list[dict]:
    """The records of a file; none if the file is missing (a pair whose program failed before writing any)."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut off by a crash, as runner.read_records skips it
    return out


def sides_of(
    records: list[dict], cases: Iterable[str], rounds: int
) -> tuple[list[dict[str, dict | None]], list[int]]:
    """Per repetition, case -> its last record (None if missing); and per repetition the count of provider errors."""
    last = {(r.get("case"), r.get("rep")): r for r in records}
    reps = [{c: last.get((c, t)) for c in cases} for t in range(rounds)]
    return reps, [sum(provider(r) for r in rep.values()) for rep in reps]


def side(recs: dict[str, dict | None], keep: set[str], prices) -> Side:
    scores, hits, fields, errors, cost, times = {}, {}, {}, 0, 0.0, []
    for case in sorted(keep):
        r = recs[case]
        c = record_cost(r, prices)
        if c is None and r.get("model"):
            UNPRICED[0] += (
                1  # an answered record whose model has no price: counted and reported, priced 0
            )
        cost += c or 0.0
        times.append(_ts(r))
        usable = r.get("error") is None and r.get("score") is not None
        scores[case] = float(r["score"]) if usable else 0.0
        errors += not usable
        for check, v in (r.get("hits") or {}).items():
            hits[case, check] = v if usable else None
        fields[case] = sum(v is not None for v in (r.get("hits") or {}).values())
    return Side(
        scores,
        hits,
        fields,
        cost,
        min(t[0] for t in times),
        max(t[1] for t in times),
        errors,
    )


def usable(r: dict | None) -> bool:
    return r is not None and r.get("error") is None and r.get("score") is not None


def pair_rounds(
    sid: str,
    base: list[dict],
    cand: list[dict],
    rounds: int,
    prices,
    drop_version_errors: bool = False,
    by_set: dict[str, set[str]] | None = None,
) -> tuple[list[Round], str | None]:
    """The kept rounds of a pair, or why the session is dropped. `drop_version_errors`: the sensitivity analysis that
    drops a case with a version error from the round on both sides, as the drift job does, instead of scoring it 0."""
    cases = cases_of(base + cand, by_set)
    b, bad_b = sides_of(base, cases, rounds)
    c, bad_c = sides_of(cand, cases, rounds)
    out = []
    for t in range(rounds):
        if max(bad_b[t], bad_c[t]) > 0.1 * len(cases):
            continue
        keep = {x for x in cases if not provider(b[t][x]) and not provider(c[t][x])}
        if drop_version_errors:
            keep = {x for x in keep if usable(b[t][x]) and usable(c[t][x])}
        if keep:
            out.append(
                Round(sid, t, side(b[t], keep, prices), side(c[t], keep, prices))
            )
    if not any(
        r.get("error") is None and r.get("score") is not None for r in base + cand
    ):
        return out, "no usable record"
    if len(out) < rounds - 1:
        return out, f"{len(out)} of {rounds} rounds kept"
    return out, None


def models_differ(*sides: list[dict]) -> bool:
    """The gate's rule: one requested name without a date, but the provider reported different models (or none)."""
    seen = defaultdict(list)
    for rs in sides:
        fine = [r for r in rs if r.get("error") is None]
        for name in {
            r.get("requested_model") for r in fine if is_alias(r.get("requested_model"))
        }:
            seen[name].append(
                frozenset(r.get("model") for r in fine if r["requested_model"] == name)
            )
    return any(
        len(s) > 1 and (len(set(s)) > 1 or any(None in x for x in s))
        for s in seen.values()
    )


def schedule(path: Path) -> dict[str, dict]:
    with path.open() as f:
        return {row["session"]: row for row in csv.DictReader(f)}


def load(
    root: Path,
    schedule_csv: Path,
    apps: Path,
    data: Iterable[str] = "BCDE",
    drop_version_errors: bool = False,
) -> list[Session]:
    """Every recorded session of the data sets named, kept or dropped (`dropped` says why). Sessions of one id recorded
    twice (a dropped session is recorded again at the end of its window) are both returned."""
    plan, prices, out, tags_seen = schedule(schedule_csv), {}, [], []
    UNPRICED[0] = 0
    SKIPPED.clear()
    for run_json in sorted(
        root.glob("*/*/run.json")
    ):  # a job whose artifact never arrived
        if not any(run_json.parent.glob("*/meta.json")):
            SKIPPED.append(f"{run_json.parent.relative_to(root)}: no artifact")
    hashes: dict[tuple, Counter] = defaultdict(
        Counter
    )  # (repo, pipeline, tag) -> hashes
    by_set = set_cases(
        f for f in sorted(root.glob("*/*/*/*/*/*.jsonl")) if "smoke" not in f.parts
    )
    for meta_path in sorted(root.glob("*/*/*/meta.json")):
        if "smoke" in meta_path.parts:
            continue
        try:
            meta = json.loads(meta_path.read_text())
        except (json.JSONDecodeError, UnicodeDecodeError):
            meta = None
        if not isinstance(meta, dict):
            SKIPPED.append(
                f"{meta_path.parent.relative_to(root)}: meta.json unreadable"
            )
            continue
        row = plan.get(meta.get("session", ""))
        if row is None or row["data"] not in data:
            continue
        repo = meta_path.parts[-4]
        if repo not in prices:
            prices[repo] = load_prices(apps / repo / "prices.yaml")
        s = Session(
            row["session"],
            row["data"],
            row["setting"],
            row["change"],
            f"{repo}/{meta_path.parts[-3]}/{meta.get('attempt', 1)}",
        )
        rounds = int(meta.get("rounds") or row["rounds"])
        art, seen = meta_path.parent, defaultdict(set)
        if row["setting"] == "chain":
            files = sorted((art / "chain").glob("*/runs.jsonl"))
            all_rs = []
            for f in files:
                rs = read(f)
                all_rs.append(rs)
                cases = cases_of(rs, by_set)
                if not rs:  # an empty file: the version has no round
                    s.chain[f.parent.name] = [None] * rounds
                    continue
                reps, bad = sides_of(rs, cases, rounds)
                s.chain[f.parent.name] = [
                    side(
                        reps[t],
                        {x for x in cases if not provider(reps[t][x])},
                        prices[repo],
                    )
                    if bad[t] <= 0.1 * len(cases)
                    else None
                    for t in range(rounds)
                ]
                seen[repo, "chain", f.parent.name] |= {
                    r["config_hash"] for r in rs if r.get("config_hash")
                }
            kept = [
                t
                for t in range(rounds)
                if all(v[t] is not None for v in s.chain.values())
            ]
            expected = len([v for v in row.get("chain", "").split(",") if v])
            if expected and len(files) < expected:
                s.dropped = f"{len(files)} of {expected} versions recorded"
            elif not any(usable(r) for rs in all_rs for r in rs):
                s.dropped = "no usable record"
            elif len(kept) < rounds - 1:
                s.dropped = f"{len(kept)} of {rounds} rounds kept"
            elif models_differ(*all_rs):
                s.dropped = "the provider reported different models"
            sides = [x for v in s.chain.values() for x in v if x is not None]
        else:
            pdir = next((art / "pair").glob("*"), None)
            if pdir is None:
                s.dropped = "no records"
                out.append(s)
                tags_seen.append(seen)
                continue
            base, cand = read(pdir / "base.jsonl"), read(pdir / "candidate.jsonl")
            s.rounds, s.dropped = pair_rounds(
                s.id, base, cand, rounds, prices[repo], drop_version_errors, by_set
            )
            for tag, rs in ((row["old"], base), (row["new"], cand)):
                seen[repo, pdir.name, tag] |= {
                    r["config_hash"] for r in rs if r.get("config_hash")
                }
            if not s.dropped and models_differ(base, cand):
                s.dropped = "the provider reported different models"
            if (
                not s.dropped
                and len({r.get("config_hash") for r in cand if r.get("config_hash")})
                > 1
            ):
                s.dropped = "candidate: several config hashes"
            sides = [x for r in s.rounds for x in (r.base, r.cand)]
        if sides:
            s.start, s.end = min(x.start for x in sides), max(x.end for x in sides)
        for tag, hs in seen.items():
            hashes[tag].update(hs)
        out.append(s)
        tags_seen.append(seen)
    seen_ids = defaultdict(int)
    for s in out:
        seen_ids[s.id] += 1
    for s in (
        out
    ):  # one id recorded twice (dropped, then again): the copies stay distinct sessions
        if seen_ids[s.id] > 1:
            s.id = f"{s.id}@{s.run}"
            s.rounds = [replace(r, session=s.id) for r in s.rounds]
    # a tag shows one config hash over all its sessions (the dispatcher's rule): a session with another one is dropped
    canon = {tag: c.most_common(1)[0][0] for tag, c in hashes.items()}
    for s, seen in zip(out, tags_seen):
        bad = sorted(tag for tag, h in seen.items() if h - {canon[tag]})
        if bad and not s.dropped:
            s.dropped = f"config hash is not that of {', '.join(t[-1] for t in bad)}"
    return out


def worse_than(effect: float, delta: float) -> bool:
    """Effect at least delta worse, compared in points rounded to 9 digits: a break of exactly delta counts."""
    return round(-100 * effect, 9) >= round(100 * delta, 9)


def kept(sessions: Iterable[Session]) -> list[Session]:
    return [s for s in sessions if not s.dropped]


def pools(
    sessions: Iterable[Session], data: str
) -> dict[tuple[str, str], list[Session]]:
    """(setting, change) -> its kept sessions in recorded order, from the data sets in `data` (e.g. "BC")."""
    out: dict[tuple[str, str], list[Session]] = defaultdict(list)
    for s in sorted(kept(sessions), key=lambda s: (s.start, s.id)):
        if s.data in data and s.setting != "chain":
            out[s.setting, s.change].append(s)
    return dict(out)


def run_scores(sessions: Iterable[Session]) -> tuple[list[float], list[float]]:
    """S of every kept run of the old and of the new version."""
    old, new = [], []
    for s in sessions:
        for r in s.rounds:
            old.append(r.base.score)
            new.append(r.cand.score)
    return old, new


def true_effect(sessions: list[Session]) -> float:
    """Delta: mean S of the new version minus mean S of the old over all kept runs."""
    old, new = run_scores(sessions)
    return sum(new) / len(new) - sum(old) / len(old)
