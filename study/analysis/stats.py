"""Intervals of the study (preregistration, "Intervals"; drift-job.md, "Analysis")."""

import math

from scipy.stats import beta, norm


def clopper_pearson(x: int, n: int, level: float = 0.95) -> tuple[float, float]:
    """Two-sided interval; exists with zero events."""
    if n == 0:
        return 0.0, 1.0
    a = (1 - level) / 2
    lo = 0.0 if x == 0 else float(beta.ppf(a, x, n - x + 1))
    hi = 1.0 if x == n else float(beta.ppf(1 - a, x + 1, n - x))
    return lo, hi


def cp_lower(x: int, n: int, tail: float) -> float:
    """One-sided lower Clopper-Pearson bound at `tail`."""
    return 0.0 if x == 0 or n == 0 else float(beta.ppf(tail, x, n - x + 1))


def cp_upper(x: int, n: int, tail: float) -> float:
    return 1.0 if n == 0 or x == n else float(beta.ppf(1 - tail, x + 1, n - x))


def wilson(x: int, n: int, level: float = 0.95) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    z = float(norm.ppf(1 - (1 - level) / 2))
    p = x / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def mc_se(p: float, n: int) -> float:
    """Monte Carlo standard error of a share over n orderings."""
    return math.sqrt(p * (1 - p) / n) if n else float("nan")


def percentile(values: list[float], q: float) -> float:
    xs = sorted(values)
    if not xs:
        return float("nan")
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def interval(values: list[float], level: float = 0.95) -> tuple[float, float]:
    """Percentile bootstrap interval."""
    a = (1 - level) / 2
    return percentile(values, a), percentile(values, 1 - a)
