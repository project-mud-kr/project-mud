import numpy as np
import pytest

from mud import simulator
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


def test_detection_changes_only_strategies_that_keep_decoys():
    inputs = dict(N=100, p0=0.5, V=20, Cv=2, Cf=50, Cc=0.15, TPR=0.75, FPR=0.1, classifier=True)
    detected = dict(m=20, u=0.2, d=0.5, L=0.2)
    no_filter, filtered, best = expected_profit(0.4, **inputs, **detected, X=1, Cx=0.1)
    assert no_filter == pytest.approx(60 * 0.5 * (20 * (1 - (1 - 0.5 ** 4) * 0.8)) - 100 * 2 - 50)
    assert filtered == pytest.approx(54 * 0.5 * 12 - 64 * 2 - 50 - 15)
    assert best == pytest.approx(60 * (0.5 * 20 - 2) - 50 - 10)
    assert expected_profit(0, **inputs, **detected) == expected_profit(0, **inputs)
    assert expected_profit(0.001, **inputs, **detected) == expected_profit(0.001, **inputs, **(detected | {'m': 0.1}))
    _, perfect_filter, _ = expected_profit(0.4, **(inputs | {'TPR': 1}), **(detected | {'u': 1, 'd': 1, 'L': 0}))
    assert perfect_filter == pytest.approx(54 * (0.5 * 20 - 2) - 50 - 15)


def test_cross_check_sensitivity_reports_missing_break_even(workdir, monkeypatch):
    parameters = dict.fromkeys(simulator.PARAMETERS, [0, 0, 0])
    parameters.update(N=[100] * 3, p0=[0.5] * 3, V=[20] * 3, X=[0, 0, 1])
    monkeypatch.setattr(simulator, 'read_json', lambda _: {'parameters': parameters, 'reference_rate': 0.5})
    report = simulate(workdir / 'simulation.json', n=2, classifier='none')
    points = report['cross_check_sensitivity']
    assert [point['X'] for point in points] == pytest.approx(np.linspace(0, 1, 11))
    assert points[0]['break_even_rate'] == points[-1]['break_even_rate'] == '없음'
    assert report['break_even_rate'] is None
    assert {'m', 'u', 'd', 'L'} <= {entry['parameter'] for entry in report['sensitivity']}


def test_cross_check_sensitivity_uses_strongest_strategy_per_sample(workdir):
    report = simulate(workdir / 'simulation.json', n=100)
    baseline = report['reference']['mean']
    means = [point['reference_mean'] for point in report['cross_check_sensitivity']]
    assert means == sorted(means)
    assert means[-1] > baseline
