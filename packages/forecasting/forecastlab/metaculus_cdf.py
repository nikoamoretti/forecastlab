"""Percentiles to a Metaculus-valid continuous CDF (numeric and discrete questions), stdlib only.

Ported from the official ``forecasting-tools`` SDK, version 0.3.7 (MIT licensed), module
``forecasting_tools/data_models/numeric_report.py``: ``_check_log_scaled_fields``, ``_check_too_far_from_bounds``,
``_add_explicit_upper_lower_bound_percentiles``, ``_nominal_location_to_cdf_location``, ``_get_cdf_at``,
``_standardize_cdf`` and ``_cdf_location_to_nominal_location``. The numpy calls are replaced with plain Python.

Differences from the SDK, all on the safe side:

* repeated values are resolved the way the SDK's ``_check_and_update_repeating_values`` does inside the range (a
  repeated value means the probability mass sits at or before that value), with a tolerance that scales with the
  question's range; repeated values outside the range keep their place instead of being moved onto the bound; a
  zero-width segment (two declared points that land on the same place) is stepped over instead of dividing by zero,
  and interpolation never extrapolates past a segment's ends;
* the bisection in the standardisation stops at a tighter tolerance, so the minimum step survives it;
* every result is checked by :func:`validate_cdf`, which enforces what the Metaculus API requires (length, range,
  minimum and maximum step, and the end points for closed and open bounds), and raises :class:`CdfError` otherwise.

Percentiles are given in percent, strictly between 0 and 100, with values in the question's own units.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_CDF_SIZE = 201
MAX_PMF_VALUE = 0.2
MIN_STEP_TOTAL = 0.01  # the minimum step is 0.01 / (cdf_size - 1)
TOLERANCE = 1e-9
WIGGLE_PERCENT = 0.25


class CdfError(ValueError):
    """The percentiles cannot be turned into a valid CDF, or a CDF is not valid for the question."""


@dataclass(frozen=True)
class NumericBounds:
    range_min: float
    range_max: float
    zero_point: float | None
    open_lower: bool
    open_upper: bool
    cdf_size: int = DEFAULT_CDF_SIZE
    nominal_min: float | None = None
    nominal_max: float | None = None
    unit: str | None = None


def max_pmf_value(cdf_size: int, include_wiggle_room: bool = True) -> float:
    inbound_outcome_count = cdf_size - 1
    normal_cap = MAX_PMF_VALUE * ((DEFAULT_CDF_SIZE - 1) / inbound_outcome_count)
    return normal_cap * 0.95 if include_wiggle_room else normal_cap


def _check_bounds(bounds: NumericBounds) -> None:
    values = (bounds.range_min, bounds.range_max)
    if not all(isinstance(v, int | float) and math.isfinite(v) for v in values) or bounds.range_min >= bounds.range_max:
        raise CdfError("range_min must be below range_max, both finite")
    if bounds.cdf_size < 3:
        raise CdfError("cdf_size must be at least 3")


def _check_log_scaled_fields(values: list[float], bounds: NumericBounds) -> None:
    zero = bounds.zero_point
    if zero is None:
        return
    if bounds.range_min <= zero:
        raise CdfError(f"lower bound {bounds.range_min} must be greater than the zero point {zero}")
    for value in values:
        if value < zero:
            raise CdfError(f"value {value} is below the zero point {zero}; not supported")


def _check_too_far_from_bounds(values: list[float], bounds: NumericBounds) -> None:
    span = bounds.range_max - bounds.range_min
    wiggle = span * WIGGLE_PERCENT
    if not any(bounds.range_min - wiggle <= v <= bounds.range_max + wiggle for v in values):
        raise CdfError(
            f"no declared value is within the question range +/- {WIGGLE_PERCENT * 100:.0f}% "
            f"({bounds.range_min} to {bounds.range_max})"
        )
    buffer = span * 2
    if any(v < bounds.range_min - buffer or v > bounds.range_max + buffer for v in values):
        raise CdfError(f"some declared values far exceed the bounds {bounds.range_min} to {bounds.range_max}")


def _add_explicit_bound_points(points: list[tuple[float, float]], bounds: NumericBounds) -> list[tuple[float, float]]:
    """points: (percent, value). Returns sorted (percent, value) with the bound points added."""
    mapping = dict(points)
    percentile_max = max(mapping)
    percentile_min = min(mapping)
    range_min, range_max = bounds.range_min, bounds.range_max
    range_size = abs(range_max - range_min)
    buffer = 1.0 if range_size > 100 else 0.01 * range_size

    for percentile, value in list(mapping.items()):
        if not bounds.open_lower and value <= range_min + buffer:
            mapping[percentile] = range_min + buffer
        if not bounds.open_upper and value >= range_max - buffer:
            mapping[percentile] = range_max - buffer

    if bounds.open_upper:
        if range_max > mapping[percentile_max]:
            mapping[100 - 0.5 * (100 - percentile_max)] = range_max
    else:
        mapping[100.0] = range_max

    if bounds.open_lower:
        if range_min < mapping[percentile_min]:
            mapping[0.5 * percentile_min] = range_min
    else:
        mapping[0.0] = range_min

    return sorted(mapping.items())


def nominal_to_cdf_location(value: float, bounds: NumericBounds) -> float:
    range_min, range_max, zero = bounds.range_min, bounds.range_max, bounds.zero_point
    if zero is None:
        return (value - range_min) / (range_max - range_min)
    deriv_ratio = (range_max - zero) / (range_min - zero)
    if value == zero:
        value += 1e-10
    argument = (value - range_min) * (deriv_ratio - 1) + (range_max - range_min)
    if argument <= 0:
        raise CdfError(f"value {value} cannot be placed on the log scale")
    return (math.log(argument) - math.log(range_max - range_min)) / math.log(deriv_ratio)


def cdf_location_to_nominal(location: float, bounds: NumericBounds) -> float:
    range_min, range_max, zero = bounds.range_min, bounds.range_max, bounds.zero_point
    if zero is None:
        scaled = range_min + (range_max - range_min) * location
    else:
        deriv_ratio = (range_max - zero) / (range_min - zero)
        scaled = range_min + (range_max - range_min) * (deriv_ratio**location - 1) / (deriv_ratio - 1)
    if math.isnan(scaled):
        raise CdfError(f"scaled location is NaN for cdf location {location}")
    return scaled


def _cdf_at(location: float, mapping: list[tuple[float, float]]) -> float:
    """mapping: (cdf location, height 0-1) sorted by location. Linear interpolation."""
    previous = mapping[0]
    epsilon = 1e-10
    for current in mapping[1:]:
        width = current[0] - previous[0]
        if width > 0 and previous[0] - epsilon <= location <= current[0] + epsilon:
            fraction = min(1.0, max(0.0, (location - previous[0]) / width))
            result = previous[1] + (current[1] - previous[1]) * fraction
            if math.isnan(result):
                raise CdfError(f"result is NaN for cdf location {location}")
            return result
        previous = current
    raise CdfError(f"cdf location {location} cannot be found")


def _standardize_cdf(cdf: list[float], bounds: NumericBounds) -> list[float]:  # noqa: C901
    lower_open, upper_open = bounds.open_lower, bounds.open_upper
    scale_lower_to = 0.0 if lower_open else cdf[0]
    scale_upper_to = 1.0 if upper_open else cdf[-1]
    inbound_mass = scale_upper_to - scale_lower_to
    if inbound_mass <= 0:
        raise CdfError("the distribution has no probability mass inside the question range")
    last = len(cdf) - 1

    def apply_minimum(height: float, location: float) -> float:
        rescaled = (height - scale_lower_to) / inbound_mass
        if lower_open and upper_open:
            return 0.988 * rescaled + 0.01 * location + 0.001
        if lower_open:
            return 0.989 * rescaled + 0.01 * location + 0.001
        if upper_open:
            return 0.989 * rescaled + 0.01 * location
        return 0.99 * rescaled + 0.01 * location

    cdf = [apply_minimum(value, i / last) for i, value in enumerate(cdf)]

    padded = [0.0, *cdf, 1.0]
    pmf = [padded[i + 1] - padded[i] for i in range(len(padded) - 1)]
    cap = max_pmf_value(len(cdf))
    inner = pmf[1:-1]

    def capped_sum(scale: float) -> float:
        return pmf[0] + sum(min(cap, scale * p) for p in inner) + pmf[-1]

    lo = hi = scale = 1.0
    expansions = 0
    while capped_sum(hi) < 1.0:
        if expansions >= 100:
            raise CdfError("could not standardize the CDF: it is not increasing or has too little mass")
        hi *= 1.2
        expansions += 1
    for _ in range(200):
        scale = 0.5 * (lo + hi)
        total = capped_sum(scale)
        if total < 1.0:
            lo = scale
        else:
            hi = scale
        if total == 1.0 or (hi - lo) < 1e-12:
            break
    capped = [min(cap, scale * p) for p in inner]
    capped_total = sum(capped)
    if capped_total <= 0:
        raise CdfError("could not standardize the CDF")
    factor = (cdf[-1] - cdf[0]) / capped_total
    heights: list[float] = []
    running = pmf[0]
    heights.append(running)
    for step in capped:
        running += step * factor
        heights.append(running)
    return [round(h, 10) for h in heights]


def _prepare_points(percentiles: dict[float, float], bounds: NumericBounds) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for key, value in percentiles.items():
        try:
            percent, number = float(key), float(value)
        except (TypeError, ValueError) as exc:
            raise CdfError(f"bad percentile entry {key!r}: {value!r}") from exc
        if not (math.isfinite(percent) and math.isfinite(number)) or not 0.0 < percent < 100.0:
            raise CdfError(f"percentile {key!r} must be strictly between 0 and 100, with a finite value")
        points.append((percent, number))
    points.sort()
    if len(points) < 2:
        raise CdfError("at least 2 percentiles are needed")
    values = [v for _, v in points]
    if any(b < a for a, b in zip(values, values[1:], strict=False)):
        raise CdfError("percentile values must not decrease")
    # The range checks look at the values as declared, before repeated values are resolved (SDK order).
    _check_log_scaled_fields(values, bounds)
    _check_too_far_from_bounds(values, bounds)
    return _resolve_ties(points, bounds)


def _resolve_ties(points: list[tuple[float, float]], bounds: NumericBounds) -> list[tuple[float, float]]:
    """Repeated values: the CDF at a repeated value is its HIGHEST declared percentile (a jump that ends there).

    Each tied point moves down by a tiny amount (lower percentiles move further), as the SDK does for values inside
    the range. Unlike the SDK, ties outside the range are treated the same way and keep their place: the SDK moves
    them onto the bound, which changes how much mass lies beyond an open bound. Ties exactly at the lower bound move
    up instead, because cdf[0] is P(outcome < lower bound) while cdf[-1] is P(outcome <= upper bound): mass declared
    at either bound stays inside the range. Values that still coincide afterwards are harmless: zero-width segments
    are stepped over.
    """
    span = bounds.range_max - bounds.range_min
    counts: dict[float, int] = {}
    for _, value in points:
        counts[value] = counts.get(value, 0) + 1
    resolved: list[tuple[float, float]] = []
    for percent, value in points:
        if counts[value] > 1:
            epsilon = max(1e-6 * min(1.0, span), 256 * math.ulp(abs(value)))
            if value == bounds.range_min:
                # cdf[0] is P(outcome < lower bound): mass declared AT the lower bound belongs inside the range.
                value = value + (percent / 100.0) * epsilon
            else:
                value = value - (1.0 - percent / 100.0) * epsilon
        if resolved and value < resolved[-1][1]:
            value = resolved[-1][1]
        resolved.append((percent, value))
    return resolved


def build_cdf(percentiles: dict[float, float], bounds: NumericBounds) -> list[float]:
    """Turn declared percentiles (percent -> value) into a CDF of ``bounds.cdf_size`` points that passes validation."""
    _check_bounds(bounds)
    points = _prepare_points(percentiles, bounds)

    bounded = _add_explicit_bound_points(points, bounds)
    mapping = [(nominal_to_cdf_location(value, bounds), percent / 100.0) for percent, value in bounded]
    size = bounds.cdf_size
    raw = [_cdf_at(i / (size - 1), mapping) for i in range(size)]
    cdf = _standardize_cdf(raw, bounds)
    validate_cdf(cdf, bounds)
    return cdf


def validate_cdf(cdf: list[float], bounds: NumericBounds) -> None:  # noqa: C901, PLR0912
    """Raise CdfError unless the CDF is something the Metaculus API will accept for these bounds."""
    size = bounds.cdf_size
    if len(cdf) != size:
        raise CdfError(f"CDF has {len(cdf)} points, expected {size}")
    for value in cdf:
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise CdfError("CDF values must be finite numbers")
        if value < 0.0 or value > 1.0:
            raise CdfError("CDF values must lie in [0, 1]")
    min_step = MIN_STEP_TOTAL / (size - 1) - TOLERANCE
    max_step = MAX_PMF_VALUE * (DEFAULT_CDF_SIZE - 1) / (size - 1) + TOLERANCE
    for i in range(size - 1):
        step = cdf[i + 1] - cdf[i]
        if step <= 0:
            raise CdfError(f"CDF is not strictly increasing at index {i}")
        if step < min_step:
            raise CdfError(f"CDF step {step:.3g} at index {i} is below the minimum {min_step:.3g}")
        if step > max_step:
            raise CdfError(f"CDF step {step:.3g} at index {i} is above the maximum {max_step:.3g}")
    if bounds.open_lower:
        if cdf[0] < 0.001 - TOLERANCE:
            raise CdfError("open lower bound needs cdf[0] of at least 0.001")
    elif abs(cdf[0]) > TOLERANCE:
        raise CdfError("closed lower bound needs cdf[0] == 0")
    if bounds.open_upper:
        if cdf[-1] > 0.999 + TOLERANCE:
            raise CdfError("open upper bound needs cdf[-1] of at most 0.999")
    elif abs(cdf[-1] - 1.0) > TOLERANCE:
        raise CdfError("closed upper bound needs cdf[-1] == 1")


def average_cdfs(cdfs: list[list[float]]) -> list[float]:
    """Pointwise mean of several CDFs: the CDF of an equal-weight mixture of the distributions."""
    if not cdfs:
        raise CdfError("no CDFs to average")
    length = len(cdfs[0])
    if any(len(c) != length for c in cdfs):
        raise CdfError("CDFs differ in length")
    return [round(sum(c[i] for c in cdfs) / len(cdfs), 10) for i in range(length)]


def cdf_percentile_value(cdf: list[float], bounds: NumericBounds, percentile: float) -> float:
    """Value (in the question's units) at which the CDF reaches ``percentile`` percent."""
    target = percentile / 100.0
    if target <= cdf[0]:
        return bounds.range_min
    if target >= cdf[-1]:
        return bounds.range_max
    last = len(cdf) - 1
    for i in range(last):
        if cdf[i] <= target <= cdf[i + 1]:
            span = cdf[i + 1] - cdf[i]
            fraction = 0.0 if span <= 0 else (target - cdf[i]) / span
            return cdf_location_to_nominal((i + fraction) / last, bounds)
    return bounds.range_max
