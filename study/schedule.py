"""Schedule of the main pools B-E (study/preregistration.md, "Schedule"), written to study/schedule.csv.

Every change gets 4 sessions on 4 distinct days; session n of a change runs in slot (r + n - 1) mod 3 of 07:00, 13:00,
19:00 UTC, so a change's sessions take the slots in turn (C continues B's turn with n = 5-8). Week 1 (02.-06.12.)
holds sessions 1-2 of every B change but the two-call receipts, and D; week 2 (07.-11.12.) sessions 3-4, C and the
two-call receipts; E falls in 14.-18.12. The last two days of each window (12.-13.12., 19.-20.12.) are left free for
re-recorded, missed and moved sessions. Changes are drawn in a random order (seed 20261201) and placed one by one where
the slots are least loaded, overall and by setting; within a slot, sessions run in the drawn order.

Settings: solo (support agent alone), chat (simulated user), rc1 (receipts, one call), rc2 (receipts, two calls), tel
(telecom), chain (D). Session id: <data>-<change or AA>-<setting>-<n>, D-chain-<n>; a re-recorded session adds `r`.

  uv run python study/schedule.py [OUT]
"""

import csv
import random
import sys
from collections import Counter
from datetime import date, timedelta
from itertools import combinations, product
from pathlib import Path

SEED = 20261201
SLOTS = ("07:00", "13:00", "19:00")
ROUNDS = 5


def days(first: date, n: int) -> list[date]:
    return [first + timedelta(i) for i in range(n)]


WEEK1 = days(
    date(2026, 12, 2), 5
)  # revised 30.11.2026: the first session is 02.12., not 01.12.
WEEK2 = days(date(2026, 12, 7), 5)
WEEK_E = days(date(2026, 12, 14), 5)
BUFFER = {
    "B": days(date(2026, 12, 12), 2),
    "E": days(date(2026, 12, 19), 2),
}  # B, C and D share B's
REPO = {
    "solo": "workbench-support",
    "chat": "workbench-support",
    "chain": "workbench-support",
    "rc1": "receipt-intake",
    "rc2": "receipt-intake",
    "tel": "telecom-support",
}
RELEASE = {
    "solo": "drift/base",
    "chat": "study/chat-base",
    "rc1": "drift/base",
    "rc2": "study/steps-base",
    "tel": "drift/base",
}
CHAIN = "drift/base," + ",".join(f"study/V{i}" for i in range(1, 6))
B = {
    "solo": ["AA"]
    + [f"S{i:02}" for i in range(1, 16)],  # S16 waits for the author's approval
    "chat": ["AA", "S03", "S05", "S06", "S08", "S09", "S11", "S13"],
    "rc1": ["AA"] + [f"R{i:02}" for i in range(1, 10)],
    "rc2": ["AA"] + [f"Q{i:02}" for i in range(1, 6)],
    "tel": [f"T{i:02}" for i in range(1, 5)],
}
C = ["S03", "S06", "S09", "S11"]
E = {
    "solo": ["AA", "S03", "S05", "S06", "S09", "S11", "S13"],
    "chat": ["AA", "S05", "S06", "S13"],
    "rc1": ["AA", "R01", "R02", "R04", "R07"],
    "rc2": ["AA", "Q01", "Q03"],
    "tel": ["T01", "T02"],
}
COLUMNS = (
    "session",
    "data",
    "setting",
    "repo",
    "change",
    "n",
    "old",
    "new",
    "chain",
    "rounds",
    "date",
    "slot",
    "order",
)


def refs(setting: str, change: str) -> tuple[str, str]:
    """Old and new tag of a change; A/A runs the release against itself; S12 and R09 go from Sonnet to the release."""
    release = RELEASE[setting]
    if change == "AA":
        return release, release
    if change in ("S12", "R09"):
        return f"study/{change}-old", release
    return release, f"study/chat-{change}" if setting == "chat" else f"study/{change}"


def session_id(data: str, setting: str, change: str, n: int) -> str:
    return f"D-chain-{n}" if data == "D" else f"{data}-{change}-{setting}-{n}"


def units() -> tuple[list[dict], list[dict]]:
    """The changes to place, B-D and E, each with its parts: (data, session numbers, days of its window)."""
    bd = []
    for setting, changes in B.items():
        for change in changes:
            if setting == "rc2":  # its pipeline is frozen only by 06.12.
                parts = [("B", (1, 2, 3, 4), WEEK2)]
            else:
                parts = [("B", (1, 2), WEEK1), ("B", (3, 4), WEEK2)]
            if setting == "solo" and change in C:
                parts.append(("C", (5, 6, 7, 8), WEEK2))
            bd.append({"setting": setting, "change": change, "parts": parts})
    bd.append(
        {"setting": "chain", "change": "chain", "parts": [("D", (1, 2, 3, 4), WEEK1)]}
    )
    e = [
        {"setting": s, "change": c, "parts": [("E", (1, 2, 3, 4), WEEK_E)]}
        for s, changes in E.items()
        for c in changes
    ]
    return bd, e


def place(drawn: list[dict]) -> list[tuple[dict, str, int, date, int]]:
    """Greedy: each change in drawn order takes the start slot and days that add least to the loads of the cells
    (day, slot), weighted first, and of its setting in each cell, slot and day; no two of its sessions share a cell,
    and a day with two of them costs extra (B and C of one change share week 2)."""
    cell, set_cell, set_slot, set_day = Counter(), Counter(), Counter(), Counter()
    out = []
    for u in drawn:
        s, best = u["setting"], None
        for r in range(3):
            choices = [combinations(window, len(ns)) for _, ns, window in u["parts"]]
            for picked in product(*choices):
                sessions = [
                    (data, n, d, (r + n - 1) % 3)
                    for (data, ns, _), ds in zip(u["parts"], picked)
                    for n, d in zip(ns, ds)
                ]
                cells = [(d, k) for _, _, d, k in sessions]
                if len(set(cells)) < len(cells):
                    continue
                same_day = len(cells) - len({d for d, _ in cells})
                cost = 5 * same_day + sum(
                    8 * cell[c]
                    + 2 * set_cell[s, c]
                    + set_slot[s, c[1]]
                    + set_day[s, c[0]]
                    for c in cells
                )
                if best is None or cost < best[0]:
                    best = (cost, sessions)
        for data, n, d, k in best[1]:
            cell[d, k] += 1
            set_cell[s, (d, k)] += 1
            set_slot[s, k] += 1
            set_day[s, d] += 1
            out.append((u, data, n, d, k))
    return out


def schedule() -> list[dict]:
    rng = random.Random(SEED)
    bd, e = units()
    rng.shuffle(bd)
    rng.shuffle(e)
    rows = []
    for drawn in (bd, e):
        rank = {id(u): i for i, u in enumerate(drawn)}
        placed = sorted(place(drawn), key=lambda p: (p[3], p[4], rank[id(p[0])], p[2]))
        order = Counter()
        for u, data, n, d, k in placed:
            setting, change = u["setting"], u["change"]
            old, new = ("", "") if setting == "chain" else refs(setting, change)
            order[d, k] += 1
            rows.append(
                {
                    "session": session_id(data, setting, change, n),
                    "data": data,
                    "setting": setting,
                    "repo": REPO[setting],
                    "change": change,
                    "n": n,
                    "old": old,
                    "new": new,
                    "chain": CHAIN if setting == "chain" else "",
                    "rounds": ROUNDS,
                    "date": d.isoformat(),
                    "slot": SLOTS[k],
                    "order": order[d, k],
                }
            )
    return rows


def write(rows: list[dict], path: Path) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def read(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return [
            {
                **r,
                "n": int(r["n"]),
                "rounds": int(r["rounds"]),
                "order": int(r["order"]),
            }
            for r in csv.DictReader(f)
        ]


if __name__ == "__main__":
    out = Path(
        sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("schedule.csv")
    )
    rows = schedule()
    write(rows, out)
    print(f"{len(rows)} sessions -> {out}")
