from __future__ import annotations

import pytest

from forecastlab.metaculus_cdf import (
    CdfError,
    NumericBounds,
    average_cdfs,
    build_cdf,
    cdf_percentile_value,
    validate_cdf,
)

PCTS = {5: 10, 25: 30, 50: 50, 75: 70, 95: 90}


def bounds(open_lower: bool, open_upper: bool, **kwargs: object) -> NumericBounds:
    return NumericBounds(0.0, 100.0, None, open_lower, open_upper, **kwargs)  # type: ignore[arg-type]


def test_hand_checked_linear_example_is_close_to_the_diagonal() -> None:
    b = bounds(False, False)
    cdf = build_cdf({10: 10, 50: 50, 90: 90}, b)
    assert len(cdf) == 201 and cdf[0] == 0.0 and cdf[-1] == 1.0
    assert cdf[100] == pytest.approx(0.5, abs=0.01)
    assert cdf[20] == pytest.approx(0.1, abs=0.01) and cdf[180] == pytest.approx(0.9, abs=0.01)
    validate_cdf(cdf, b)


@pytest.mark.parametrize(("open_lower", "open_upper"), [(False, False), (True, True), (True, False), (False, True)])
def test_bound_combinations_validate(open_lower: bool, open_upper: bool) -> None:
    b = bounds(open_lower, open_upper)
    cdf = build_cdf(PCTS, b)
    validate_cdf(cdf, b)
    assert (cdf[0] >= 0.001 - 1e-9) if open_lower else cdf[0] == 0.0
    assert (cdf[-1] <= 0.999 + 1e-9) if open_upper else cdf[-1] == 1.0
    assert cdf_percentile_value(cdf, b, 50) == pytest.approx(50, abs=3)


def test_open_bounds_keep_mass_outside_the_range() -> None:
    b = bounds(True, True)
    cdf = build_cdf({5: 10, 50: 50, 95: 90}, b)
    assert cdf[0] > 0.001 and cdf[-1] < 0.999


def test_log_scaled_question() -> None:
    b = NumericBounds(1.0, 10000.0, 0.0, True, True)
    cdf = build_cdf({5: 5, 25: 40, 50: 200, 75: 1000, 95: 5000}, b)
    validate_cdf(cdf, b)
    assert cdf_percentile_value(cdf, b, 50) == pytest.approx(200, rel=0.15)
    # the middle of the log axis is 100, which lies below the median of 200
    assert cdf[100] < 0.5


def test_log_scaled_rejects_values_below_zero_point_and_bad_bounds() -> None:
    b = NumericBounds(1.0, 100.0, 0.5, True, True)
    with pytest.raises(CdfError):
        build_cdf({10: 0.1, 50: 5, 90: 50}, b)
    with pytest.raises(CdfError):
        build_cdf({10: 2, 50: 5, 90: 50}, NumericBounds(1.0, 100.0, 1.0, True, True))


@pytest.mark.parametrize("size", [11, 31])
def test_discrete_sizes(size: int) -> None:
    b = bounds(True, False, cdf_size=size)
    cdf = build_cdf({5: 5, 25: 25, 50: 50, 75: 75, 95: 95}, b)
    assert len(cdf) == size
    validate_cdf(cdf, b)
    steps = [y - x for x, y in zip(cdf, cdf[1:], strict=False)]
    assert max(steps) <= 0.2 * 200 / (size - 1) + 1e-9


def test_percentiles_partly_outside_open_bounds() -> None:
    b = bounds(True, True)
    cdf = build_cdf({5: -20, 25: -5, 50: 30, 75: 80, 95: 140}, b)
    validate_cdf(cdf, b)
    assert cdf[0] > 0.2  # a good part of the mass sits below the lower bound
    assert cdf[-1] < 0.999


def test_ties_in_values_are_nudged() -> None:
    b = bounds(True, True)
    cdf = build_cdf({10: 40, 20: 40, 30: 40, 50: 50, 90: 80}, b)
    validate_cdf(cdf, b)


def test_a_repeated_value_puts_the_jump_at_or_before_that_value() -> None:
    # "the 10th, 20th and 30th percentiles are all 40" means P(outcome <= 40) is at least 30%.
    b = bounds(True, True)
    cdf = build_cdf({10: 40, 20: 40, 30: 40, 50: 50, 90: 80}, b)
    at_40 = cdf[80]  # 40 on a 0..100 range with 201 points
    assert at_40 == pytest.approx(0.30, abs=0.02)
    assert cdf[79] < 0.12  # just before 40 the CDF is still near the lowest tied percentile


def test_repeated_values_at_an_open_upper_bound_stay_inside_the_range() -> None:
    # cdf[-1] is P(outcome <= upper bound): mass declared at the bound is not mass above it.
    b = bounds(False, True)
    cdf = build_cdf({10: 20, 30: 60, 50: 100, 70: 100, 90: 100}, b)
    validate_cdf(cdf, b)
    assert cdf[-1] > 0.85


def test_repeated_values_at_an_open_lower_bound_stay_inside_the_range() -> None:
    # cdf[0] is P(outcome < lower bound): mass declared at the bound is not mass below it.
    b = bounds(True, False)
    cdf = build_cdf({10: 0, 30: 0, 50: 0, 70: 40, 90: 80}, b)
    validate_cdf(cdf, b)
    assert cdf[0] < 0.12


def test_repeated_values_beyond_an_open_bound_keep_their_place() -> None:
    # 30% of the mass is declared at -20, below the open lower bound of 0, and the 50th percentile is 50.
    b = bounds(True, True)
    cdf = build_cdf({10: -20, 20: -20, 30: -20, 50: 50, 90: 80}, b)
    validate_cdf(cdf, b)
    assert 0.30 < cdf[0] < 0.40  # between the declared 30% at -20 and 50% at 50, by interpolation


def test_values_all_below_an_open_lower_bound_put_the_mass_below_it() -> None:
    b = bounds(True, False)
    cdf = build_cdf({10: -20, 30: -15, 50: -10, 70: -8, 90: -5}, b)
    validate_cdf(cdf, b)
    assert cdf[0] > 0.85


def test_interpolation_never_extrapolates_past_a_narrow_segment() -> None:
    # Many tied values make very narrow segments; every height must stay within [0, 1] and increase.
    b = NumericBounds(759.552, 946.528, None, True, False)
    values = [743, 744, 744, 744, 744, 744, 744, 744, 745, 745, 745, 745, 746]
    percents = [2.5, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 97.5]
    cdf = build_cdf(dict(zip(percents, values, strict=True)), b)
    validate_cdf(cdf, b)
    assert cdf[0] > 0.9


def test_values_at_closed_bounds() -> None:
    b = bounds(False, False)
    cdf = build_cdf({10: 0, 25: 0, 50: 1, 75: 100, 90: 100}, b)
    validate_cdf(cdf, b)
    assert cdf[0] == 0.0 and cdf[-1] == 1.0


def test_values_far_inside_a_narrow_closed_range() -> None:
    b = NumericBounds(0.0, 1.0, None, False, False)  # buffer is 1% of a small range
    cdf = build_cdf({5: 0.2, 25: 0.4, 50: 0.5, 75: 0.6, 95: 0.8}, b)
    validate_cdf(cdf, b)


def test_build_cdf_rejects_bad_input() -> None:
    b = bounds(True, True)
    with pytest.raises(CdfError):
        build_cdf({50: 5}, b)  # fewer than two points
    with pytest.raises(CdfError):
        build_cdf({10: 50, 50: 40, 90: 60}, b)  # decreasing values
    with pytest.raises(CdfError):
        build_cdf({10: 1e6, 50: 2e6, 90: 3e6}, b)  # far from the bounds
    with pytest.raises(CdfError):
        build_cdf({0: 1, 50: 2, 100: 3}, b)  # percentiles must be strictly inside (0, 100)
    with pytest.raises(CdfError):
        build_cdf({10: float("nan"), 50: 2, 90: 3}, b)
    with pytest.raises(CdfError):
        build_cdf(PCTS, NumericBounds(5.0, 5.0, None, True, True))


def test_validate_rejects_bad_cdfs() -> None:
    b = bounds(False, False, cdf_size=11)
    good = [i / 10 for i in range(11)]
    validate_cdf(good, b)
    cases = {
        "length": good[:-1],
        "non-monotonic": [0.0, 0.1, 0.3, 0.2, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
        "flat": [0.0, 0.1, 0.2, 0.3, 0.3, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
        "tiny step": [0.0, 0.0001, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
        "lower end": [0.01 + i * 0.099 for i in range(11)],
        "upper end": [i * 0.099 for i in range(11)],
        "nan": [0.0, float("nan"), *good[2:]],
        "above one": [*good[:-1], 1.2],
    }
    for name, cdf in cases.items():
        with pytest.raises(CdfError):
            validate_cdf(cdf, b)
        assert name


def test_validate_rejects_a_step_that_is_too_tall() -> None:
    b = bounds(False, False)
    cdf = [i / 200 for i in range(201)]
    validate_cdf(cdf, b)
    # 0 -> 0.2 over the first 100 steps, a jump of 0.3 (above the 0.2 cap), then 0.5 -> 1 over the last 100
    tall = [0.002 * i for i in range(100)] + [0.5 + 0.005 * i for i in range(101)]
    assert len(tall) == 201 and tall[-1] == 1.0
    with pytest.raises(CdfError):
        validate_cdf(tall, b)


def test_validate_open_bound_endpoints() -> None:
    b = bounds(True, True, cdf_size=11)
    inside = [0.002 + i * 0.0994 for i in range(11)]
    validate_cdf(inside, b)
    with pytest.raises(CdfError):
        validate_cdf([i * 0.0999 for i in range(11)], b)  # cdf[0] below 0.001
    with pytest.raises(CdfError):
        validate_cdf([0.01 + i * 0.099 for i in range(11)], b)  # cdf[-1] above 0.999


def test_average_cdfs_is_a_mixture() -> None:
    b = bounds(True, True)
    a = build_cdf({5: 10, 25: 20, 50: 30, 75: 40, 95: 50}, b)
    c = build_cdf({5: 50, 25: 60, 50: 70, 75: 80, 95: 90}, b)
    mixed = average_cdfs([a, c])
    assert mixed[10] == pytest.approx((a[10] + c[10]) / 2, abs=1e-9)
    validate_cdf(mixed, b)
    with pytest.raises(CdfError):
        average_cdfs([a, c[:-1]])
    with pytest.raises(CdfError):
        average_cdfs([])


@pytest.mark.parametrize("zero_point", [None, 0.0])
def test_percentile_round_trip(zero_point: float | None) -> None:
    b = NumericBounds(1.0, 1000.0, zero_point, True, True)
    declared = {10: 10, 25: 30, 50: 100, 75: 300, 90: 600}
    cdf = build_cdf(declared, b)
    for percent, value in declared.items():
        recovered = cdf_percentile_value(cdf, b, percent)
        # standardisation reshapes the tails a little, so the round trip is only close
        assert recovered == pytest.approx(value, rel=0.25, abs=0.05 * 1000)


def test_cdf_percentile_value_outside_the_cdf_returns_the_range_ends() -> None:
    b = bounds(True, True)
    cdf = build_cdf(PCTS, b)
    assert cdf_percentile_value(cdf, b, 0.0001) == 0.0
    assert cdf_percentile_value(cdf, b, 99.9999) == 100.0
    values = [cdf_percentile_value(cdf, b, p) for p in (5, 25, 50, 75, 95)]
    assert values == sorted(values)
