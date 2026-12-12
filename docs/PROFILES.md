# 분야별 합성 자료 만들기

JSON 틀로 열과 값의 분포를 정하면 서비스나 분석 코드를 시험할 표를 만들 수 있습니다. 표를 배포하기 전에 미끼 행을 더해 두면 나중에 발견한 파일을 대조해 어느 배치에서 나온 행인지 확인할 수 있습니다. 미끼는 본인이 소유한 시스템에만 심으세요.

- [식각 공정 예시](../configs/profiles/semiconductor_etch.json)는 웨이퍼, 장비, 레시피, 압력, RF 전력, 가스 유량, 온도, 시간, 식각 속도, 균일도를 만듭니다. 압력은 레시피에 따라 달라지고 식각 속도에는 전력과 압력이 반영됩니다.
- [설비 계측 예시](../configs/profiles/plant_sensors.json)는 반복해서 등장하는 센서의 온도, 압력, 유량, 진동, 전류, 상태를 만듭니다. 번호가 붙은 계측 행은 시간 순서에 따라 조금씩 달라집니다.
- [배터리 셀 예시](../configs/profiles/battery_cell.json)는 전극 코팅 두께와 면적당 무게, 건조 온도, 라인 속도, 화성 충·방전 용량, 내부 저항을 만듭니다.

각 예시의 값과 장비 이름은 모두 지어냈습니다. 틀의 `note`에도 이 사실을 적었습니다. 일반적인 단위와 범위를 써서 그럴듯해 보여도 실제 회사의 장비나 공정 조건과 관계없으며 실제 공정 개발에 쓸 수 없습니다.

## 명령 사용하기

```sh
python -m mud.profiles validate --profile configs/profiles/semiconductor_etch.json
python -m mud.profiles generate --profile configs/profiles/semiconductor_etch.json --rows 10000 --seed 17 --out data/etch
```

`--rows`를 생략하면 `rows_default`를 씁니다. 같은 틀, 행 수, `--seed`로 다시 실행하면 같은 일반 행이 나옵니다. 기본 시드는 0입니다. 각 실행은 출력 폴더에 고유 이름의 Parquet 파일과 같은 이름의 `.placements.json` 파일을 만들고, Parquet 경로와 행 수를 출력합니다.

미끼 생성과 대조를 실행하기 전에 같은 비밀키를 환경변수 `MUD_HMAC_KEY`로 설정하세요.

```sh
python -m mud.profiles generate --profile configs/profiles/plant_sensors.json --rows 10000 --out data/sensors --decoys 10 --placement batch-a
```

이 명령은 일반 행 10,000개 뒤에 미끼 행 10개를 더합니다. 아래 첫 명령의 `profile-example.parquet`를 생성 명령이 출력한 실제 파일 이름으로 바꾸세요. 배치 목록 파일이 같이 있으면 `check`가 그 목록을 사용합니다. 옮긴 파일이나 CSV를 대조할 때는 별도로 보관해 둔 배치 이름을 `--placement`로 지정하세요. 여러 배치를 검사할 때는 이 옵션을 반복합니다.

```sh
python -m mud.profiles check --profile configs/profiles/plant_sensors.json --file data/sensors/profile-example.parquet
python -m mud.profiles check --profile configs/profiles/plant_sensors.json --file data/sensors/found.csv --placement batch-a --placement batch-b
```

결과의 `matches`에는 일치한 배치 이름과 파일 안의 행 번호가 나옵니다. 데이터 첫 행은 1번입니다. 배치 목록에는 이름만 들어갑니다. 배포할 표와 별도로 이 목록을 보관하면 대조할 때 배치 이름을 확인할 수 있습니다.

브라우저 체험에서 만든 분야별 CSV를 대조하려면 같은 분야의 틀을 고릅니다. 내려받은 미끼 대장의 `key` 값을 `MUD_HMAC_KEY`로 설정하고 `location` 값을 `--placement`에 넣습니다. 아래 명령의 파일 경로와 배치 이름을 내려받은 파일에 맞춰 바꾸세요.

```sh
python -m mud.profiles check --profile configs/profiles/battery_cell.json --file mud-battery_cell-with-decoys.csv --placement batch-a
```

## 틀 쓰기

틀에는 `name`, `rows_default`, `columns`, `decoy_digits`를 씁니다. `columns`의 각 항목에는 서로 다른 `name`과 다음 표의 `type`을 씁니다. 참고하는 열은 먼저 정의합니다. 숫자 열에는 공통으로 `min`, `max`, `decimals`(0~9)를 쓰고, 필요하면 표시 단위인 `unit`을 붙입니다. 하한과 상한 사이에서 지정한 소수 자리에 맞춰 값을 만듭니다.

브라우저 표에 표시할 열 설명은 `description`에, 영어 설명은 `description_en`에 씁니다. 틀을 고친 뒤 `python scripts/build_site_tables.py`로 브라우저에 올릴 사본을 갱신합니다.

| 종류 | 추가 설정 |
| --- | --- |
| `id` | `prefix` 뒤에 1부터 시작하는 순번을 붙입니다. |
| `timestamp` | ISO 8601 형식의 `start`에서 시작해 `interval_seconds`만큼 진행합니다. `jitter_seconds`를 지정하면 매 행의 시각을 그 범위 안에서 앞뒤로 흔듭니다. 시각은 UTC 기준입니다. |
| `category` | `values` 객체에 값과 비중을 씁니다. 예를 들어 `{"normal": 9, "standby": 1}`은 비중이 9 대 1입니다. |
| `normal` | 평균 `mean`과 표준편차 `std`를 씁니다. |
| `lognormal` | 자연로그를 취한 값의 평균 `mean`과 표준편차 `std`를 씁니다. |
| `uniform` | 하한과 상한 사이에서 고르게 뽑습니다. |
| `by_category` | 앞의 범주 열 이름을 `source`에, 기본 분포를 `distribution`에 씁니다. `cases`에 범주 값마다 분포의 매개변수를 씁니다. 각 범주는 `min`과 `max`도 따로 정할 수 있습니다. |
| `linear` | `weights`에 앞의 숫자 열 이름과 가중치를 씁니다. 가중합에 `intercept`를 더하고, `noise_std`를 표준편차로 하는 잡음을 더합니다. 두 값의 기본값은 0입니다. |
| `drift` | 첫 행의 기준값 `start`에 행마다 `rate`를 누적하고, `noise_std`를 표준편차로 하는 잡음을 더합니다. 잡음의 기본값은 0입니다. |

`decoy_digits`에는 미끼 표식에 사용할 숫자 열 이름과 그 열에서 바꿀 소수 끝자리 수를 씁니다. 예를 들어 소수 넷째 자리까지 쓰는 열에 3을 지정하면 둘째부터 넷째 자리까지가 표식에 쓰입니다. 각 열의 허용 범위는 가능한 끝자리 조합을 모두 담을 만큼 넓어야 합니다. 표식에 쓰는 자리의 합은 6~18이어야 하며, 미끼 순번을 담을 `id` 열이 하나 이상 필요합니다. 첫 번째 `id` 열을 사용합니다.

## 판정 확률과 한계

미끼 행은 같은 틀에서 뽑은 뒤, 키·틀 이름·배치 이름·행 순번으로 HMAC을 계산합니다. 지정한 숫자 끝자리가 HMAC 값과 맞도록 허용 범위 안의 가장 가까운 소수로 조정합니다. 검사는 첫 번째 `id` 열에서 읽은 순번으로 같은 끝자리를 다시 계산합니다. 따라서 행을 재정렬하거나 일부만 복사해도 그 ID와 표식 열이 그대로 있으면 대조할 수 있습니다.

표식에 쓰는 자리의 합이 `d`이면 한 행이 한 배치에 우연히 맞을 확률은 HMAC을 균등한 값으로 볼 때 `10^-d`입니다. 각 예시 틀은 3개 열에서 3자리씩 쓰므로 `d = 9`, 즉 한 행과 한 배치당 `10^-9`입니다. `N`개 행을 `P`개 배치와 대조할 때 한 번이라도 우연히 맞을 확률의 상한은 `min(1, N × P × 10^-d)`입니다. 틀 검사에서는 한 행과 한 배치 기준으로 `10^-6`보다 큰 설정을 거절합니다.

숫자를 반올림하거나 단위를 바꾸면 끝자리가 달라져 미끼를 놓칠 수 있습니다. ID를 바꾸거나 표식 열을 빼도 대조가 깨집니다. 일치 결과만으로 누가 자료를 유출했는지 판단할 수 없습니다.
