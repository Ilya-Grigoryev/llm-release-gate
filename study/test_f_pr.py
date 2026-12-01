from datetime import date

import f_pr as f
import pytest

TODAY = date(2026, 12, 2)


def pr(n, state="CLOSED", day=date(2026, 12, 1)):
    return {"n": n, "number": 100 + n, "state": state, "created": day}


@pytest.mark.parametrize("repo", f.REPOS)
def test_rotation(repo):
    files = {}
    for path, old, _ in f.EDITS[repo]:
        files[path] = files.get(path, "import os\n") + f"x = 1  {old}\n"
    seen = set()
    for n in range(1, f.TOTAL + 1):
        path, old, new = f.rotation(repo, n)
        out = f.edit(repo, n, files[path])
        changed = [
            (a, b)
            for a, b in zip(files[path].splitlines(), out.splitlines(), strict=True)
            if a != b
        ]
        assert changed == [(f"x = 1  {old}", f"x = 1  {new}")] and new.startswith("# ")
        assert n == f.TOTAL or f.rotation(repo, n + 1)[1] != old  # the next differs
        seen.add((path, out))
    assert len(seen) == f.TOTAL  # no two requests share a version
    with pytest.raises(ValueError):
        f.edit(repo, 1, "import os\n")


def test_plan_opens_the_next():
    assert f.plan([], {}, TODAY, None) == [("open", 1)]
    done = pr(1, "OPEN")
    assert f.plan([done], {101: "finished"}, TODAY, None) == [
        ("close", done),
        ("open", 2),
    ]


@pytest.mark.parametrize("gate", ["running", "not started", None])
def test_plan_refuses_while_the_job_runs(gate):
    gates = {101: gate} if gate else {}
    [(what, why)] = f.plan([pr(1, "OPEN")], gates, TODAY, None)
    assert what == "wait" and "request 1 (#101)" in why


def test_plan_stops():
    last = pr(25, "OPEN")
    assert f.plan([last], {125: "finished"}, TODAY, None) == [
        ("close", last),
        ("done", "25 requests opened"),
    ]
    assert f.plan([pr(3)], {}, TODAY, "cut")[-1] == ("done", "cut")
    assert f.plan([pr(3)], {}, date(2026, 12, 26), None)[-1][0] == "done"
    assert f.plan([pr(3, day=TODAY)], {}, TODAY, None) == [("skip", "one opened today")]
