import argparse
import re
import sys
from pathlib import Path

from .storage import DATA, RESULTS, read_json


def _dataset_name(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', value):
        raise argparse.ArgumentTypeError('데이터 이름은 영문·숫자로 시작하고 영문·숫자·밑줄·하이픈만 쓸 수 있습니다.')
    return value


# 자체 명령 체계를 가진 모듈은 첫 단어로 골라 나머지를 그대로 넘긴다.
_MODULE_COMMANDS = {'honeytoken': 'honeytoken', 'notices': 'collector', 'health': 'health', 'canary': 'canary', 'keymix': 'keymix'}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in _MODULE_COMMANDS:
        from importlib import import_module

        return import_module(f'.{_MODULE_COMMANDS[argv[0]]}', __package__).main(argv[1:]) or 0

    parser = argparse.ArgumentParser(description='한국형 합성 데이터 연구 도구',
                                     epilog='추가 명령: honeytoken, notices(공지 수집), health(상태 확인), canary(미끼 기록), keymix(키 묶음)')
    commands = parser.add_subparsers(dest='command', required=True)

    gen = commands.add_parser('generate', help='합성 데이터 생성 또는 재개')
    gen.add_argument('--dataset', type=_dataset_name, default='sample', help='data/ 아래 데이터 이름')
    gen.add_argument('--rows', type=int, default=100_000)
    gen.add_argument('--chunk-size', type=int, default=100_000)
    gen.add_argument('--seed', type=int, default=141)
    gen.add_argument('--workers', type=int, default=1)
    gen.add_argument('--format', choices=('parquet', 'csv'), default='parquet')
    gen.add_argument('--method', choices=('weighted', 'uniform'), default='weighted')
    gen.add_argument('--style', choices=('realistic', 'marked'), default='realistic',
                     help='realistic: 실제 자료처럼 보이는 값, marked: TEST 표식이 붙은 교육용 값')
    gen.add_argument('--service-domain', help='이메일에 쓸 서비스 도메인(기본 example.com)')
    gen.add_argument('--public-mail-share', type=float, help='이전 메일 도메인 분포를 섞는 비율 0~1(기본 0)')
    gen.add_argument('--phone-block', choices=('offrange', 'legacy', 'real', 'decoy'),
                     help='전화 대역. offrange(기본): 이동전화 배정 범위 밖 국번, legacy: 이전 대역. '
                          '가상 세계에서는 real(기본) 또는 decoy')
    gen.add_argument('--world', type=Path, help='가상 세계 설정 JSON (예: configs/worlds/fictional_a.json)')

    check = commands.add_parser('validate', help='데이터 검증 및 집계')
    check.add_argument('--dataset', type=_dataset_name, default='sample')
    check.add_argument('--world', type=Path, help='생성 때 쓴 가상 세계 설정 JSON')

    experiment = commands.add_parser('distinguish', help='생성기 간 구별 실험')
    experiment.add_argument('--train-rows', type=int, default=8_000, help='학습 집단별 표본 수')
    experiment.add_argument('--test-rows', type=int, default=4_000, help='평가 집단별 표본 수')
    experiment.add_argument('--seed', type=int, default=141)
    experiment.add_argument('--threshold', type=float, default=0.5)

    sim = commands.add_parser('simulate', help='가상 수익 시뮬레이션')
    sim.add_argument('--samples', type=int, default=10_000)
    sim.add_argument('--seed', type=int, default=141)
    sim.add_argument('--classifier', choices=('config', 'none', 'results'), default='config')
    sim.add_argument('--condition', choices=('a_to_a', 'b_to_b', 'a_to_b'), default='a_to_b')
    sim.add_argument('--model', choices=('logistic', 'hist_gradient_boosting'), default='logistic')

    measure = commands.add_parser('bench', help='워커 1개로 새 데이터의 생성과 검증 측정')
    measure.add_argument('--rows', type=int, default=1_000_000)
    args = parser.parse_args(argv)

    try:
        if args.command == 'generate':
            from .generator import generate

            report = generate(DATA / args.dataset, rows=args.rows, chunk_size=args.chunk_size,
                              seed=args.seed, workers=args.workers, output_format=args.format, method=args.method,
                              style=args.style, service_domain=args.service_domain,
                              public_mail_share=args.public_mail_share, phone_block=args.phone_block,
                              world=args.world)
            print(f"{report['rows']:,}행 · 새 청크 {report['written_chunks']}개 · 재사용 {report['reused_chunks']}개")
        elif args.command == 'validate':
            from .validator import validate

            report = validate(DATA / args.dataset, RESULTS / 'validation.json', world=args.world)
            failures = {key: count for key, count in report['violations'].items() if count}
            print(f"{report['rows']:,}행 · " + (f'검증 실패 {failures}' if failures else '검증 통과'))
            return int(not report['passed'])
        elif args.command == 'distinguish':
            from .distinguish import distinguish

            report = distinguish(RESULTS / 'distinguish.json', args.train_rows, args.test_rows,
                                 args.seed, args.threshold)
            for condition, models in report['scores'].items():
                for model, scores in models.items():
                    print(f"{condition} {model} · AUC {scores['auc']:.4f}")
        elif args.command == 'simulate':
            from .simulator import simulate

            metrics = None
            if args.classifier == 'results':
                try:
                    measured = read_json(RESULTS / 'distinguish.json')
                    rates = measured['scores'][args.condition][args.model]
                    metrics = {'TPR': rates['TPR'], 'FPR': rates['FPR'], 'threshold': measured['threshold'],
                               'condition': args.condition, 'model': args.model}
                except (OSError, ValueError, KeyError, TypeError):
                    raise ValueError('구별 실험 결과를 읽을 수 없습니다. distinguish를 먼저 실행하세요.') from None
            report = simulate(RESULTS / 'simulation.json', args.samples, args.seed, args.classifier, metrics)
            print(f"{report['samples']:,}회 표본 · 기준 혼입률 평균 {report['reference']['mean']:,.2f} 가상 단위")
        else:
            from .benchmark import bench

            report = bench(args.rows)
            print(f"{report['dataset']} · {report['rows']:,}행 · {report['seconds']:.3f}초 "
                  f"· {report['rows_per_second']:,.0f}행/초 · 최대 메모리 {report['peak_memory_bytes']:,}바이트 "
                  f"· 디스크 {report['disk_bytes']:,}바이트")
            return int(not report['validation_passed'])
    except (OSError, ValueError) as exc:
        print(f'실행 실패: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
