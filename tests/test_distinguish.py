from datetime import date

import polars as pl
import pytest

from mud.distinguish import _string_features, distinguish, flatness
from mud.storage import read_json


def test_string_features_and_missing_columns():
    frame = pl.DataFrame({
        'email': ['sample_test.0102@example.invalid', 'sample99@example.invalid'],
        'birth_date': [date(2000, 1, 2), date(2000, 1, 2)],
        'phone': ['TEST-1112-2333', 'TEST-0123-4567'],
        'account': ['TEST-00-0000', '000-00-0000'],
    })
    features = _string_features(frame)
    assert features['email_local_length'].to_list() == [16, 8]
    assert features['email_tail'].to_list() == ['.MMDD', '2']
    assert features['email_separator'].to_list() == ['._', '없음']
    assert features['email_has_birth_digits'].to_list() == [1, 0]
    assert features['phone_middle_first'].to_list() == ['1', '0']
    assert features['phone_last_first'].to_list() == ['2', '4']
    assert features['phone_repeated_digits'].to_list() == [5, 0]
    assert features['account_groups'].to_list() == ['2-4', '3-2-4']
    assert features['account_digits'].to_list() == [6, 9]

    without_phone_or_birth = _string_features(frame.select('email'))
    assert 'email_tail' in without_phone_or_birth.columns
    assert 'email_has_birth_digits' not in without_phone_or_birth.columns
    assert 'phone_middle_first' not in without_phone_or_birth.columns


def test_flatness_orders_reference_and_breaks_ties_randomly():
    assert flatness([1], [0, 0], k=3)['success_rates'] == [1, 1, 1]
    assert flatness([0], [1, 1], k=3)['success_rates'] == [0, 0, 1]
    tied = flatness([0], [0, 0], k=3, groups=2_000)
    assert tied['x'] == [1, 2, 3]
    assert tied['random_baseline'] == 1 / 3
    assert tied['success_rates'] == pytest.approx([1 / 3, 2 / 3, 1], abs=0.05)
    assert tied == flatness([0], [0, 0], k=3, groups=2_000)


def test_report_keeps_existing_scores_and_adds_accuracy_and_flatness(workdir):
    output = workdir / 'distinguish.json'
    report = distinguish(output, train_rows=40, test_rows=8, threshold=0)
    assert report == read_json(output)
    assert set(report['scores']) >= {'a_to_a', 'b_to_b', 'a_to_b', 'variant_to_variant'}
    assert {'email_tail', 'phone_middle_first', 'account_groups'} <= set(report['features'])
    for condition, models in report['scores'].items():
        for model, scores in models.items():
            assert set(scores) >= {'auc', 'TPR', 'FPR'}
            assert scores['accuracy'] == 0.5
            assert scores['p_value'] == 1
            curve = report['flatness'][condition][model]
            assert curve['k'] == 9
            assert curve['success_rates'][-1] == 1
