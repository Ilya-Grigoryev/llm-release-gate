"""Dispatcher of the study sessions B-E (study/preregistration.md, "Recording B-E"), run by a systemd user timer at
07:00, 13:00 and 19:00 UTC (study/systemd/). One call handles the current slot:

1. stop if data/runs/study/STOP exists;
2. copy every finished study and drift run not yet copied, with run.json, to data/runs/{study,drift}/<repo>/<run id>/
   (smoke-* sessions under study/smoke/) and mirror both to ../notes/runs/;
3. check finished sessions blind: a session with no usable record, fewer than 4 of 5 rounds kept, a config_hash other
   than its tag's, or other models for one requested name is dropped and recorded once more at the end of its window;
4. forecast the money per calendar week (study, drift job, F's estimate), per Anthropic period and for B-F; over
   $185 a week, $450 a period or $445 in all, apply the registered cuts;
5. dispatch the slot's sessions back to back, at most 3 study runs at once and a chain (D) alone, and wait for them;
   stop on a provider credit or configuration error, a GitHub billing error or 3 failed sessions in a row;
6. log to dispatch.log and write status.json.

Never prints or stores scores, checks, verdicts or the gate's exit codes.

A GitHub error is tried again; a crash ends the call, and systemd restarts it, which resumes the slot. A slot started
over 3 hours late dispatches nothing: its sessions go to the end of their window.

  uv run python study/dispatch.py [--dry-run] [--slot YYYY-MM-DDTHH:MM] [--fetch-only] [--home DIR]

The timer runs a clone of this repository at a fixed commit, with the data in the synced folder (--home):
  git clone -q https://github.com/Ilya-Grigoryev/llm-release-gate ~/study-dispatch
  git -C ~/study-dispatch checkout -q --detach COMMIT
  cp study/systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
  systemctl --user enable --now study-dispatch.timer
To update it, wait until `systemctl --user is-active study-dispatch.service` says inactive, then:
  git -C ~/study-dispatch fetch -q origin && git -C ~/study-dispatch checkout -q --detach COMMIT
"""

import argparse
import fcntl
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import schedule

from llm_release_gate.pipeline import is_alias
from llm_release_gate.prices import load_prices, usd
from llm_release_gate.runner import read_records
from llm_release_gate.trace import usage

HERE = Path(__file__).resolve().parent


def use_home(home: Path) -> None:
    """HOME: the Bachelorarbeit folder with llm-release-gate/data/runs, notes/runs and apps."""
    global ROOT, DRIFT, NOTES, APPS, STOP, STATE, LOG, STATUS, OTHER
    ROOT, DRIFT = (home / "llm-release-gate/data/runs" / x for x in ("study", "drift"))
    NOTES, APPS = home / "notes/runs", home / "apps"
    STOP, STATE, LOG, STATUS, OTHER = (
        ROOT / n
        for n in ("STOP", "state.json", "dispatch.log", "status.json", "other-usd.json")
    )


use_home(HERE.parent.parent)
OWNER = "Ilya-Grigoryev"
REPOS = ("workbench-support", "receipt-intake", "telecom-support")
AT_ONCE, POLL_S, LONG, LATE = 3, 60, timedelta(minutes=150), timedelta(hours=3)
# Anthropic limits: a calendar week, B-F, a period (14th-13th); the author approved B-F up to about $430 and up to about
# $180 a week on 01.12.2026, after the simulated-user smoke; a small margin on top. B-F raised to $445 the same day,
# after two calls on the scan were measured
WEEK_LIMIT, TOTAL_LIMIT, PERIOD_LIMIT = 185.0, 445.0, 450.0
# Anthropic spend per period outside the drift job, the study and F (../experiments/README.md, 30.11.2026); the file
# OTHER overrides it: {"2026-11-14": usd, ...}
OTHER_USD = {"2026-11-14": 40.0}
# USD a session (5 rounds, both sides) before its kind has run: the preregistration's cost table, except where a smoke
# session (one round, tokens x prices.yaml) differed: simulated user $0.8826 a round (smoke-wb-chat-1, 30.11.2026, run
# 46499466332; table $0.23), two calls on the scan $0.0499 (smoke-steps-img-1, 01.12.2026, run 46671977502). The other
# kinds' smokes matched the table within 3 %.
EST = {
    "solo": 0.79,
    "chat": 5 * 0.8826,
    "rc1": 0.105,
    "rc2": 5 * 0.0499,
    "tel": 2.78,
    "chain": 9.50 / 4,
    "solo-sonnet": 27.00 / 4,
    "rc1-sonnet": 0.95,
}
CASES = {"solo": 53, "chat": 53, "chain": 53, "rc1": 30, "rc2": 30, "tel": 10}
F_DAYS, F_USD = (
    schedule.days(date(2026, 12, 1), 25),
    22.40,
)  # F: not dispatched here, its estimate is reserved
STEPS_BY = datetime(
    2026, 12, 7, tzinfo=UTC
)  # study/steps-base on origin by 06.12., else receipts with two calls go
# drift job (study/drift-job.md): (repository, with the change pair) -> USD a job before its kind has run
DRIFT_EST = {
    ("workbench-support", False): 0.79,
    ("workbench-support", True): 1.58,
    ("receipt-intake", False): 0.105,
    ("receipt-intake", True): 0.21,
    ("telecom-support", False): 2.78,
}
PROVIDER = re.compile(r"^Fatal|stopped during backoff|\bexit 75\b")
CREDIT = re.compile(
    r"^Fatal|credit balance|insufficient.?quota|spending limit|\bexit 78\b",
    re.IGNORECASE,
)
BILLING = re.compile(r"billing|spending limit|payment", re.IGNORECASE)


def at(day, slot: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{slot}:00+00:00")


def monday(d: date) -> date:
    return d - timedelta(d.weekday())


def period(d: date) -> date:
    """First day of the Anthropic period (14th to 13th) that holds D."""
    if d.day >= 14:
        return d.replace(day=14)
    return (d.replace(day=1) - timedelta(1)).replace(day=14)


def slot_of(now: datetime) -> datetime:
    """The latest slot at or before NOW."""
    return max(
        at(now.date() - timedelta(b), k)
        for b in (0, 1)
        for k in schedule.SLOTS
        if at(now.date() - timedelta(b), k) <= now
    )


def kind(e: dict) -> str:
    if e["change"] in ("S12", "R09"):
        return f"{e['setting']}-sonnet"
    return e["setting"]


def pool(e: dict) -> tuple:
    return e["data"], e["setting"], e["change"]


def drift_plan() -> Counter:
    """Scheduled drift jobs per (repository, with the change pair, week), 25.11.2026-05.01.2027."""
    plan = Counter()
    for d in schedule.days(date(2026, 11, 25), 42):
        for repo in REPOS[:2]:
            plan[repo, False, monday(d)] += 1
            plan[repo, True, monday(d)] += 1
        plan["telecom-support", False, monday(d)] += d.weekday() in (0, 3)
    return plan


def provider(r: dict) -> bool:
    return bool(PROVIDER.search(r.get("error") or "")) if r.get("error") else False


def check(sides: dict, keys: dict, n_cases: int, rounds: int, known: dict) -> dict:
    """Blind check of one session (preregistration, "Exclusions"). SIDES: records per side; KEYS: side -> the tag whose
    config_hash it must show; KNOWN: config_hash per tag from kept sessions. A side's round with provider errors
    (missing records included) in more than 10 % of the cases is dropped with its partners. Returns counts, `hashes`
    to remember if kept, `fatal` (a credit or configuration error) and `drop`, the reason or None."""
    n = max(n_cases, len({r.get("case") for rs in sides.values() for r in rs}))
    out, lost, drop, seen = (
        {"sides": {}, "hashes": {}, "fatal": None},
        set(),
        [],
        dict(known),
    )
    for side, rs in sides.items():
        last = {(r.get("case"), r.get("rep")): r for r in rs}
        ok = Counter(t for (_, t), r in last.items() if not provider(r))
        usable = Counter(
            t
            for (_, t), r in last.items()
            if r.get("error") is None and r.get("score") is not None
        )
        bad = [n - ok[t] for t in range(rounds)]
        lost |= {t for t in range(rounds) if bad[t] > 0.1 * n}
        out["sides"][side] = {
            "records": len(rs),
            "usable": [usable[t] for t in range(rounds)],
            "provider": sum(bad),
            "version": sum(
                not provider(r) and (bool(r.get("error")) or r.get("score") is None)
                for r in last.values()
            ),
            "retries": sum(r.get("retries") or 0 for r in rs),
        }
        out["fatal"] = out["fatal"] or next(
            (r["error"][:200] for r in rs if CREDIT.search(r.get("error") or "")), None
        )
        hashes = {r["config_hash"] for r in rs if r.get("config_hash")}
        if len(hashes) > 1:
            drop.append(f"{side}: {len(hashes)} config hashes")
        elif hashes and keys.get(side):
            (h,) = hashes
            if seen.setdefault(keys[side], h) != h:
                drop.append(f"{side}: config hash is not that of {keys[side]}")
            out["hashes"][keys[side]] = h
    reported = defaultdict(
        list
    )  # the gate's rule: one requested name without a date, one reported model
    for rs in sides.values():
        fine = [r for r in rs if r.get("error") is None]
        for name in {
            r.get("requested_model") for r in fine if is_alias(r.get("requested_model"))
        }:
            reported[name].append(
                frozenset(
                    r.get("model") for r in fine if r.get("requested_model") == name
                )
            )
    drop += [
        f"model {name}: the provider reported different models"
        for name, sets in reported.items()
        if len(sets) > 1 and (len(set(sets)) > 1 or any(None in s for s in sets))
    ]
    out["usable"] = sum(sum(s["usable"]) for s in out["sides"].values())
    out["rounds"] = rounds - len(lost)
    if not out["usable"]:
        drop.insert(0, "no usable record")
    elif out["rounds"] < rounds - 1:
        drop.insert(0, f"{out['rounds']} of {rounds} rounds kept")
    out["drop"] = "; ".join(drop) or None
    return out


def cuts(
    rest: list,
    fixed: dict,
    f_left: dict,
    fixed_total: float,
    before: dict | None = None,
    week_limit=WEEK_LIMIT,
    total_limit=TOTAL_LIMIT,
    period_limit=PERIOD_LIMIT,
):
    """The registered cuts until the forecast fits ("Stop and cuts"): F's remaining pull requests, S12, E's simulated
    user pools; then a week's latest sessions move to the week in `next`; what still does not fit is held for the
    author. A step is taken only if it lowers a forecast over its limit; a week counts as over when its Anthropic
    period (14th to 13th) is. REST: sessions not yet dispatched (`session`, `time`, `week`, `cost`, `next`, `data`,
    `setting`, `change`); FIXED: per week what is paid or committed; F_LEFT: F's estimate per week from today;
    FIXED_TOTAL: B-F paid or committed; BEFORE: per period what was paid before FIXED's weeks, other work included.
    Returns the actions (what, session, reason) and the forecast per week, per period and for B-F."""
    rest, f, acts = (
        sorted((dict(r) for r in rest), key=lambda r: r["time"]),
        dict(f_left),
        [],
    )

    def sums():
        weeks = Counter(fixed)
        weeks.update(f)
        for r in rest:
            weeks[r["week"]] += r["cost"]
        periods = Counter(before or {})
        for w, v in weeks.items():
            periods[period(w)] += v
        total = fixed_total + sum(f.values()) + sum(r["cost"] for r in rest)
        over = {
            w
            for w, v in weeks.items()
            if v > week_limit or periods[period(w)] > period_limit
        }
        return weeks, periods, total, over, total > total_limit

    def why():
        return "; ".join(
            [
                f"week of {w}: ${weeks[w]:.2f} > ${week_limit:.0f}"
                for w in sorted(over)
                if weeks[w] > week_limit
            ]
            + [
                f"period from {p}: ${v:.2f} > ${period_limit:.0f}"
                for p, v in sorted(periods.items())
                if v > period_limit
            ]
            + ([f"B-F ${total:.2f} > ${total_limit:.0f}"] if too_much else [])
        )

    weeks, periods, total, over, too_much = sums()
    if f and (too_much or over & {w for w, v in f.items() if v > 0}):
        acts.append(("cut", "F", f"F's remaining pull requests: {why()}"))
        f = {}
        weeks, periods, total, over, too_much = sums()
    for name, hit in (
        ("S12", lambda r: r["change"] == "S12"),
        (
            "E's simulated-user pools",
            lambda r: r["data"] == "E" and r["setting"] == "chat",
        ),
    ):
        if any(hit(r) and (too_much or r["week"] in over) for r in rest):
            acts += [("cut", r["session"], f"{name}: {why()}") for r in rest if hit(r)]
            rest = [r for r in rest if not hit(r)]
            weeks, periods, total, over, too_much = sums()
    for w in sorted(over):
        for r in reversed([r for r in rest if r["week"] == w]):
            weeks, periods, total, over, too_much = sums()
            if w not in over:
                break
            n, p = r["next"], period(w)
            if (
                n
                and weeks[w] > week_limit
                and periods[p] <= period_limit
                and weeks[n] + r["cost"] <= week_limit
                and periods[period(n)] + r["cost"] * (period(n) != p) <= period_limit
            ):
                acts.append(("move", r["session"], why()))
                r["week"], r["next"] = n, None
            else:
                acts.append(
                    (
                        "hold",
                        r["session"],
                        f"{why()}; nothing left to cut: the author decides",
                    )
                )
                rest.remove(r)
    weeks, periods, total, over, too_much = sums()
    for r in reversed(list(rest)):
        if total <= total_limit:
            break
        acts.append(
            ("hold", r["session"], f"{why()}; nothing left to cut: the author decides")
        )
        rest.remove(r)
        weeks, periods, total, over, too_much = sums()
    return acts, dict(weeks), dict(periods), total


def may_start(e: dict, running: int, chain: bool, busy: set) -> bool:
    """At most 3 study runs at once; a chain runs 6 versions, about 24 calls at once, so it runs alone; no session
    starts while a drift job of its repository runs (BUSY)."""
    return (
        running < AT_ONCE
        and not chain
        and not (e["setting"] == "chain" and running)
        and e["repo"] not in busy
    )


def free_slot(e: dict, live: list, after: datetime, days: list):
    """The least loaded slot of DAYS after AFTER on a day without another session of E's pool, or None."""
    taken = {
        x["date"] for x in live if pool(x) == pool(e) and x["session"] != e["session"]
    }
    load = Counter((x["date"], x["slot"]) for x in live)
    free = [
        (load[d.isoformat(), k], at(d, k))
        for d in days
        for k in schedule.SLOTS
        if at(d, k) > after and d.isoformat() not in taken
    ]
    return min(free)[1] if free else None


def buffer(e: dict) -> list:
    return schedule.BUFFER["E" if e["data"] == "E" else "B"]


def build(rows: list, st: dict) -> list:
    """The schedule with re-records added and moved sessions at their new slot."""
    by = {r["session"]: r for r in rows}
    plan = [dict(r) for r in rows] + [
        {**by[of], "session": s} for s, of in st["extra"].items()
    ]
    for e in plan:
        m = st["moved"].get(e["session"])
        if m:
            e["date"], e["slot"] = m["date"], m["slot"]
        e["time"], e["moved"] = at(e["date"], e["slot"]), bool(m)
    return plan


def state_of(e: dict, run, st: dict) -> str:
    s = e["session"]
    if run is None:
        return "cut" if s in st["cut"] else "held" if s in st["held"] else "planned"
    if run["status"] != "completed":
        return "running"
    o = st["ops"].get(s)
    if not o or o["run"] != run["databaseId"]:
        return "finished"  # not yet copied or checked
    return "dropped" if o["drop"] else "kept"


def money(plan: list, states: dict, st: dict, today: date, other: dict) -> dict:
    """Inputs of `cuts`: what is paid or committed per week from this week on and per period before it (OTHER: other
    Anthropic spend per period), F's estimate left, the open sessions."""
    week0, fixed, total, spent = monday(today), Counter(), 0.0, defaultdict(Counter)
    for r in st["runs"].values():
        fixed[date.fromisoformat(r["week"])] += r["cost"]
        spent[date.fromisoformat(r["week"])]["study"] += r["cost"]
        total += r["cost"]
    means = defaultdict(list)
    for o in st["ops"].values():
        if o["records"]:
            means[o["kind"]].append(o["cost"])
    est = {k: sum(v) / len(v) for k, v in means.items()} | {
        k: v for k, v in EST.items() if k not in means
    }
    rest = []
    for e in plan:
        w, c = monday(e["time"].date()), est[kind(e)]
        if states[e["session"]] in ("running", "finished"):
            fixed[w] += c
            total += c
        elif states[e["session"]] == "planned":
            nxt = (
                monday(schedule.BUFFER["B"][0])
                if e["data"] != "E" and w == monday(schedule.WEEK1[0])
                else None
            )
            rest.append(
                {
                    **{
                        k: e[k]
                        for k in ("session", "time", "data", "setting", "change")
                    },
                    "week": w,
                    "cost": c,
                    "next": nxt,
                }
            )
    done, costs = Counter(), defaultdict(list)
    for d in st["drift"].values():
        w = date.fromisoformat(d["week"])
        fixed[w] += d["cost"]
        spent[w]["drift"] += d["cost"]
        if d["event"] == "schedule":
            done[d["repo"], d["change"], w] += 1
            costs[d["repo"], d["change"]].append(d["cost"])
    for (repo, change, w), n in drift_plan().items():
        mean = (
            sum(costs[repo, change]) / len(costs[repo, change])
            if costs[repo, change]
            else DRIFT_EST[repo, change]
        )
        fixed[w] += max(0, n - done[repo, change, w]) * mean
    f_left = Counter()
    for d in F_DAYS:
        if d < today:
            fixed[monday(d)] += F_USD / len(F_DAYS)
            total += F_USD / len(F_DAYS)
        elif not st["f_cut"]:
            f_left[monday(d)] += F_USD / len(F_DAYS)
    before = Counter({date.fromisoformat(k): v for k, v in other.items()})
    for w, v in fixed.items():
        before[period(w)] += v * (w < week0)
    return {
        "rest": rest,
        "fixed": {w: v for w, v in fixed.items() if w >= week0},
        "before": dict(before),
        "f_left": dict(f_left),
        "fixed_total": total,
        "spent": spent,
        "est": est,
    }


# --- GitHub and files ---


FINAL = re.compile(r"HTTP 40[0-4]|HTTP 422|not found|could not find", re.IGNORECASE)


def gh(*args: str, waits=(10, 30, 90)) -> str:
    """Run gh; a network error, a timeout or a 5xx is tried again after each of WAITS seconds, then raised."""
    for wait in (*waits, None):
        try:
            p = subprocess.run(
                ["gh", *args], capture_output=True, text=True, timeout=300, check=False
            )
            if not p.returncode:
                return p.stdout
            err = p.stderr.strip()[-300:]
        except subprocess.TimeoutExpired:
            p, err = None, "no answer within 300 s"
        if wait is None or (p and FINAL.search(err)):
            raise RuntimeError(f"gh {' '.join(args[:3])}: {err}")
        time.sleep(wait)
    raise AssertionError  # unreachable


def list_runs(workflow: str) -> list:
    out = []
    for repo in REPOS:
        fields = "databaseId,attempt,displayTitle,status,conclusion,createdAt,event"
        try:
            rs = json.loads(
                gh(
                    "run",
                    "list",
                    "-R",
                    f"{OWNER}/{repo}",
                    "--workflow",
                    workflow,
                    "--limit",
                    "1000",
                    "--json",
                    fields,
                )
            )
        except RuntimeError as e:
            if "not found" in str(e):  # the workflow is not on main yet
                continue
            raise
        out += [{**r, "repo": repo} for r in rs]
    return out


def copy_run(r: dict, d: Path) -> bool:
    """Copy a finished run's artifacts and run.json to D, each artifact once; True when complete."""
    if (d / ".attempt").is_file() and (d / ".attempt").read_text().strip() == str(
        r["attempt"]
    ):
        return False
    repo, rid = f"{OWNER}/{r['repo']}", r["databaseId"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(gh("api", f"repos/{repo}/actions/runs/{rid}"))
    names = gh(
        "api", f"repos/{repo}/actions/runs/{rid}/artifacts", "-q", ".artifacts[].name"
    ).split()
    for name in (n for n in names if not (d / n).is_dir()):
        part = d / f".{name}.part"
        shutil.rmtree(part, ignore_errors=True)
        gh("run", "download", str(rid), "-R", repo, "-n", name, "-D", str(part))
        part.rename(d / name)
    (d / ".attempt").write_text(f"{r['attempt']}\n")
    return True


def where(r: dict) -> Path:
    smoke = r["displayTitle"].startswith("study smoke-")
    return (ROOT / "smoke" if smoke else ROOT) / r["repo"] / str(r["databaseId"])


def run_cost(r: dict, prices) -> float:
    """USD of one run, as study/drift-status.py prices it."""
    if (r.get("trace") or {}).get("steps"):
        return sum(
            u["cost_usd"] or 0 for u in usage(r["trace"], prices, reprice=True).values()
        )
    return (
        usd(r.get("model"), r.get("input_tokens"), r.get("output_tokens"), prices) or 0
    )


def read_copy(d: Path) -> tuple:
    """Records per side of a copied run, its run.json and the first `stopped:` line of its logs (a Fatal stop)."""
    info = json.loads((d / "run.json").read_text())
    arts = sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))
    art = next(
        (p for p in arts if p.name.endswith(f"-{info.get('run_attempt', 1)}")),
        arts[-1] if arts else None,
    )
    sides, fatal = {}, None
    for f in sorted(art.rglob("*.jsonl")) if art else []:
        rel = f.relative_to(art)
        if (
            f.name in ("pairs.jsonl", "pinned.jsonl")
            or f.name.endswith(".native.jsonl")
            or "cases" in rel.parts
        ):
            continue
        sides[str(rel)] = read_records(f)
    for f in sorted(art.rglob("*.log")) if art else []:
        line = next(
            (
                x
                for x in f.read_text(errors="replace").splitlines()
                if x.startswith("stopped: ")
            ),
            None,
        )
        fatal = fatal or (line and line[:200])
    return sides, info, fatal, art


def billing(r: dict) -> str | None:
    """A GitHub billing or spending-limit message on a run's jobs. Read only for runs without records: the gate's own
    annotations name checks."""
    repo = f"{OWNER}/{r['repo']}"
    for job in json.loads(
        gh("api", f"repos/{repo}/actions/runs/{r['databaseId']}/jobs")
    )["jobs"]:
        for a in json.loads(
            gh("api", f"repos/{repo}/check-runs/{job['id']}/annotations")
        ):
            if BILLING.search(a.get("message") or ""):
                return a["message"][:200]
    return None


class Slot:
    def __init__(self, slot: datetime, dry: bool, chosen: bool = False):
        self.slot, self.dry, self.chosen = (
            slot,
            dry,
            chosen,
        )  # CHOSEN: --slot, no lateness limit
        self.rows = schedule.read(HERE / "schedule.csv")
        fresh = {
            "ops": {},
            "runs": {},
            "drift": {},
            "hashes": {},
            "extra": {},
            "moved": {},
            "cut": {},
            "held": {},
        }
        self.st = fresh | {"f_cut": None, "fails": 0, "steps_seen": None, "long": []}
        if STATE.is_file():
            self.st |= json.loads(STATE.read_text())
        self.tags, self.gh_runs = {}, []

    def log(self, msg: str) -> None:
        line = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} slot {self.slot:%Y-%m-%dT%H:%M} {msg}"
        print(("dry-run " if self.dry else "") + line, flush=True)
        if not self.dry:
            with LOG.open("a") as f:
                f.write(line + "\n")

    def save(self) -> None:
        if not self.dry:
            STATE.write_text(json.dumps(self.st, indent=1, sort_keys=True, default=str))

    def stop(self, reason: str) -> None:
        self.log(f"STOP: {reason}")
        if not self.dry:
            STOP.write_text(f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} {reason}\n")

    # 2. copy

    def fetch(self, remote: bool = True) -> None:
        """Copy new runs (REMOTE) and price every copy not yet priced."""
        for workflow, dest, to in (
            ("drift.yml", lambda r: DRIFT / r["repo"] / str(r["databaseId"]), DRIFT),
            ("study.yml", where, ROOT),
        ):
            try:
                runs = list_runs(workflow) if remote else []
            except RuntimeError as e:
                runs = []
                self.log(f"runs of {workflow} not listed, tried again next time: {e}")
            for r in runs:
                if r["status"] == "completed":
                    try:
                        if copy_run(r, dest(r)):
                            self.log(f"copied {workflow} {r['repo']} {r['databaseId']}")
                    except RuntimeError as e:
                        self.log(
                            f"not copied, tried again next time: {r['repo']} {r['databaseId']}: {e}"
                        )
            if remote:
                subprocess.run(
                    [
                        "rsync",
                        "-a",
                        "--exclude",
                        ".lock",
                        f"{to}/",
                        f"{NOTES / to.name}/",
                    ],
                    check=False,
                )
        for d in sorted(p for p in DRIFT.glob("*/*") if (p / ".attempt").is_file()):
            key = f"{d.parent.name}/{d.name}/{(d / '.attempt').read_text().strip()}"
            if key in self.st["drift"]:
                continue
            sides, info, _, art = read_copy(d)
            prices = load_prices(APPS / d.parent.name / "prices.yaml")
            pairs = (
                json.loads((art / "meta.json").read_text()).get("pairs", [])
                if art and (art / "meta.json").is_file()
                else []
            )
            self.st["drift"][key] = {
                "repo": d.parent.name,
                "event": info.get("event"),
                "change": any(p.get("pair") == "change" for p in pairs),
                "week": monday(date.fromisoformat(info["created_at"][:10])).isoformat(),
                "cost": sum(
                    run_cost(r, prices)
                    for f, rs in sides.items()
                    if Path(f).stem in ("base", "candidate")
                    for r in rs
                ),
            }
        for d in sorted(
            p
            for p in [*ROOT.glob("*/*"), *ROOT.glob("smoke/*/*")]
            if (p / ".attempt").is_file()
        ):
            key = f"{d.parent.name}/{d.name}/{(d / '.attempt').read_text().strip()}"
            if key in self.st["runs"]:
                continue
            sides, info, _, _ = read_copy(d)
            prices = load_prices(APPS / d.parent.name / "prices.yaml")
            self.st["runs"][key] = {
                "session": info["display_title"].removeprefix("study "),
                "week": monday(date.fromisoformat(info["created_at"][:10])).isoformat(),
                "cost": sum(run_cost(r, prices) for rs in sides.values() for r in rs),
                "records": sum(map(len, sides.values())),
                "smoke": "smoke" in d.parts[-3:],
            }

    # 3. check

    def runs_by_session(self) -> dict:
        out = {}
        for r in sorted(self.gh_runs, key=lambda r: r["createdAt"]):
            out.setdefault(r["displayTitle"].removeprefix("study "), r)
        return out

    def refresh(self, plan: list) -> list:
        """Check newly finished sessions; queue re-records; returns the plan with states."""
        by_run = self.runs_by_session()
        new = []
        for e in plan:
            r = by_run.get(e["session"])
            o = self.st["ops"].get(e["session"])
            d = where(r) if r else None
            if (
                r
                and r["status"] == "completed"
                and (not o or o["run"] != r["databaseId"])
                and (d / ".attempt").is_file()
            ):
                new.append((r["createdAt"], e, r, d))
        for _, e, r, d in sorted(new, key=lambda x: x[0]):
            sides, _, fatal, _ = read_copy(d)
            prices = load_prices(APPS / e["repo"] / "prices.yaml")
            if e["setting"] == "chain":  # chain/<ref, / as _>/runs.jsonl per version
                refs = {
                    f"chain/{x.replace('/', '_')}/runs.jsonl": x
                    for x in e["chain"].split(",")
                }
                sides = {s: sides.get(s, []) for s in refs}
                keys = {s: f"{e['repo']}@{x}" for s, x in refs.items()}
            else:
                sides = {
                    s: rs
                    for s, rs in sides.items()
                    if Path(s).stem in ("base", "candidate")
                }
                for stem in {"base", "candidate"} - {Path(s).stem for s in sides}:
                    sides[f"missing/{stem}.jsonl"] = []
                keys = {
                    s: f"{e['repo']}@{e['old'] if Path(s).stem == 'base' else e['new']}"
                    for s in sides
                }
            o = check(sides, keys, CASES[e["setting"]], e["rounds"], self.st["hashes"])
            o["fatal"] = o["fatal"] or fatal
            records = sum(map(len, sides.values()))
            cost = sum(run_cost(x, prices) for rs in sides.values() for x in rs)
            failed = r["conclusion"] != "success" or not o["usable"]
            self.st["ops"][e["session"]] = {
                "run": r["databaseId"],
                "kind": kind(e),
                "cost": cost,
                "records": records,
                "drop": o["drop"],
                "rounds": o["rounds"],
                "usable": o["usable"],
            }
            if not o["drop"]:
                self.st["hashes"] |= o["hashes"]
            counts = " ".join(
                f"{s}: {x['records']} records, usable/round {x['usable']}, provider {x['provider']}, "
                f"version {x['version']}, retries {x['retries']}"
                for s, x in o["sides"].items()
            )
            self.log(
                f"{e['session']} run {r['databaseId']} {r['conclusion']}: {'dropped (' + o['drop'] + ')' if o['drop'] else 'kept'}, "
                f"{o['rounds']} rounds kept, ${cost:.3f}; {counts}"
            )
            self.st["fails"] = self.st["fails"] + 1 if failed else 0
            if o["fatal"]:
                self.stop(
                    f"provider credit or configuration error in {e['session']}: {o['fatal']}"
                )
            try:
                msg = failed and not records and billing(r)
            except RuntimeError as err:
                msg = None
                self.log(f"{e['session']}: annotations not read: {err}")
            if msg:
                self.stop(f"GitHub could not run {e['session']}: {msg}")
            if self.st["fails"] >= 3:
                self.stop(f"3 failed sessions in a row, the last {e['session']}")
            if (
                o["drop"]
                and not e["session"].endswith("r")
                and e["session"] + "r" not in self.st["extra"]
            ):
                self.queue(
                    e,
                    plan,
                    f"re-record of {e['session']}: {o['drop']}",
                    e["session"] + "r",
                )
        return self.states(plan)

    def states(self, plan: list) -> list:
        by_run = self.runs_by_session()
        for e in plan:
            e["state"] = state_of(e, by_run.get(e["session"]), self.st)
        return plan

    def queue(self, e: dict, plan: list, why: str, new: str | None = None) -> None:
        """Place E (or its re-record NEW) on the first free slot at the end of its window."""
        x = {**e, "session": new or e["session"]}
        live = [p for p in plan if p.get("state") not in ("cut", "held", "dropped")]
        t = free_slot(x, live, self.slot, buffer(e))
        if t is None:
            self.log(
                f"{x['session']}: no slot left in its window ({why}); the author decides"
            )
            if not new:
                self.st["held"][x["session"]] = f"{why}; no slot left in its window"
            return
        if new:
            self.st["extra"][new] = e["session"]
            plan.append(
                {
                    **x,
                    "date": t.date().isoformat(),
                    "slot": f"{t:%H:%M}",
                    "time": t,
                    "moved": True,
                    "state": "planned",
                }
            )
        else:
            e.update(date=t.date().isoformat(), slot=f"{t:%H:%M}", time=t, moved=True)
        self.st["moved"][x["session"]] = {
            "date": t.date().isoformat(),
            "slot": f"{t:%H:%M}",
            "why": why,
        }
        self.log(f"{x['session']} queued for {t:%Y-%m-%d %H:%M}: {why}")

    # 4. money

    def money(self, plan: list, apply: bool) -> dict:
        other = json.loads(OTHER.read_text()) if OTHER.is_file() else OTHER_USD
        states = {e["session"]: e["state"] for e in plan}
        m = money(plan, states, self.st, self.slot.date(), other)
        acts, weeks, periods, total = cuts(
            m["rest"], m["fixed"], m["f_left"], m["fixed_total"], m["before"]
        )
        by = {e["session"]: e for e in plan}
        for what, s, reason in acts:
            self.log(
                f"{what} {s}: {reason}"
                + (
                    " (F is not dispatched here: stop its pull requests)"
                    if s == "F"
                    else ""
                )
            )
            if not apply:
                continue
            if s == "F":
                self.st["f_cut"] = reason
            elif what == "cut":
                self.st["cut"][s] = reason
            elif what == "hold":
                self.st["held"][s] = reason
            else:
                self.queue(by[s], plan, f"moved: {reason}")
        if apply and acts:
            self.states(plan)
        return {"weeks": weeks, "periods": periods, "total": total, "acts": acts, **m}

    # 5. dispatch

    def refresh_tags(self) -> None:
        for repo in REPOS:
            refs = gh(
                "api",
                f"repos/{OWNER}/{repo}/git/matching-refs/tags/",
                "--paginate",
                "-q",
                ".[].ref",
            ).split()
            self.tags[repo] = {t.removeprefix("refs/tags/") for t in refs}
        if (
            "study/steps-base" in self.tags["receipt-intake"]
            and not self.st["steps_seen"]
        ):
            made = gh(
                "api",
                f"repos/{OWNER}/receipt-intake/commits/study/steps-base",
                "-q",
                ".commit.committer.date",
            ).strip()
            self.st["steps_seen"] = min(
                datetime.now(UTC), datetime.fromisoformat(made)
            ).isoformat()

    def missing(self, e: dict) -> list:
        refs = e["chain"].split(",") if e["chain"] else [e["old"], e["new"]]
        return sorted({x for x in refs if x not in self.tags[e["repo"]]})

    def dispatch(self, e: dict) -> int | None:
        """Start E's run and return its id. A failed start is tried again only when no run of E has appeared, so a
        lost answer does not start the session twice."""
        old, new = (
            (e["chain"].split(",")[0],) * 2 if e["chain"] else (e["old"], e["new"])
        )
        args = [
            "workflow",
            "run",
            "study.yml",
            "-R",
            f"{OWNER}/{e['repo']}",
            "--ref",
            "main",
        ]
        for k, v in (
            ("session", e["session"]),
            ("old", old),
            ("new", new),
            ("rounds", e["rounds"]),
            ("chain", e["chain"]),
        ):
            args += ["-f", f"{k}={v}"] if v else []
        since = datetime.now(UTC) - timedelta(seconds=30)
        for wait in (30, 90, 270, None):
            try:
                out = gh(*args, waits=())
            except RuntimeError as err:
                if wait is None or FINAL.search(str(err)):
                    self.log(f"{e['session']} not dispatched: {err}")
                    return None
                self.log(
                    f"{e['session']} dispatch failed, trying again in {wait} s unless its run appears: {err}"
                )
                time.sleep(wait)
                if rid := self.find(e, since, 1):
                    return rid
                continue
            if m := re.search(r"/actions/runs/(\d+)", out):
                return int(m.group(1))
            if rid := self.find(e, since, 18):
                return rid
            self.log(f"{e['session']} dispatched, but no run appeared within 3 minutes")
            return None
        return None

    def find(self, e: dict, since: datetime, tries: int) -> int | None:
        """E's run started after SINCE, looked for TRIES times 10 s apart."""
        for _ in range(tries):
            time.sleep(10)
            try:
                runs = json.loads(
                    gh(
                        "run",
                        "list",
                        "-R",
                        f"{OWNER}/{e['repo']}",
                        "--workflow",
                        "study.yml",
                        "--limit",
                        "20",
                        "--json",
                        "databaseId,displayTitle,createdAt",
                    )
                )
            except RuntimeError:
                continue
            for r in runs:
                if (
                    r["displayTitle"] == f"study {e['session']}"
                    and datetime.fromisoformat(r["createdAt"]) >= since
                ):
                    return r["databaseId"]
        return None

    def run(self, fetch_only: bool) -> None:
        if STOP.is_file():
            self.log(
                f"STOP file present ({STOP.read_text().strip()}): nothing dispatched"
            )
            return
        if self.dry:
            self.log(
                "a dry run copies nothing: the forecast uses the copies already made"
            )
        self.fetch(remote=not self.dry)
        self.gh_runs = list_runs("study.yml")
        plan = self.refresh(build(self.rows, self.st))
        if fetch_only or STOP.is_file():
            self.status(plan, self.money(plan, apply=False))
            self.save()
            return
        self.refresh_tags()
        seen = self.st["steps_seen"]
        if self.slot >= STEPS_BY and not (
            seen and datetime.fromisoformat(seen) < STEPS_BY
        ):
            for e in plan:
                if (
                    e["setting"] == "rc2"
                    and e["state"] == "planned"
                    and e["session"] not in self.st["cut"]
                ):
                    self.st["cut"][e["session"]] = (
                        "study/steps-base not on origin by 06.12.: the setting is dropped (a deviation)"
                    )
            self.states(plan)
        now = slot_of(
            datetime.now(UTC)
        )  # a dry run of a later slot leaves the slots before it to come
        for e in sorted(plan, key=lambda e: e["time"]):
            if e["state"] == "planned" and e["time"] < min(self.slot, now):
                self.queue(e, plan, "missed its slot")
        m = self.money(plan, apply=True)
        due = sorted(
            (e for e in plan if e["state"] == "planned" and e["time"] == self.slot),
            key=lambda e: (e["moved"], e["order"]),
        )
        running = [r for r in self.gh_runs if r["status"] != "completed"]
        self.status(plan, m)
        self.save()
        self.log(f"{len(due)} sessions due, {len(running)} study runs running")
        if (
            due
            and not self.dry
            and not self.chosen
            and datetime.now(UTC) - self.slot > LATE
        ):
            self.log(
                f"over {LATE.seconds // 3600} h after the slot: its sessions wait for the end of their window"
            )
            return
        if self.dry:
            self.show(plan, due, m, running)
            return
        self.loop(plan, due)

    def loop(self, plan: list, due: list) -> None:
        """Dispatch DUE back to back and wait for each run; a GitHub error waits for the next poll."""
        active, pending = {}, False
        while due or active:
            if STOP.is_file():
                due = []
            try:
                n = sum(r["status"] != "completed" for r in list_runs("study.yml"))
                busy = {
                    r["repo"]
                    for r in list_runs("drift.yml")
                    if r["status"] != "completed"
                }
                if due and self.missing(due[0]):
                    self.refresh_tags()
            except RuntimeError as err:
                self.log(f"GitHub not reachable, trying again in {POLL_S} s: {err}")
                n, busy = AT_ONCE, set(REPOS)
            chain = any(e["setting"] == "chain" for e, _ in active.values())
            while due and may_start(due[0], n, chain, busy):
                e = due.pop(0)
                if missing := self.missing(e):
                    self.queue(e, plan, f"tags not on origin: {', '.join(missing)}")
                    continue
                rid = self.dispatch(e)
                if rid is None:
                    self.st["fails"] += 1
                    if self.st["fails"] >= 3:
                        self.stop(
                            f"3 failed sessions in a row, the last {e['session']} (not dispatched)"
                        )
                        due = []
                    continue
                self.log(f"{e['session']} dispatched: run {rid} ({e['repo']})")
                active[rid] = (e, datetime.now(UTC))
                n, chain = n + 1, e["setting"] == "chain"
            self.save()
            if not due and not active and not pending:
                break
            time.sleep(
                POLL_S
            )  # also while other study runs or a drift job hold the places
            for rid, (e, t0) in list(active.items()):
                try:
                    v = json.loads(
                        gh(
                            "run",
                            "view",
                            str(rid),
                            "-R",
                            f"{OWNER}/{e['repo']}",
                            "--json",
                            "status",
                        )
                    )
                except RuntimeError as err:
                    self.log(
                        f"{e['session']} run {rid} not read, trying again in {POLL_S} s: {err}"
                    )
                    continue
                if v["status"] == "completed":
                    del active[rid]
                    pending = True
                elif datetime.now(UTC) - t0 > LONG and rid not in self.st["long"]:
                    self.st["long"].append(rid)
                    self.log(
                        f"{e['session']} run {rid} has run over {LONG.seconds // 60} min"
                    )
            if pending:
                try:
                    self.after(plan)
                    pending = False
                except RuntimeError as err:
                    self.log(
                        f"finished runs not checked, trying again in {POLL_S} s: {err}"
                    )
                due = [
                    e
                    for e in due
                    if e["session"] not in self.st["cut"]
                    and e["session"] not in self.st["held"]
                ]

    def after(self, plan: list) -> None:
        """Copy and check what finished, then forecast again."""
        self.fetch()
        self.gh_runs = list_runs("study.yml")
        self.refresh(plan)
        self.status(plan, self.money(plan, apply=not STOP.is_file()))
        self.save()

    # 6. status

    def status(self, plan: list, m: dict) -> None:
        per = defaultdict(Counter)
        for e in plan:
            per[f"{e['data']} {e['setting']}"][e["state"]] += 1
            per[f"{e['data']} {e['setting']}"]["queued"] += (
                e["state"] == "planned" and e["moved"]
            )
        weeks = {
            w.isoformat(): {
                "study_spent": round(m["spent"][w]["study"], 2),
                "drift_spent": round(m["spent"][w]["drift"], 2),
                "forecast": round(v, 2),
                "limit": WEEK_LIMIT,
            }
            for w, v in sorted(m["weeks"].items())
            if w <= monday(schedule.BUFFER["E"][-1])
        }
        upcoming = [e for e in plan if e["state"] == "planned"]
        out = {
            "updated": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
            "slot": f"{self.slot:%Y-%m-%dT%H:%M}",
            "stop": STOP.read_text().strip() if STOP.is_file() else None,
            "sessions": {k: dict(v) for k, v in sorted(per.items())},
            "weeks": weeks,
            "periods": {
                f"{k}": {"forecast": round(v, 2), "limit": PERIOD_LIMIT}
                for k, v in sorted(m["periods"].items())
                if period(schedule.WEEK1[0]) <= k <= period(schedule.BUFFER["E"][-1])
            },
            "b_to_f": {
                "spent_study": round(
                    sum(r["cost"] for r in self.st["runs"].values()), 2
                ),
                "forecast": round(m["total"], 2),
                "limit": TOTAL_LIMIT,
            },
            "estimate_per_session": {
                k: round(v, 3) for k, v in sorted(m["est"].items())
            },
            "f_cut": self.st["f_cut"],
            "cut": self.st["cut"],
            "held": self.st["held"],
            "queued": {
                e["session"]: f"{e['date']} {e['slot']}" for e in upcoming if e["moved"]
            },
            "fails_in_row": self.st["fails"],
            "missing_tags": {
                e["session"]: self.missing(e)
                for e in upcoming
                if self.tags and self.missing(e)
            },
        }
        if not self.dry:
            STATUS.write_text(json.dumps(out, indent=1, default=str) + "\n")

    def show(self, plan: list, due: list, m: dict, running: list) -> None:
        print(
            f"\nslot {self.slot:%Y-%m-%d %H:%M} UTC: {len(due)} sessions, back to back, at most {AT_ONCE} at once"
        )
        for e in due:
            refs = e["chain"] if e["chain"] else f"{e['old']} -> {e['new']}"
            miss = self.missing(e)
            print(
                f"  {e['order']:>2} {e['session']:<16} {e['repo']:<18} {refs}"
                + (f"   MISSING {', '.join(miss)}" if miss else "")
            )
        print(
            f"\nforecast per calendar week (study + drift job + F), limit ${WEEK_LIMIT:.0f}:"
        )
        for w, v in sorted(m["weeks"].items()):
            if w <= monday(schedule.BUFFER["E"][-1]):
                print(
                    f"  {w}: ${v:7.2f}   paid study ${m['spent'][w]['study']:.2f}, drift ${m['spent'][w]['drift']:.2f}"
                )
        print(
            f"periods (Anthropic, limit ${PERIOD_LIMIT:.0f}): "
            + ", ".join(
                f"from {k}: ${v:.2f}"
                for k, v in sorted(m["periods"].items())
                if period(schedule.WEEK1[0]) <= k <= period(schedule.BUFFER["E"][-1])
            )
            + f"\nB-F: ${m['total']:.2f} of ${TOTAL_LIMIT:.0f}; cuts: {m['acts'] or 'none'}"
        )
        print(
            "estimate per session: "
            + ", ".join(f"{k} ${v:.3f}" for k, v in sorted(m["est"].items()))
        )
        miss = Counter(
            t for e in plan if e["state"] == "planned" for t in self.missing(e)
        )
        print(
            f"tags missing on origin for planned sessions: {dict(sorted(miss.items())) or 'none'}"
        )
        print(
            f"study runs running now: {len(running)}; would dispatch {len(due)}, nothing dispatched"
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="print the slot's plan and the forecast, dispatch nothing",
    )
    p.add_argument("--slot", help="act as this slot, YYYY-MM-DDTHH:MM (UTC)")
    p.add_argument(
        "--fetch-only",
        action="store_true",
        help="copy and check finished runs, dispatch nothing",
    )
    p.add_argument(
        "--home",
        type=Path,
        help="the Bachelorarbeit folder with the data (default: this script's)",
    )
    a = p.parse_args()
    if a.home:
        use_home(a.home.resolve())
    now = datetime.now(UTC)
    slot = (
        datetime.fromisoformat(a.slot).replace(tzinfo=UTC) if a.slot else slot_of(now)
    )
    if f"{slot:%H:%M}" not in schedule.SLOTS:
        sys.exit(f"no slot at {slot:%H:%M}: slots are {', '.join(schedule.SLOTS)} UTC")
    if slot > now and not a.dry_run:
        sys.exit("a future slot only with --dry-run")
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / ".lock").open("w") as lock:
        if not a.dry_run:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("another dispatcher is running")
                return
        try:
            while True:
                Slot(slot, a.dry_run, bool(a.slot)).run(a.fetch_only)
                nxt = slot_of(datetime.now(UTC))
                if a.dry_run or a.fetch_only or a.slot or nxt <= slot:
                    break
                slot = nxt  # the slot outlasted the next one's start
        except Exception as err:  # systemd restarts the service, which resumes the slot
            if not a.dry_run:
                with LOG.open("a") as f:
                    f.write(
                        f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} slot {slot:%Y-%m-%dT%H:%M} crashed: {err!r}\n"
                    )
            raise


if __name__ == "__main__":
    main()
