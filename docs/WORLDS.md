# 가상 세계로 합성 고객 자료 만들기

`configs/worlds/fictional_a.json`에는 가상의 시도 6개와 시군구, 성과 이름 음절, 가상 식별번호 및 전화 규칙이 들어 있다. 가상 세계는 `realistic` 형식에서 쓸 수 있다.

## 설정 파일

- `tables`의 `sido`에는 시도별 비중, `sigungu`에는 시도에 속한 시군구 목록을 쓴다. 성과 두 이름 음절에는 각각 비중을 쓴다. 전자우편을 만들 수 있도록 모든 성과 이름 음절에 영문 표기를 넣는다.
- `identifier`는 `DDMMYY` 뒤에 `/`를 붙이고, 출생 연도와 성별에 해당하는 문자를 붙인다. 이 설정은 1900년대에 `A`와 `B`, 2000년대에 `C`와 `D`를 쓴다. 저장되는 형태는 `DDMMYY/A*****K`이며 `K`는 검사 숫자다. 날짜 숫자 여섯 개에 차례대로 1, 3, 5, 7, 9, 1을 곱해 더한다. 여기에 문자의 알파벳 순번을 더한 뒤 10으로 나눈 나머지가 검사 숫자다. 이 계산은 가려진 자리 없이 확인할 수 있다.
- `phone`에는 진짜 역할의 `real`과 미끼 역할의 `decoy`가 있다. 각 대역에는 가운데가 영문자인 `0X0` 같은 국번과 양수 비중을 쓴다. 두 대역의 국번은 서로 겹칠 수 없다. 출력은 국번 뒤에 네 자리 숫자 묶음 두 개를 붙인다.

## 생성과 검증

저장소에서 다음 명령을 실행하면 고른 가상 세계와 전화 대역으로 CSV를 만든다. 가상 전화 대역의 기본값은 `real`이다.

```sh
python -m mud.generator --dataset fictional-a --rows 2000 --format csv --world configs/worlds/fictional_a.json --phone-block decoy
```

검증에는 생성할 때 쓴 설정 파일을 전달한다. 생성 목록에 설정 파일의 해시와 대역이 기록된다.

```python
from mud.lite import WORLDS
from mud.storage import DATA, RESULTS
from mud.validator import validate

report = validate(DATA / "fictional-a", RESULTS / "fictional_a_validation.json",
                  world=WORLDS / "fictional_a.json")
print(report["passed"])
```

파이썬에서 바로 행을 만들 때는 `sample_chunk(..., world=read_json(world_path), phone_block="decoy")`로 설정 내용을 넘긴다. `generate`, `verify_chunk`, `validate`에는 설정 파일 경로를 넘긴다.

## 열 하나로 가르는 시험

각 비교에서 역할마다 2,000행을 서로 다른 씨앗으로 뽑았다. 처음 1,000행으로 열 하나만 보는 로지스틱 회귀를 맞추고 나머지 1,000행으로 AUC를 쟀다. 문자열은 열에 따라 범주나 자릿수, 묶음, 전화 국번 같은 특징으로 바꿨다. AUC가 0.5에 가까울수록 두 역할에 비슷한 점수를 매겼고, 1이면 진짜 역할의 점수가 모든 미끼 행보다 높았다.

- 기본 교차 대역은 기본 설정의 `legacy`와 `offrange`를 비교했다.
- 가상 교차 대역은 가상 설정의 `real`과 `decoy`를 비교했다.
- 가상 같은 대역은 두 역할에 가상 설정의 `real`을 쓴 대조군이다.

| 열 | 기본 교차 대역 | 가상 교차 대역 | 가상 같은 대역 |
| --- | ---: | ---: | ---: |
| `person_id` | 0.5000 | 0.5000 | 0.5000 |
| `name` | 0.5005 | 0.5101 | 0.5101 |
| `birth_date` | 0.4770 | 0.4770 | 0.4770 |
| `age` | 0.4702 | 0.4702 | 0.4702 |
| `sido` | 0.4874 | 0.5067 | 0.5067 |
| `sigungu` | 0.5006 | 0.4861 | 0.4861 |
| `job_group` | 0.5164 | 0.5096 | 0.5096 |
| `household_size` | 0.5011 | 0.5026 | 0.5026 |
| `email` | 0.4978 | 0.4790 | 0.4790 |
| `phone` | 1.0000 | 1.0000 | 0.4837 |
| `account` | 0.5141 | 0.5026 | 0.5026 |
| `order_count` | 0.4929 | 0.5025 | 0.5025 |
| `last_order_category` | 0.5087 | 0.4912 | 0.4912 |
| `gender` | 0.5200 | 0.4765 | 0.4765 |
| `rrn_masked` | 0.4772 | 0.4667 | 0.4667 |
| `password` | 0.5025 | 0.4853 | 0.4853 |

전화 열은 두 교차 대역에서 AUC가 1.0000이었다. 전화 대역처럼 두 역할에 다른 규칙을 써서 만든 열은 그 열 하나만 보고도 가려낼 수 있다. 같은 대역을 쓴 대조군에서는 전화 AUC가 0.4837이었고, 모든 열의 AUC가 0.6 미만이었다. [실행 결과 JSON](../results/worlds_auc.json)
