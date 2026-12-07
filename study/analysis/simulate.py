"""The simulator (preregistration, "Simulator"): decisions on recorded pools, in random orderings and as disjoint
decisions; the bootstrap over changes and sessions ("Intervals")."""

import random
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace

from analysis.pools import Round, Session
from analysis.rules import Decision

SEED = 20261214
ORDERINGS = 1000


def seed_of(position: int) -> int:
    """The seed of a change: 20261214 plus its position in the preregistration (pools.ORDER)."""
    return SEED + position


def orderings(sessions: Sequence[Session], n: int, seed: int) -> Iterator[list[Round]]:
    """Primary scheme: the sessions in a random order and, within each, its rounds in a random order."""
    rng = random.Random(seed)
    for _ in range(n):
        order = list(sessions)
        rng.shuffle(order)
        seq = []
        for s in order:
            rs = list(s.rounds)
            rng.shuffle(rs)
            seq += rs
        yield seq


def independent(
    sessions: Sequence[Session], n: int, seed: int
) -> Iterator[list[Round]]:
    """Sensitivity: rounds drawn without replacement from all sessions, ignoring the job."""
    rng = random.Random(seed)
    pool = [r for s in sessions for r in s.rounds]
    for _ in range(n):
        seq = list(pool)
        rng.shuffle(seq)
        yield seq


def recorded(sessions: Sequence[Session]) -> list[Round]:
    return [r for s in sessions for r in sorted(s.rounds, key=lambda r: r.index)]


def disjoint(
    sessions: Sequence[Session], decide: Callable[[list[Round]], Decision]
) -> list[Decision]:
    """Disjoint decisions: sessions and rounds in recorded order; the first decision starts at the first round and runs
    until it stops; the next starts at the first session it has not touched. A decision that runs out of pool is
    undecided (pool end) and ends the series. In a bootstrap resample a session may appear twice: a copy whose original
    is already in the current decision is skipped."""
    out, i = [], 0
    while i < len(sessions):
        chosen, seen = [], set()
        for j in range(i, len(sessions)):
            if sessions[j].id not in seen:
                chosen.append(j)
                seen.add(sessions[j].id)
        d = decide(recorded([sessions[j] for j in chosen]))
        out.append(d)
        if d.pool_end:
            break
        used = set(d.sessions)
        i = max((j for j in chosen if sessions[j].id in used), default=i) + 1
    return out


def resample(pools: dict, rng: random.Random) -> dict[str, list[Session]]:
    """One bootstrap resample: changes with replacement; within each drawn change its sessions with replacement, in
    the drawn order. Keys get a suffix when a change is drawn twice."""
    keys = list(pools)
    out = {}
    for i, k in enumerate(rng.choice(keys) for _ in keys):
        ss = pools[k]
        out[k, i] = [ss[rng.randrange(len(ss))] for _ in ss]
    return out


def with_cases(seq: Sequence[Round], drawn: Sequence[str]) -> list[Round]:
    """The rounds over a multiset of cases (sensitivity "resampled cases"): a case drawn twice enters a run twice, under
    the names case#1, case#2; a round loses the cases it did not score."""
    out = []
    for r in seq:
        names = [(c, f"{c}#{k}") for k, c in enumerate(drawn) if c in r.base.scores]

        by_case = defaultdict(list)
        for c, n in names:
            by_case[c].append(n)

        def side(x, names=names, by_case=by_case):
            return replace(
                x,
                scores={n: x.scores[c] for c, n in names},
                hits={
                    (n, h): v
                    for (c0, h), v in x.hits.items()
                    for n in by_case.get(c0, ())
                },
                fields={n: x.fields.get(c, 0) for c, n in names},
            )

        if names:
            out.append(Round(r.session, r.index, side(r.base), side(r.cand)))
    return out


def resampled_cases(
    sessions: Sequence[Session], n: int, seed: int
) -> Iterator[tuple[list[Round], float]]:
    """Sensitivity: N cases drawn with replacement in every ordering, and the true effect recomputed on them."""
    rng = random.Random(seed + 101)
    cases = sorted({c for s in sessions for r in s.rounds for c in r.base.scores})
    for seq in orderings(sessions, n, seed):
        drawn = [rng.choice(cases) for _ in cases]
        all_rounds = with_cases([r for s in sessions for r in s.rounds], drawn)
        effect = sum(r.cand.score - r.base.score for r in all_rounds) / len(all_rounds)
        yield with_cases(seq, drawn), effect
