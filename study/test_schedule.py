from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

import pytest
import schedule as s

CSV = Path(__file__).with_name("schedule.csv")


@pytest.fixture(scope="module")
def rows():
    return s.schedule()


def when(r):
    return datetime.fromisoformat(f"{r['date']}T{r['slot']}")


def pools(rows):
    out = defaultdict(list)
    for r in rows:
        out[r["data"], r["setting"], r["change"]].append(r)
    return out


def test_committed_csv_is_the_generators(rows, tmp_path):
    s.write(rows, tmp_path / "s.csv")
    assert (tmp_path / "s.csv").read_text() == CSV.read_text()
    assert s.read(CSV) == rows


def test_counts(rows):
    assert Counter(r["data"] for r in rows) == {"B": 176, "C": 16, "D": 4, "E": 84}
    assert all(len(p) == 4 for p in pools(rows).values())
    per = Counter((d, st) for d, st, _ in pools(rows))
    assert per == {
        ("B", "solo"): 16,
        ("B", "chat"): 8,
        ("B", "rc1"): 10,
        ("B", "rc2"): 6,
        ("B", "tel"): 4,
        ("C", "solo"): 4,
        ("D", "chain"): 1,
        ("E", "solo"): 7,
        ("E", "chat"): 4,
        ("E", "rc1"): 5,
        ("E", "rc2"): 3,
        ("E", "tel"): 2,
    }
    assert not [r for r in rows if r["change"] == "S16"]
    assert len({r["session"] for r in rows}) == len(rows)


def test_four_distinct_days_and_numbers(rows):
    for (data, _, _), p in pools(rows).items():
        assert len({r["date"] for r in p}) == 4
        assert sorted(r["n"] for r in p) == (
            [5, 6, 7, 8] if data == "C" else [1, 2, 3, 4]
        )
        assert [r["n"] for r in sorted(p, key=when)] == sorted(r["n"] for r in p)


def test_slots_in_turn(rows):
    by_change = defaultdict(list)
    for r in rows:
        by_change[r["data"] == "E", r["setting"], r["change"]].append(r)
    for p in by_change.values():
        k = {r["n"]: s.SLOTS.index(r["slot"]) for r in p}
        assert all(k[n] == (k[min(k)] + n - min(k)) % 3 for n in k)


def test_windows(rows):
    d = {r["session"]: date.fromisoformat(r["date"]) for r in rows}
    for r in rows:
        day = d[r["session"]]
        if r["data"] == "E":
            assert day in s.WEEK_E
        elif r["data"] in ("C", "D") or r["setting"] == "rc2":
            assert day in (s.WEEK1 if r["data"] == "D" else s.WEEK2)
        else:
            assert day in (s.WEEK1 if r["n"] <= 2 else s.WEEK2)
    assert (
        min(rows, key=when)["date"] == "2026-12-02"
        and min(rows, key=when)["slot"] == "07:00"
    )
    assert not {r["date"] for r in rows} & {
        x.isoformat() for b in s.BUFFER.values() for x in b
    }


def test_balance(rows):
    for window in (s.WEEK1, s.WEEK2, s.WEEK_E):
        sub = [r for r in rows if date.fromisoformat(r["date"]) in window]
        cells = Counter((r["date"], r["slot"]) for r in sub)
        assert len(cells) == 15 and max(cells.values()) - min(cells.values()) <= 1
        for setting in {r["setting"] for r in sub}:
            per_slot = Counter(r["slot"] for r in sub if r["setting"] == setting)
            assert (
                max(per_slot.values()) - min(per_slot.get(k, 0) for k in s.SLOTS) <= 2
            )


def test_order_within_slot(rows):
    cells = defaultdict(list)
    for r in rows:
        cells[r["date"], r["slot"]].append(r["order"])
    assert all(sorted(o) == list(range(1, len(o) + 1)) for o in cells.values())


def test_refs(rows):
    for r in rows:
        assert r["repo"] == s.REPO[r["setting"]] and r["rounds"] == 5
        if r["setting"] == "chain":
            assert r["chain"].split(",") == ["drift/base"] + [
                f"study/V{i}" for i in range(1, 6)
            ]
            assert r["session"].startswith("D-chain-") and not r["old"]
        elif r["change"] == "AA":
            assert r["old"] == r["new"] == s.RELEASE[r["setting"]]
        elif r["change"] in ("S12", "R09"):
            assert (r["old"], r["new"]) == (f"study/{r['change']}-old", "drift/base")
        else:
            new = (
                f"study/chat-{r['change']}"
                if r["setting"] == "chat"
                else f"study/{r['change']}"
            )
            assert (r["old"], r["new"]) == (s.RELEASE[r["setting"]], new)
    assert s.session_id("C", "solo", "S03", 5) == "C-S03-solo-5"
