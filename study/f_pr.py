"""Data set F (study/preregistration.md): one same-version pull request a day in workbench-support and receipt-intake,
01.-25.12.2026, run by a systemd user timer at 16:00 UTC (study/systemd/study-f.*). For each repository:

1. close each open study F pull request whose gate job has finished (never merged, the branch kept); while one still
   runs, open nothing in that repository;
2. stop after 25, after 25.12., on data/runs/study/STOP or once the dispatcher has cut F (state.json);
3. otherwise, unless one was opened today: branch study/f-N from origin/main, reword one code comment of the pipeline
   (N picks the comment and its wording, so no two requests share a version and none reuses another's runs), push and
   open the pull request "study F: same-version PR N";
4. with --wait, poll until the new jobs finish and close their pull requests.

Never merges, re-runs or retries a job. Logs to data/runs/study/f.log: time, event, repository, N, pull request, branch.

  uv run python study/f_pr.py [--dry-run] [--wait MINUTES] [--home DIR] [--work DIR]

The timer runs it from the dispatcher's clone (~/study-dispatch, set up and updated as study/dispatch.py says); --work
holds a clone of each repository, made on first use. Install:
  cp study/systemd/study-f.* ~/.config/systemd/user/ && systemctl --user daemon-reload
  systemctl --user enable --now study-f.timer
"""

import argparse
import fcntl
import json
import re
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import dispatch as d

REPOS = ("workbench-support", "receipt-intake")
TOTAL, LAST_DAY = 25, date(2026, 12, 25)
TITLE = re.compile(r"^study F: same-version PR (\d+)$")
SPENT = re.compile(r"\$(\d+\.\d+) of max_spend_usd")
BODY = "Rewords one code comment in the pipeline's source: both versions behave the same (study data set F)."
# per repository: (file, comment on origin/main, 5 rewordings); request N takes comment (N-1) % 5, wording (N-1) // 5
EDITS = {
    "workbench-support": [
        (
            "src/support_agent/agent.py",
            "# No cache_control: the gate's price table has no price for cache writes, so the cost stays exact.",
            [
                "# No cache_control: cache writes have no price in the gate's table, so the cost stays exact.",
                "# Without cache_control the cost stays exact: the gate's price table cannot price cache writes.",
                "# cache_control is left out: the gate prices no cache writes, and the cost must stay exact.",
                "# Caching stays off: the gate's price table lacks cache writes, so the cost stays exact.",
                "# No prompt caching: the gate has no price for cache writes, so it could not price them exactly.",
            ],
        ),
        (
            "src/support_agent/agent.py",
            "# who did what, in order",
            [
                "# who did what, in the order it happened",
                "# what each side did, in order",
                "# the order of who did what",
                "# who acted and how, in order",
                "# each side's actions, in order",
            ],
        ),
        (
            "src/support_agent/gate_program.py",
            "# SDK retries are off and a failed call ends the run, so each call gets one try",
            [
                "# SDK retries are off and a failed call ends the run: one try per call",
                "# one try per call: SDK retries are off and a failed call ends the run",
                "# the SDK does not retry, and a failed call ends the run, so every call is tried once",
                "# each call is tried once: no SDK retries, and a failed call ends the run",
                "# SDK retries stay off; a failed call ends the run, so a call gets a single try",
            ],
        ),
        (
            "src/support_agent/world.py",
            "# 15 and 15.0 must store alike",
            [
                "# 15 and 15.0 must be stored the same",
                "# store 15 and 15.0 alike",
                "# so that 15 and 15.0 store alike",
                "# 15 and 15.0 must store as one value",
                "# 15 and 15.0 must end up the same",
            ],
        ),
        (
            "src/support_agent/agent.py",
            "# append only: the API ties thinking blocks to the history before them",
            [
                "# append only: thinking blocks are tied to the history before them",
                "# only appended: the API ties thinking blocks to the earlier history",
                "# never rewritten: the API binds thinking blocks to the history before them",
                "# append only, since the API ties thinking blocks to what came before",
                "# append-only: the API links thinking blocks to the history that precedes them",
            ],
        ),
    ],
    "receipt-intake": [
        (
            "src/sroie_example/pipeline.py",
            "# effort from the config, the answer's schema from here",
            [
                "# effort comes from the config, the answer's schema from here",
                "# the config sets the effort, this module the answer's schema",
                "# effort from the config; the answer's schema is set here",
                "# the effort is the config's, the answer's schema this file's",
                "# the config gives the effort, this file the answer's schema",
            ],
        ),
        (
            "src/sroie_example/pipeline.py",
            "# No cache_control: the gate's price table has no price for cache writes.",
            [
                "# No cache_control: cache writes have no price in the gate's table.",
                "# cache_control is left out: the gate's price table cannot price cache writes.",
                "# No prompt caching: the gate has no price for cache writes.",
                "# Caching stays off: cache writes are not in the gate's price table.",
                "# Without cache_control: the gate's prices do not cover cache writes.",
            ],
        ),
        (
            "src/sroie_example/pipeline.py",
            "# part of output_tokens",
            [
                "# counted in output_tokens",
                "# included in output_tokens",
                "# a share of output_tokens",
                "# already in output_tokens",
                "# inside output_tokens",
            ],
        ),
        (
            "src/sroie_example/pipeline.py",
            "# a refusal or an answer cut at max_tokens scores nothing",
            [
                "# a refusal or an answer cut off at max_tokens scores nothing",
                "# nothing is scored for a refusal or an answer cut at max_tokens",
                "# a refusal, or an answer stopped at max_tokens, scores nothing",
                "# no score for a refusal or for an answer cut at max_tokens",
                "# refusals and answers cut at max_tokens score nothing",
            ],
        ),
        (
            "src/sroie_example/pipeline.py",
            "# max_retries=0: the gate retries and counts each retry",
            [
                "# max_retries=0: the gate does the retries and counts each",
                "# max_retries=0: retries are the gate's, and it counts each one",
                "# max_retries=0, as the gate retries and counts every retry",
                "# max_retries=0: the gate handles retries and counts them",
                "# max_retries=0: each retry is the gate's, and the gate counts it",
            ],
        ),
    ],
}


def edit(repo: str, n: int, text: str) -> str:
    """TEXT of request N's file with its comment reworded; raises if the comment is not there exactly once."""
    _, old, new = rotation(repo, n)
    if text.count(old) != 1:
        raise ValueError(f"{repo}: the comment of request {n} is not in its file once")
    return text.replace(old, new)


def rotation(repo: str, n: int) -> tuple[str, str, str]:
    """(file, old comment, new comment) of request N (1-based)."""
    path, old, words = EDITS[repo][(n - 1) % len(EDITS[repo])]
    return path, old, words[(n - 1) // len(EDITS[repo])]


def plan(prs: list[dict], gates: dict, today: date, stop: str | None) -> list:
    """What to do in one repository. PRS: its study F pull requests (n, number, state, created); GATES: pull request
    number -> its gate job, "finished", "running" or "not started"; STOP: why F stops, if it does. Returns
    [("close", pr)...] then one of ("open", n), ("wait", why), ("skip", why), ("done", why)."""
    acts = []
    for pr in prs:
        if pr["state"] != "OPEN":
            continue
        if gates.get(pr["number"]) != "finished":
            return [
                (
                    "wait",
                    f"request {pr['n']} (#{pr['number']}): gate job {gates.get(pr['number'], 'not started')}",
                )
            ]
        acts.append(("close", pr))
    n = max((pr["n"] for pr in prs), default=0) + 1
    if n > TOTAL:
        return [*acts, ("done", f"{TOTAL} requests opened")]
    if stop:
        return [*acts, ("done", stop)]
    if today > LAST_DAY:
        return [*acts, ("done", f"the window ended on {LAST_DAY}")]
    if any(pr["created"] == today for pr in prs):
        return [*acts, ("skip", "one opened today")]
    return [*acts, ("open", n)]


# --- GitHub, git and the log ---


def log(line: str) -> None:
    line = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} {line}"
    print(line, flush=True)
    with (d.ROOT / "f.log").open("a") as f:
        f.write(line + "\n")


def git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), *args], capture_output=True, text=True, check=True
    ).stdout


def study_prs(repo: str) -> list[dict]:
    fields = "number,title,state,headRefName,headRefOid,createdAt,url"
    out = []
    for p in json.loads(
        d.gh(
            "pr",
            "list",
            "-R",
            f"{d.OWNER}/{repo}",
            "--state",
            "all",
            "--limit",
            "500",
            "--json",
            fields,
        )
    ):
        m = TITLE.match(p["title"])
        if m:
            created = datetime.fromisoformat(p["createdAt"])
            out.append({**p, "n": int(m[1]), "created": created.astimezone(UTC).date()})
    return sorted(out, key=lambda p: p["n"])


def gate_job(repo: str, sha: str) -> tuple[str, int | None]:
    """The state of the ci workflow's pull request run for SHA and its run id."""
    runs = json.loads(
        d.gh(
            "run", "list", "-R", f"{d.OWNER}/{repo}", "--workflow", "ci.yml", "--commit", sha,
            "--event", "pull_request", "--json", "databaseId,status",
        )
    )  # fmt: skip
    if not runs:
        return "not started", None
    if any(r["status"] != "completed" for r in runs):
        return "running", runs[0]["databaseId"]
    return "finished", runs[0]["databaseId"]


def spent(repo: str, number: int) -> str:
    """USD the gate's comment says the job spent, or "?"; nothing else of the comment is read."""
    bodies = json.loads(
        d.gh(
            "api",
            f"repos/{d.OWNER}/{repo}/issues/{number}/comments",
            "--jq",
            "[.[].body]",
        )
    )
    found = [m[1] for b in bodies for m in [SPENT.search(b)] if m]
    return f"${found[-1]}" if found else "?"


def open_pr(repo: str, n: int, clone: Path) -> dict:
    if not clone.is_dir():
        clone.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "-q", f"https://github.com/{d.OWNER}/{repo}.git", str(clone)], check=True
        )  # fmt: skip
    branch = f"study/f-{n}"
    git(clone, "fetch", "-q", "origin")
    git(clone, "checkout", "-q", "-f", "-B", branch, "origin/main")
    path = clone / rotation(repo, n)[0]
    path.write_text(edit(repo, n, path.read_text()))
    git(clone, "commit", "-q", "-am", "docs: reword a comment in the pipeline")
    # -f: only a branch left by a call that failed before its pull request has this name
    git(clone, "push", "-q", "-f", "origin", branch)
    url = d.gh(
        "pr", "create", "-R", f"{d.OWNER}/{repo}", "--base", "main", "--head", branch,
        "--title", f"study F: same-version PR {n}", "--body", BODY, waits=(),
    ).strip().splitlines()[-1]  # fmt: skip
    sha = git(clone, "rev-parse", "HEAD").strip()
    return {
        "n": n,
        "number": int(url.rsplit("/", 1)[1]),
        "headRefName": branch,
        "headRefOid": sha,
        "url": url,
    }


def close(repo: str, pr: dict, run_id) -> None:
    cost = spent(repo, pr["number"])
    d.gh("pr", "close", str(pr["number"]), "-R", f"{d.OWNER}/{repo}")
    log(
        f"closed {repo} n={pr['n']} pr={pr['number']} branch={pr['headRefName']} run={run_id} spent={cost}"
    )


def stop_reason() -> str | None:
    if d.STOP.exists():
        return f"{d.STOP} exists"
    st = json.loads(d.STATE.read_text()) if d.STATE.is_file() else {}
    return f"the dispatcher cut F: {st['f_cut']}" if st.get("f_cut") else None


def step(repo: str, work: Path, dry: bool) -> dict | None:
    """One repository's day; returns the pull request it opened."""
    prs = study_prs(repo)
    jobs = {
        p["number"]: gate_job(repo, p["headRefOid"])
        for p in prs
        if p["state"] == "OPEN"
    }
    acts = plan(
        prs, {k: v[0] for k, v in jobs.items()}, datetime.now(UTC).date(), stop_reason()
    )
    opened = None
    for what, x in acts:
        if dry:
            print(repo, what, x["n"] if what == "close" else x)
        elif what == "close":
            close(repo, x, jobs[x["number"]][1])
        elif what == "open":
            opened = open_pr(repo, x, work / repo)
            log(
                f"opened {repo} n={x} pr={opened['number']} branch={opened['headRefName']} {opened['url']}"
            )
        else:
            log(f"{what} {repo}: {x}")
    return opened


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--dry-run", action="store_true", help="print what would be done")
    a.add_argument(
        "--wait",
        type=float,
        default=0,
        help="minutes to wait for the new jobs, then close their requests",
    )
    a.add_argument(
        "--home",
        type=Path,
        help="the Bachelorarbeit folder (default: this clone's parent)",
    )
    a.add_argument(
        "--work",
        type=Path,
        default=Path.home() / "study-f",
        help="clones of the repositories",
    )
    args = a.parse_args()
    if args.home:
        d.use_home(args.home)
    args.work.mkdir(parents=True, exist_ok=True)
    with (args.work / "f_pr.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another call is running")
            return
        opened, failed = {}, False
        for repo in REPOS:
            try:
                if pr := step(repo, args.work, args.dry_run):
                    opened[repo] = pr
            except Exception as e:  # noqa: BLE001 - the other repository still gets its day
                log(f"error {repo}: {type(e).__name__}: {str(e)[-300:]}")
                failed = True
        until = time.monotonic() + args.wait * 60
        while opened and time.monotonic() < until:
            time.sleep(d.POLL_S)
            for repo, pr in list(opened.items()):
                try:
                    state, run_id = gate_job(repo, pr["headRefOid"])
                    if state == "finished":
                        close(repo, pr, run_id)
                        del opened[repo]
                except Exception as e:  # noqa: BLE001 - tried again; the next day closes it otherwise
                    print(f"{repo}: {type(e).__name__}: {str(e)[-300:]}", flush=True)
    if failed:
        sys.exit(1)  # systemd calls it again; what is done is not done twice


if __name__ == "__main__":
    main()
