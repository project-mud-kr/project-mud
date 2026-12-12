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
FEATURES = NUMERIC + CATEGORICAL
MODELS = ('logistic', 'hist_gradient_boosting')
CONDITIONS = ('a_to_a', 'b_to_b', 'a_to_b')
NOTE = '모든 집단은 합성 데이터입니다. 이 점수는 생성기 간 구별만 측정합니다.'


def _examples(rows, tables, seeds, positive_method):
    reference = sample_chunk(rows, 0, seeds[0], tables).select(FEATURES)
    injected = sample_chunk(rows, 0, seeds[1], tables, positive_method).select(FEATURES)
    return pl.concat([reference, injected]).to_numpy(), np.repeat([0, 1], rows)


def distinguish(output, train_rows=8_000, test_rows=4_000, seed=141, threshold=0.5):
    if min(train_rows, test_rows) < 1 or not 0 <= threshold <= 1 or seed < 0:
        raise ValueError('집단별 행 수는 양수, 임계값은 0~1, 시드는 0 이상이어야 합니다.')
    tables = read_json(DISTRIBUTIONS)
    seeds = np.random.SeedSequence(seed).spawn(8)
    train = {'a': _examples(train_rows, tables, seeds[:2], 'weighted'),
             'b': _examples(train_rows, tables, seeds[2:4], 'uniform')}
    test = {'a': _examples(test_rows, tables, seeds[4:6], 'weighted'),
            'b': _examples(test_rows, tables, seeds[6:], 'uniform')}
    scores = {name: {} for name in CONDITIONS}
    numeric = list(range(len(NUMERIC)))
    categorical = list(range(len(NUMERIC), len(FEATURES)))
    for model_name in MODELS:
        for training_group, evaluation_groups in (('a', ('a', 'b')), ('b', ('b',))):
            transform = ColumnTransformer([
                ('numeric', StandardScaler(), numeric),
                ('category', OneHotEncoder(handle_unknown='ignore', sparse_output=False), categorical),
            ])
            estimator = (LogisticRegression(max_iter=500, random_state=0) if model_name == 'logistic' else
                         HistGradientBoostingClassifier(random_state=0))
            model = make_pipeline(transform, estimator)
            model.fit(*train[training_group])
            for group in evaluation_groups:
                features, labels = test[group]
                probability = model.predict_proba(features)[:, 1]
                prediction = probability >= threshold
                scores[f'{training_group}_to_{group}'][model_name] = {
                    'auc': float(roc_auc_score(labels, probability)),
                    'TPR': float(np.mean(prediction[labels == 1])),
                    'FPR': float(np.mean(prediction[labels == 0])),
                }
    report = {'note': NOTE, 'seed': seed, 'threshold': threshold, 'features': FEATURES,
              'train_rows_per_class': train_rows, 'test_rows_per_class': test_rows, 'scores': scores}
    write_json(output, report)
    return report
