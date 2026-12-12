import numpy as np

from .storage import CONFIGS, read_json, write_json


PARAMETERS = ('N', 'p0', 'V', 'Cv', 'Cf', 'Cc', 'TPR', 'FPR')
DISCLAIMER = '모든 금액은 가상 단위이며 실제 시장가격과 관계가 없습니다.'


def expected_profit(rate, N, p0, V, Cv, Cf, Cc=0, TPR=0, FPR=0, classifier=False):
    genuine_share = 1 - rate
    unfiltered = N * (p0 * genuine_share * V - Cv) - Cf
    if not classifier:
        return unfiltered, None, unfiltered
    retained_genuine = genuine_share * (1 - FPR)
    retained_share = retained_genuine + rate * (1 - TPR)
    remaining = N * retained_share
    success = np.divide(p0 * retained_genuine, retained_share,
                        out=np.zeros_like(retained_share, dtype=float), where=retained_share > 0)
    filtered = remaining * (success * V - Cv) - Cf - N * Cc
    return unfiltered, filtered, np.maximum(unfiltered, filtered)


def _validate_parameters(parameters, reference_rate, n):
    if n < 1 or not 0 <= reference_rate <= 0.99:
        raise ValueError('표본 수는 양수, 기준 혼입률은 0~0.99여야 합니다.')
    if set(parameters) != set(PARAMETERS):
        raise ValueError('시뮬레이션 설정의 매개변수 이름을 확인하세요.')
    for name, (low, mode, high) in parameters.items():
        if not np.isfinite([low, mode, high]).all() or not 0 <= low <= mode <= high:
            raise ValueError(f'{name}의 범위는 0 이상이며 최솟값, 대표값, 최댓값 순이어야 합니다.')
        if (name in ('p0', 'TPR', 'FPR') and high > 1) or (name == 'N' and low < 1):
            raise ValueError(f'{name}의 범위를 확인하세요.')


def _draw(rng, parameters, n):
    values = {name: (np.full(n, mode, dtype=float) if low == high else rng.triangular(low, mode, high, n))
              for name, (low, mode, high) in parameters.items()}
    values['N'] = np.rint(values['N'])
    return values


def _summary(rate, draws, use_classifier):
    unfiltered, filtered, best = expected_profit(rate, **draws, classifier=use_classifier)
    low, high = np.quantile(best, [0.025, 0.975])
    return {'rate': rate, 'mean': float(np.mean(best)), 'interval_95': [float(low), float(high)],
            'probability_positive': float(np.mean(best > 0)),
            'unfiltered_mean': float(np.mean(unfiltered)),
            'filtered_mean': float(np.mean(filtered)) if filtered is not None else None}


def _break_even(curve):
    if curve[0]['mean'] <= 0:
        return 0.0
    for left, right in zip(curve, curve[1:]):
        if right['mean'] <= 0:
            share = left['mean'] / (left['mean'] - right['mean'])
            return left['rate'] + share * (right['rate'] - left['rate'])
    return None


def simulate(output, n=10_000, seed=141, classifier='config', metrics=None):
    config = read_json(CONFIGS / 'simulation.json')
    parameters = config['parameters']
    rate = config['reference_rate']
    classifier_info = {'source': classifier}
    if classifier == 'results':
        if metrics is None:
            raise ValueError('분류 실험에서 나온 TPR과 FPR이 필요합니다.')
        for name in ('TPR', 'FPR'):
            parameters[name] = [metrics[name]] * 3
        classifier_info.update(metrics)
    use_classifier = classifier != 'none'
    _validate_parameters(parameters, rate, n)
    draws = _draw(np.random.default_rng(seed), parameters, n)
    curve = [_summary(index / 100, draws, use_classifier) for index in range(100)]

    modes = {name: values[1] for name, values in parameters.items()}
    base = float(expected_profit(rate, **modes, classifier=use_classifier)[2])
    sensitivity = []
    for name in (PARAMETERS if use_classifier else PARAMETERS[:5]):
        low, _, high = parameters[name]
        low_profit = float(expected_profit(rate, **(modes | {name: low}), classifier=use_classifier)[2])
        high_profit = float(expected_profit(rate, **(modes | {name: high}), classifier=use_classifier)[2])
        sensitivity.append({'parameter': name, 'low_input': low, 'high_input': high,
                            'low_change': low_profit - base, 'high_change': high_profit - base})
    sensitivity.sort(key=lambda entry: max(abs(entry['low_change']), abs(entry['high_change'])), reverse=True)
    report = {'disclaimer': DISCLAIMER, 'unit': '가상 단위', 'seed': seed, 'samples': n,
              'classifier': classifier_info, 'parameters': parameters, 'reference': _summary(rate, draws, use_classifier),
              'sweep': curve, 'break_even_rate': _break_even(curve), 'sensitivity': sensitivity,
              'sensitivity_base_profit': base}
    write_json(output, report)
    return report
