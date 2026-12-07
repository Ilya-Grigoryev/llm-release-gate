"""Regression tests from the code review of 07.12.: the check cache keyed by content, the chain over common cases, the
replication outcomes, the size-bin aggregates and the session ids of a session recorded twice."""

from analysis import experiments, rules
from analysis.pools import Round, Session, Side, matched


def side(cases, broken=()):
    hits = {(c, h): not (c in broken and h == "x") for c in cases for h in ("x", "y")}
    scores = {c: float(all(hits[c, h] for h in ("x", "y"))) for c in cases}
    return Side(scores, hits, dict.fromkeys(cases, 2), 1.0, 0.0, 1.0, 0)


CASES = [f"c{i}" for i in range(6)]


def test_the_check_cache_tells_rounds_with_the_same_names_apart():
    good = [Round("s", t, side(CASES), side(CASES)) for t in range(5)]
    bad = [Round("s", t, side(CASES), side(CASES, broken=CASES)) for t in range(5)]
    assert rules.checks(good, 0.025) is False
    assert (
        rules.checks(bad, 0.025) is True
    )  # same session and repetitions, other results
    assert rules.checks(good, 0.025) is False


def test_a_chain_pair_keeps_only_the_cases_both_versions_scored():
    r = matched("s:V0>V1", 0, side(CASES), side(CASES[:-1]))
    assert set(r.base.scores) == set(r.cand.scores) == set(CASES[:-1])
    assert rules.ys([r])  # no KeyError


def test_replication_outcomes():
    out = experiments.replication(
        {"a": "refuted", "b": "at its level", "c": "undetermined", "d": "refuted"},
        {"a": "refuted", "b": "refuted", "c": "refuted", "d": "undetermined"},
    )
    assert out["a"] == "replicated"
    assert out["b"] == "contradicted"
    assert out["c"].endswith("no replication claimed")
    assert out["d"] == "not replicated (underpowered)"


def test_size_bins_weight_changes_equally_and_count_them():
    rows = [
        {"setting": "s", "rule": "r", "bin": "(0, 2.5)", "block": 0.0},
        {"setting": "s", "rule": "r", "bin": "(0, 2.5)", "block": 1.0},
        {"setting": "s", "rule": "r", "bin": "(5, 7.5)", "block": 0.5},
    ]
    out = experiments.bin_rows(rows, ("setting", "rule"), ("block",))
    assert [(r["bin"], r["changes"], r["block"]) for r in out] == [
        ("(0, 2.5)", 2, 0.5),
        ("(5, 7.5)", 1, 0.5),
    ]


def test_the_time_model_counts_rounds_per_session():
    rs = [
        Round("a", 0, side(CASES), side(CASES)),
        Round("a", 1, side(CASES), side(CASES)),
        Round("b", 0, side(CASES), side(CASES)),
    ]
    d = rules.Decision("r", "pass", "mean", 3, 3.0, ("a", "b"))
    assert (
        experiments.time_of(rs, d, {"a": 100.0, "b": 50.0}) == 100 * 2 / 5 + 50 * 1 / 5
    )


def test_a_session_has_a_wall_time():
    s = Session("s", "B", "solo", "S01", "r", [], start=10.0, end=70.0)
    assert s.wall == 60.0


def test_the_check_cache_key_stays_small():
    import pickle

    rules._checks_cache.clear()
    many = [f"c{i}" for i in range(53)]
    rules.checks([Round("s", t, side(many), side(many)) for t in range(5)], 0.025)
    (key,) = rules._checks_cache
    assert (
        len(pickle.dumps(key)) < 1000
    )  # a digest per side, not the results themselves


def test_a_break_of_exactly_delta_is_worse_and_in_the_boundary_bin():
    ch = experiments.Change(
        "solo", "S", 0, [], -53 / 1060, 20, 1.0
    )  # -5 points, as discrete scores reach it
    assert ch.worse() and experiments.size_bin(ch.size) == experiments.BOUNDARY
    assert experiments.Change("solo", "S", 0, [], -0.025, 20, 1.0).clearly_harmless()


def test_n_star_is_the_first_n_matching_both_shares():
    curves = {
        2: {"block_worse": 0.2, "pass_harmless": 0.9},
        3: {"block_worse": 0.6, "pass_harmless": 0.5},
        4: {"block_worse": 0.6, "pass_harmless": 0.9},
    }
    assert experiments.n_star(curves, 0.6, 0.8) == 4
    assert experiments.n_star(curves, 0.7, 0.8) is None


def test_the_bound_is_refuted_by_one_change_passing_too_often():
    def result(effect, passes, decisions):
        ds = {
            "AgentiCI": [
                rules.Decision(
                    "AgentiCI",
                    "pass" if i < passes else "block",
                    "mean",
                    5,
                    1.0,
                    ("s",),
                )
                for i in range(decisions)
            ]
        }
        return experiments.Result(
            experiments.Change("solo", "S", 0, [], effect, 20, 1.0), [], ds
        )

    assert experiments.confirm_bound([result(-0.06, 4, 4)]) == "refuted"
    assert experiments.confirm_bound([result(-0.06, 0, 4)]) == "undetermined"
    assert (
        experiments.confirm_bound([result(0.0, 4, 4)]) == "no change worse than delta"
    )


def test_experiment_6_reports_monte_carlo_ses():
    from analysis.experiments import Change, Result, experiment_6
    from analysis.rules import Decision

    ch = Change("solo", "S99", 99, [], -0.03, 20, 1.0)  # a break of 3 points
    d = {
        o: Decision(r, o, "", 5, 1.0, ()) for r in ("AgentiCI", "PH") for o in ("pass",)
    }
    orderings = [{"AgentiCI": d["pass"], "PH": d["pass"]}] * 3 + [
        {"AgentiCI": Decision("AgentiCI", "block", "mean", 5, 1.0, ()), "PH": d["pass"]}
    ]
    (row,) = experiment_6([Result(ch, orderings, {})])
    assert (
        row["AgentiCI_pass"] == 0.75
        and abs(row["AgentiCI_pass_mc_se"] - (0.75 * 0.25 / 4) ** 0.5) < 1e-12
    )
    assert row["PH_pass_mc_se"] == 0.0


def test_bin_rows_combine_monte_carlo_ses_as_the_se_of_the_mean():
    from analysis.experiments import bin_rows

    rows = [
        {"bin": "[0, 2.5)", "x": 0.5, "x_mc_se": 0.0158},
        {"bin": "[0, 2.5)", "x": 0.7, "x_mc_se": 0.0158},
    ]
    (row,) = bin_rows(rows, (), ["x", "x_mc_se"])
    assert abs(row["x"] - 0.6) < 1e-12 and abs(row["x_mc_se"] - 0.0158 / 2**0.5) < 1e-12


def test_replication_names_missing_held_out_verdicts_and_takes_other_decisive_sets():
    from analysis.experiments import replication

    main = {
        "a": "at its level",
        "b": "at its level",
        "c": "undetermined",
        "d": "refuted",
        "e": "at its level",
    }
    held = {
        "a": "at its level",
        "b": "undetermined",
        "c": "refuted",
        "d": "at its level",
        "e": "no change worse than delta",
    }
    out = replication(main, held)
    assert out["a"] == "replicated" and out["b"] == "not replicated (underpowered)"
    assert out["c"].endswith("no replication claimed") and out["d"] == "contradicted"
    assert out["e"] == "no held-out verdict (no change worse than delta)"
    assert (
        replication(
            {"x": "above"}, {"x": "at its level"}, decisive=("at its level", "above")
        )["x"]
        == "contradicted"
    )
