import numpy as np
import pytest

from mud.simulator import expected_profit, simulate


def test_unfiltered_and_filtered_formulas():
    no_filter, filtered, best = expected_profit(
        0.4, N=100, p0=0.5, V=20, Cv=2, Cf=50, Cc=0.15, TPR=0.75, FPR=0.1, classifier=True,
    )
    # 기준 60건 중 54건, 합성 40건 중 10건이 필터를 통과한다.
    assert no_filter == pytest.approx(100 * (0.5 * 0.6 * 20 - 2) - 50)
    assert filtered == pytest.approx(54 * 0.5 * 20 - 64 * 2 - 50 - 100 * 0.15)
    assert best == max(no_filter, filtered)


def test_profit_decreases_without_filter():
    rates = np.linspace(0, 0.99, 100)
    _, _, best = expected_profit(rates, N=100, p0=0.5, V=20, Cv=2, Cf=50)
    assert np.all(np.diff(best) < 0)


def test_perfect_filter_matches_retained_baseline_minus_classification_cost():
    for rate in (0, 0.4, 0.99, 1):
        _, filtered, _ = expected_profit(
            rate, N=100, p0=0.5, V=20, Cv=2, Cf=50, Cc=0.15, TPR=1, classifier=True,
        )
        _, _, retained_only = expected_profit(0, N=100 * (1 - rate), p0=0.5, V=20, Cv=2, Cf=50)
        assert filtered == pytest.approx(retained_only - 100 * 0.15)


def test_simulation_is_seeded_and_uses_measured_rates(workdir):
    metrics = {'TPR': 0.2, 'FPR': 0.1, 'condition': 'a_to_b', 'model': 'logistic'}
    output = workdir / 'simulation.json'
    report = simulate(output, n=100, seed=22, classifier='results', metrics=metrics)
    assert report == simulate(output, n=100, seed=22, classifier='results', metrics=metrics)
    assert report['parameters']['TPR'] == [0.2] * 3
    assert report['parameters']['FPR'] == [0.1] * 3
    assert [point['rate'] for point in report['sweep']] == [i / 100 for i in range(100)]
