# Project MUD

Project MUD는 한국형 가짜 개인정보를 만들어 개인정보 유출에 대응하는 방법을 연구합니다.
이 도구는 세 가지 일을 합니다.

- 가짜 개인정보를 만들고, 형식과 분포가 맞는지 검사합니다.
- 진짜 자료에 가짜 자료를 섞으면 훔친 자료의 값어치가 얼마나 떨어지는지 계산합니다.
- 미끼 주소(허니토큰)로 유출된 자료가 쓰이는 순간을 알아챕니다.

만든 자료는 `data/` 폴더에만 둡니다. 대시보드는 `results/` 폴더의 집계 숫자만 읽습니다.

## 빠른 시작

Python 3.12로 가상환경을 만들고 필요한 패키지를 설치합니다.

```sh
python -m venv .venv
pip install -r requirements.txt httpx
```

```sh
python -m mud generate --dataset sample --rows 100000
python -m mud validate --dataset sample
python -m mud distinguish
python -m mud simulate --classifier results --condition a_to_b --model logistic
python -m mud bench --rows 1000000
python -m uvicorn mud.web:app --host 127.0.0.1 --port 8087 --no-access-log
```

브라우저에서 `http://127.0.0.1:8087/`을 엽니다.
`/privacy` 화면은 털린 내 정보 찾기, 엠세이퍼 같은 공식 보호 서비스를 안내합니다.
안내 목록은 `configs/official_services.json`에 있습니다.

## 명령

| 명령 | 하는 일 |
| --- | --- |
| `generate` | 가짜 자료를 만듭니다. 기본 형식은 Parquet이고, `--format csv`를 주면 CSV로 만듭니다. `--chunk-size`, `--seed`, `--workers`로 묶음 크기, 난수 씨앗, 작업 수를 정합니다. 같은 이름과 설정으로 다시 실행하면 이미 만든 묶음을 다시 씁니다. 설정을 바꿀 때는 이름도 바꿉니다. |
| `validate` | `--dataset`으로 고른 자료를 검사합니다. 금지 패턴, 형식, 나이, 빈 값, 중복, 분포를 봅니다. 문제가 있으면 종료 코드 1을 돌려주고, 결과를 `results/validation.json`에 씁니다. |
| `distinguish` | 분류기가 두 가짜 자료 묶음(A와 B)을 구별할 수 있는지 시험합니다. 표본 수는 `--train-rows`와 `--test-rows`로, 판정 기준값은 `--threshold`로 정합니다. |
| `simulate` | 섞는 비율에 따라 공격자의 수익이 어떻게 바뀌는지 계산합니다. `--classifier`에 `config`를 주면 설정값을, `none`을 주면 분류기가 없는 경우를, `results`를 주면 구별 시험의 측정값을 씁니다. |
| `bench` | 작업 1개로 자료를 만들고 검사합니다. 걸린 시간, 처리 속도, 최대 메모리, 파일 크기를 기록합니다. 만든 자료는 `data/bench-*` 폴더에 남겨 다시 검사할 수 있게 합니다. |
| `honeytoken` | 미끼 주소를 발급하고, 폐기하고, 감지 기록을 봅니다. 자세한 사용법은 [허니토큰 안내](docs/HONEYTOKEN.md)에 있습니다. |
| `notices` | `notices collect`로 KISA 공지와 보도자료를 모아 `results/notices.json`에 씁니다. |
| `health` | 디스크, 메모리, 결과 파일 갱신 시각을 확인합니다. |

각 명령의 옵션은 `python -m mud <명령> --help`로 확인합니다.
테스트는 `python -m pytest -q tests`로 실행합니다.
서버 운영과 복구 방법은 [운영 안내](docs/OPERATIONS.md)와 [복구 안내](docs/RECOVERY.md)에 있습니다.

## 컨테이너로 실행

`docker compose up --build`를 실행하면 대시보드 하나가 뜹니다.
이미지를 처음 만들 때는 인터넷 연결이 필요합니다.
대시보드는 이 컴퓨터의 8087 포트로만 요청을 받고, `results/` 폴더를 읽기만 합니다.
메모리 한도는 `.env.example`의 변수로 바꿉니다.

## 범위와 한계

- 분포는 모두 예시로 정한 값입니다. 나이는 2025년 1월 1일 기준이고, 지역은 일부 시군구만 넣었습니다.
- 이메일은 예시용으로 예약된 도메인만 씁니다. 전화번호와 계좌번호 자리에는 `TEST-`로 시작하는 값을 넣습니다. 주민등록번호와 상세주소 칸은 없습니다.
- 이름과 생일은 무작위로 만들기 때문에, 우연히 실제 사람과 같을 수 있습니다.
- 구별 시험의 두 묶음은 모두 이 도구가 만든 자료입니다. 점수는 설정 차이만 보여 줍니다. 시뮬레이션의 금액은 가상 단위입니다.
- 이 도구는 실제 유출 자료를 다루지 않습니다. 남의 시스템에 자료를 넣지도 않습니다.
- 관리자 화면은 아직 없습니다.
