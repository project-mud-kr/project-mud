from math import erfc, sqrt

import numpy as np
import polars as pl
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .generator import DISTRIBUTIONS, sample_chunk
from .storage import read_json, write_json


NUMERIC = ['age', 'household_size', 'order_count']
CATEGORICAL = ['sido', 'sigungu', 'job_group', 'last_order_category']
STRING_NUMERIC = ['email_local_length', 'email_has_birth_digits', 'phone_repeated_digits', 'account_digits']
STRING_CATEGORICAL = ['email_tail', 'email_separator', 'phone_middle_first', 'phone_last_first', 'account_groups']
FEATURES = NUMERIC + CATEGORICAL + STRING_NUMERIC + STRING_CATEGORICAL
MODELS = ('logistic', 'hist_gradient_boosting')
CONDITIONS = ('a_to_a', 'b_to_b', 'a_to_b', 'variant_to_variant')
NOTE = '모든 집단은 합성 데이터입니다. 이 점수는 생성기 간 구별만 측정합니다.'


def _string_features(frame):
    features = {}
    if 'email' in frame.columns:
        local = pl.col('email').str.extract(r'^([^@]+)@')
        dot = local.str.contains(r'\.')
        underscore = local.str.contains('_')
        features['email_local_length'] = local.str.len_chars().fill_null(0)
        features['email_tail'] = (
            pl.when(local.str.contains(r'\.[0-9]{4}$')).then(pl.lit('.MMDD'))
            .otherwise(local.str.extract(r'([0-9]+)$').str.len_chars().cast(pl.String).fill_null('없음'))
        )
        features['email_separator'] = (
            pl.when(dot & underscore).then(pl.lit('._')).when(dot).then(pl.lit('.'))
            .when(underscore).then(pl.lit('_')).otherwise(pl.lit('없음'))
        )
        if 'birth_date' in frame.columns:
            birth = pl.col('birth_date').cast(pl.Date, strict=False)
            runs = local.str.extract_all(r'[0-9]+')
            features['email_has_birth_digits'] = pl.any_horizontal(
                [runs.list.contains(birth.dt.strftime(fmt)) for fmt in ('%y', '%Y', '%m%d')]
            ).fill_null(False).cast(pl.Int8)
    if 'phone' in frame.columns:
        phone = pl.col('phone')
        parts = r'(?:^|[^0-9])([0-9]{4})[^0-9]+([0-9]{4})$'
        middle = phone.str.extract(parts, 1)
        last = phone.str.extract(parts, 2)
        distinct = pl.concat_str(middle, last).str.extract_all(r'[0-9]').list.n_unique().cast(pl.Int8)
        features['phone_middle_first'] = middle.str.slice(0, 1).fill_null('없음')
        features['phone_last_first'] = last.str.slice(0, 1).fill_null('없음')
        features['phone_repeated_digits'] = (8 - distinct).fill_null(0)
    if 'account' in frame.columns:
        groups = pl.col('account').str.extract_all(r'[0-9]+')
        features['account_groups'] = groups.list.eval(pl.element().str.len_chars().cast(pl.String)).list.join('-').fill_null('')
        features['account_digits'] = pl.col('account').str.count_matches(r'[0-9]').fill_null(0)
    return frame.with_columns(**features)


def _examples(rows, tables, seeds, positive_method, *, drop_email_tail=False):
    reference = sample_chunk(rows, 0, seeds[0], tables)
    injected = sample_chunk(rows, 0, seeds[1], tables, positive_method)
    if drop_email_tail and 'email' in injected.columns:
        # 가상 규칙을 하나만 바꿔 이메일 꼬리 차이를 시험한다.
        injected = injected.with_columns(email=pl.col('email').str.replace(r'\.?[0-9]+@', '@'))
    reference = _string_features(reference)
    injected = _string_features(injected)
    features = [name for name in FEATURES if name in reference.columns and name in injected.columns]
    return pl.concat([reference.select(features), injected.select(features)]), np.repeat([0, 1], rows)


def flatness(reference_scores, injected_scores, k=20, groups=1_000, seed=141):
    """기준일 점수로 순위를 매기고 첫 x번 안에 기준을 찾는 비율을 센다."""
    reference = np.asarray(reference_scores)
    injected = np.asarray(injected_scores)
    if reference.ndim != 1 or injected.ndim != 1 or not reference.size or not 1 <= k <= injected.size + 1 or groups < 1:
        raise ValueError('기준 점수와 묶음 수는 하나 이상, 묶음 크기는 주입 점수 수보다 최대 하나 더 커야 합니다.')
    if not np.isfinite(reference).all() or not np.isfinite(injected).all():
        raise ValueError('점수는 유한한 값이어야 합니다.')
    rng = np.random.default_rng(seed)
    ranks = np.empty(groups, dtype=int)
    for index, target in enumerate(rng.choice(reference, groups)):
        others = rng.choice(injected, k - 1, replace=False)
        above = np.count_nonzero(others > target)
        tied = np.count_nonzero(others == target)
        ranks[index] = 1 + above + rng.integers(tied + 1)
    success = np.cumsum(np.bincount(ranks, minlength=k + 1)[1:]) / groups
    return {'k': k, 'groups': groups, 'x': list(range(1, k + 1)),
            'success_rates': success.tolist(), 'random_baseline': 1 / k}


def distinguish(output, train_rows=8_000, test_rows=4_000, seed=141, threshold=0.5):
    if min(train_rows, test_rows) < 1 or not 0 <= threshold <= 1 or seed < 0:
        raise ValueError('집단별 행 수는 양수, 임계값은 0~1, 시드는 0 이상이어야 합니다.')
    tables = read_json(DISTRIBUTIONS)
    seeds = np.random.SeedSequence(seed).spawn(12)
    train = {'a': _examples(train_rows, tables, seeds[:2], 'weighted'),
             'b': _examples(train_rows, tables, seeds[2:4], 'uniform'),
             'variant': _examples(train_rows, tables, seeds[8:10], 'weighted', drop_email_tail=True)}
    test = {'a': _examples(test_rows, tables, seeds[4:6], 'weighted'),
            'b': _examples(test_rows, tables, seeds[6:8], 'uniform'),
            'variant': _examples(test_rows, tables, seeds[10:], 'weighted', drop_email_tail=True)}
    available = set.intersection(*(set(frame.columns) for frame, _ in (*train.values(), *test.values())))
    features = [name for name in FEATURES if name in available]
    train = {group: (frame.select(features).to_numpy(), labels) for group, (frame, labels) in train.items()}
    test = {group: (frame.select(features).to_numpy(), labels) for group, (frame, labels) in test.items()}
    scores = {name: {} for name in CONDITIONS}
    flatness_scores = {name: {} for name in CONDITIONS}
    numeric = [index for index, name in enumerate(features) if name in NUMERIC + STRING_NUMERIC]
    categorical = [index for index, name in enumerate(features) if name in CATEGORICAL + STRING_CATEGORICAL]
    for model_name in MODELS:
        for training_group, evaluation_groups in (('a', ('a', 'b')), ('b', ('b',)), ('variant', ('variant',))):
            transform = ColumnTransformer([
                ('numeric', StandardScaler(), numeric),
                ('category', OneHotEncoder(handle_unknown='ignore', sparse_output=False), categorical),
            ])
            estimator = (LogisticRegression(max_iter=500, random_state=0) if model_name == 'logistic' else
                         HistGradientBoostingClassifier(random_state=0))
            model = make_pipeline(transform, estimator)
            model.fit(*train[training_group])
            for group in evaluation_groups:
                matrix, labels = test[group]
                probability = model.predict_proba(matrix)[:, 1]
                prediction = probability >= threshold
                condition = f'{training_group}_to_{group}'
                accuracy = float(np.mean(prediction == labels))
                z = (accuracy - 0.5) / sqrt(0.25 / labels.size)
                scores[condition][model_name] = {
                    'auc': float(roc_auc_score(labels, probability)),
                    'TPR': float(np.mean(prediction[labels == 1])),
                    'FPR': float(np.mean(prediction[labels == 0])),
                    'accuracy': accuracy,
                    'p_value': erfc(abs(z) / sqrt(2)),
                }
                reference_probability = 1 - probability
                flatness_scores[condition][model_name] = flatness(
                    reference_probability[labels == 0], reference_probability[labels == 1],
                    k=min(20, test_rows + 1), seed=seed,
                )
    report = {'note': NOTE, 'seed': seed, 'threshold': threshold, 'features': features,
              'train_rows_per_class': train_rows, 'test_rows_per_class': test_rows, 'scores': scores,
              'flatness': flatness_scores}
    write_json(output, report)
    return report
