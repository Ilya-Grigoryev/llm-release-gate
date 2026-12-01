import json
import subprocess
from datetime import UTC, date, datetime, timedelta

import dispatch as d
import pytest

W1, W2, W3 = date(2026, 11, 30), date(2026, 12, 7), date(2026, 12, 14)


def cuts(*a):  # the limits these cases were written for
    return d.cuts(*a, week_limit=150, total_limit=301, period_limit=450)


def rec(
    case,
    rep,
    error=None,
    score=1.0,
    h="h-old",
    model="claude-haiku-5-5",
    asked="claude-haiku-5-5",
):
    return {
        "case": case,
        "rep": rep,
        "error": error,
        "score": None if error else score,
        "config_hash": h,
        "model": model,
        "requested_model": asked,
        "retries": 0,
    }


def side(n=10, rounds=5, **kw):
    return [rec(f"c{i}", t, **kw) for t in range(rounds) for i in range(n)]


def test_slot_of():
    t = lambda s: datetime.fromisoformat(s).replace(tzinfo=UTC)
    assert d.slot_of(t("2026-12-02T06:59")) == t("2026-12-01T19:00")
    assert d.slot_of(t("2026-12-02T07:00")) == t("2026-12-02T07:00")
    assert d.slot_of(t("2026-12-02T18:59")) == t("2026-12-02T13:00")
    assert d.slot_of(t("2026-12-02T23:30")) == t("2026-12-02T19:00")


def test_drift_plan():
    p = d.drift_plan()
    assert sum(p.values()) == 4 * 42 + 12
    assert p["telecom-support", False, W1] == 2  # Mon 30.11., Thu 03.12.


def test_clean_session_kept():
    o = d.check(
        {"b": side(), "c": side(h="h-new")}, {"b": "old", "c": "new"}, 10, 5, {}
    )
    assert o["drop"] is None and o["rounds"] == 5 and o["usable"] == 100
    assert o["hashes"] == {"old": "h-old", "new": "h-new"}
    assert o["sides"]["b"]["usable"] == [10] * 5


def test_one_bad_round_is_kept_two_are_dropped():
    bad = [
        r for r in side() if not (r["rep"] == 2 and r["case"] in ("c0", "c1"))
    ]  # 2 of 10 missing
    o = d.check({"b": bad, "c": side()}, {}, 10, 5, {})
    assert o["rounds"] == 4 and o["drop"] is None
    worse = [r for r in bad if not (r["rep"] == 3 and r["case"] in ("c0", "c1"))]
    o = d.check({"b": side(), "c": worse}, {}, 10, 5, {})
    assert o["rounds"] == 3 and o["drop"] == "3 of 5 rounds kept"


def test_provider_errors_drop_rounds_version_errors_do_not():
    rs = side()
    for r in rs[:2]:  # round 0, cases c0, c1
        r.update(error="Retryable: exit 75: overloaded", score=None)
    o = d.check({"b": rs, "c": side()}, {}, 10, 5, {})
    assert o["rounds"] == 4 and o["sides"]["b"]["provider"] == 2
    rs = side()
    for r in rs[:10]:
        r.update(error="ValueError: answer is not JSON", score=None)
    o = d.check({"b": rs, "c": side()}, {}, 10, 5, {})
    assert o["rounds"] == 5 and o["sides"]["b"]["version"] == 10 and o["drop"] is None


def test_one_case_in_ten_is_not_more_than_ten_percent():
    rs = [r for r in side() if (r["case"], r["rep"]) != ("c0", 0)]
    assert d.check({"b": rs, "c": side()}, {}, 10, 5, {})["rounds"] == 5


def test_missing_side_and_no_usable_record():
    o = d.check({"b": side(), "c": []}, {}, 10, 5, {})
    assert o["rounds"] == 0 and o["drop"].startswith("0 of 5")
    o = d.check({"b": [], "c": []}, {}, 10, 5, {})
    assert o["drop"].startswith("no usable record")


def test_config_hash_rules():
    known = {"old": "h-old"}
    assert d.check(
        {"b": side(h="h-x"), "c": side()}, {"b": "old", "c": "new"}, 10, 5, known
    )["drop"]
    aa = d.check(
        {"b": side(), "c": side(h="h-new")}, {"b": "old", "c": "old"}, 10, 5, {}
    )
    assert "config hash" in aa["drop"]
    mixed = side()[:25] + side(h="h-2")[25:]
    assert (
        "2 config hashes" in d.check({"b": mixed, "c": side()}, {}, 10, 5, {})["drop"]
    )


def test_model_rule():
    o = d.check({"b": side(), "c": side(model="claude-haiku-5-5-2027")}, {}, 10, 5, {})
    assert o["drop"].startswith("model claude-haiku-5-5")
    s12 = {
        "b": side(asked="claude-sonnet-5-5", model="claude-sonnet-5-5"),
        "c": side(model="x"),
    }
    assert (
        d.check(s12, {}, 10, 5, {})["drop"] is None
    )  # different names asked: by design


def test_fatal():
    rs = side()
    rs[0].update(error="Fatal: exit 78: credit balance is too low", score=None)
    assert d.check({"b": rs, "c": side()}, {}, 10, 5, {})["fatal"].startswith("Fatal")
    assert d.check({"b": side(), "c": side()}, {}, 10, 5, {})["fatal"] is None


def row(session, week, cost, data="B", setting="solo", change="S01", nxt=None, day=0):
    t = datetime(week.year, week.month, week.day, 7, tzinfo=UTC) + timedelta(days=day)
    return {
        "session": session,
        "week": week,
        "cost": cost,
        "data": data,
        "setting": setting,
        "change": change,
        "next": nxt,
        "time": t,
    }


def test_cuts_none_when_it_fits():
    acts, weeks, _, total = cuts([row("a", W1, 10)], {W1: 100}, {W1: 5}, 50)
    assert acts == [] and weeks[W1] == 115 and total == 65


def test_cuts_f_first_then_s12():
    rest = [row("s12", W1, 20, change="S12"), row("a", W1, 10)]
    acts, weeks, *_ = cuts(rest, {W1: 122}, {W1: 5, W2: 6}, 0)
    assert (
        acts[0][:2] == ("cut", "F") and acts[1][:2] == ("cut", "s12") and len(acts) == 2
    )
    assert weeks[W1] == 132


def test_e_chat_only_when_it_helps():
    rest = [row("e", W3, 20, data="E", setting="chat"), row("a", W1, 40, nxt=W2)]
    acts, weeks, *_ = cuts(rest, {W1: 120, W2: 50, W3: 50}, {}, 0)
    assert ("move", "a") == acts[0][:2] and len(acts) == 1 and weeks[W2] == 90
    acts, *_ = cuts(rest, {W1: 100, W3: 140}, {}, 0)
    assert [a[:2] for a in acts] == [("cut", "e")]


def test_move_latest_first_then_hold():
    rest = [row("a", W1, 20, nxt=W2), row("b", W1, 20, nxt=W2, day=1), row("c", W2, 20)]
    acts, weeks, *_ = cuts(rest, {W1: 125, W2: 100}, {}, 0)
    assert [a[:2] for a in acts] == [("move", "b")] and (weeks[W1], weeks[W2]) == (
        145,
        140,
    )
    acts, weeks, *_ = cuts(
        rest, {W1: 135, W2: 115}, {}, 0
    )  # week 2 cannot take one: hold until week 1 fits
    assert [a[:2] for a in acts] == [("hold", "b"), ("hold", "a")] and weeks[W1] == 135
    acts, *_ = cuts([row("x", W2, 20), row("y", W2, 20, day=1)], {W2: 120}, {}, 0)
    assert [a[:2] for a in acts] == [
        ("hold", "y")
    ]  # week 2 has no next week in its window


def test_total_over_holds_the_latest():
    rest = [row("a", W1, 30), row("b", W2, 30), row("c", W3, 30)]
    acts, _, _, total = cuts(rest, {}, {}, 230)
    assert [a[:2] for a in acts] == [("hold", "c")] and total == 290


@pytest.fixture
def plan():
    e = lambda s, day, slot, **kw: {
        "session": s,
        "data": "B",
        "setting": "solo",
        "change": "S01",
        "date": day,
        "slot": slot,
        **kw,
    }
    return [
        e("B-S01-solo-3", "2026-12-12", "07:00"),
        e("x", "2026-12-12", "13:00", change="S02"),
    ]


def test_free_slot(plan):
    after = datetime(2026, 12, 11, 19, tzinfo=UTC)
    me = {**plan[0], "session": "B-S01-solo-1r"}
    t = d.free_slot(me, plan, after, d.schedule.BUFFER["B"])
    assert t == datetime(
        2026, 12, 13, 7, tzinfo=UTC
    )  # 12.12. holds another session of S01
    other = {**plan[1], "change": "S03", "session": "y"}
    assert d.free_slot(other, plan, after, d.schedule.BUFFER["B"]) == datetime(
        2026, 12, 12, 19, tzinfo=UTC
    )
    late = datetime(2026, 12, 13, 19, tzinfo=UTC)
    assert d.free_slot(me, plan, late, d.schedule.BUFFER["B"]) is None


def test_state_of():
    st = {
        "cut": {"a": "r"},
        "held": {},
        "ops": {"k": {"run": 1, "drop": None}, "x": {"run": 2, "drop": "no"}},
    }
    run = lambda i, s="completed": {"databaseId": i, "status": s}
    assert d.state_of({"session": "a"}, None, st) == "cut"
    assert d.state_of({"session": "p"}, None, st) == "planned"
    assert d.state_of({"session": "k"}, run(1, "in_progress"), st) == "running"
    assert d.state_of({"session": "k"}, run(1), st) == "kept"
    assert d.state_of({"session": "x"}, run(2), st) == "dropped"
    assert d.state_of({"session": "k"}, run(3), st) == "finished"


def test_money_estimates_and_f():
    st = {
        "runs": {"r/1/1": {"week": "2026-11-30", "cost": 2.0}},
        "ops": {"B-S01-solo-1": {"kind": "solo", "cost": 1.0, "records": 530}},
        "drift": {},
        "f_cut": None,
    }
    e = lambda s, day, **kw: {
        "session": s,
        "data": "B",
        "setting": "solo",
        "change": "S01",
        **kw,
    }
    plan = [
        e("B-S01-solo-2", 0, time=datetime(2026, 12, 4, 7, tzinfo=UTC)),
        e("B-S12-solo-2", 0, change="S12", time=datetime(2026, 12, 9, 7, tzinfo=UTC)),
    ]
    states = {"B-S01-solo-2": "planned", "B-S12-solo-2": "planned"}
    m = d.money(plan, states, st, date(2026, 12, 2), {"2026-11-14": 40.0})
    assert [r["cost"] for r in m["rest"]] == [
        1.0,
        d.EST["solo-sonnet"],
    ]  # the mean so far, else the estimate
    assert m["rest"][0]["next"] == W2 and m["rest"][1]["next"] is None
    assert m["fixed_total"] == pytest.approx(2.0 + d.F_USD / 25)  # F's 01.12.
    assert m["f_left"][W1] == pytest.approx(5 * d.F_USD / 25)
    assert m["fixed"][W1] > 2.0 + d.F_USD / 25  # the drift job's forecast is in
    assert (
        m["before"][date(2026, 11, 14)] > 40.0
    )  # other spend plus the drift job before this week


def test_may_start():
    pair, chain = {"setting": "solo", "repo": "wb"}, {"setting": "chain", "repo": "wb"}
    assert d.may_start(pair, 2, False, set()) and not d.may_start(pair, 3, False, set())
    assert not d.may_start(chain, 1, False, set()) and d.may_start(
        chain, 0, False, set()
    )
    assert not d.may_start(pair, 1, True, set())
    assert not d.may_start(pair, 0, False, {"wb"}) and d.may_start(
        pair, 0, False, {"rc"}
    )


def test_period():
    assert d.period(date(2026, 12, 13)) == date(2026, 11, 14)
    assert d.period(date(2026, 12, 14)) == date(2026, 12, 14)
    assert d.period(date(2027, 1, 4)) == date(2026, 12, 14)


def test_period_over_cuts_and_holds_but_does_not_move():
    p1 = date(2026, 11, 14)
    rest = [row("s12", W2, 20, change="S12"), row("a", W1, 30, nxt=W2)]
    acts, _, periods, _ = cuts(rest, {W1: 100, W2: 100}, {}, 0, {p1: 230})
    assert [a[:2] for a in acts] == [
        ("cut", "s12"),
        ("hold", "a"),
    ]  # a move within the period does not help
    assert periods[p1] == 430 and "period from 2026-11-14" in acts[0][2]
    acts, _, periods, _ = cuts(rest, {W1: 100, W2: 100}, {}, 0, {p1: 180})
    assert acts == [] and periods[p1] == 430


def done(rc, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def test_gh_retries_transient_errors_only(monkeypatch):
    answers = iter(
        [subprocess.TimeoutExpired("gh", 1), done(1, err="HTTP 502"), done(0, "ok")]
    )

    def run(*a, **k):
        x = next(answers)
        if isinstance(x, Exception):
            raise x
        return x

    monkeypatch.setattr(d.subprocess, "run", run)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    assert d.gh("api", "x") == "ok"
    tries = []
    monkeypatch.setattr(
        d.subprocess,
        "run",
        lambda *a, **k: tries.append(1) or done(1, err="HTTP 404: Not Found"),
    )
    with pytest.raises(RuntimeError):
        d.gh("api", "x")
    assert len(tries) == 1


@pytest.fixture
def home(tmp_path):
    d.use_home(tmp_path)
    d.ROOT.mkdir(parents=True)
    yield tmp_path
    d.use_home(d.HERE.parent.parent)


def test_dispatch_does_not_start_a_session_twice(home, monkeypatch):
    calls = []

    def gh(*args, waits=()):
        calls.append(args[:2])
        if args[:2] == ("workflow", "run"):
            raise RuntimeError("gh workflow run study.yml: connection reset")
        return json.dumps(
            [
                {
                    "databaseId": 7,
                    "displayTitle": "study B-S01-solo-1",
                    "createdAt": "2099-01-01T00:00:00Z",
                }
            ]
        )

    monkeypatch.setattr(d, "gh", gh)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    s = d.Slot(datetime(2026, 12, 2, 7, tzinfo=UTC), dry=False)
    e = {
        "session": "B-S01-solo-1",
        "repo": "workbench-support",
        "old": "drift/base",
        "new": "study/S01",
    }
    assert s.dispatch({**e, "rounds": 5, "chain": ""}) == 7
    assert calls.count(("workflow", "run")) == 1
    assert (
        "dispatch failed"
        in (home / "llm-release-gate/data/runs/study/dispatch.log").read_text()
    )
