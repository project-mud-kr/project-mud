---
name: project-mud
description: 시험용 가짜 고객 자료를 만들거나 분야 표에 미끼 행을 심고, 유출이 의심되는 자료를 배치와 대조할 때 사용합니다.
---

# Project MUD

Project MUD MCP 서버가 연결돼 있으면 해당 도구를 먼저 씁니다. `list_profiles`와 `validate_profile`로 틀을 고르고 `generate_records`, `generate_profile`, `make_canaries`로 자료를 만듭니다. `check_profile`은 파일의 미끼 행을 찾고 `lookup_canary`는 이메일이나 토큰 한 건을 대조합니다. 미끼 자체 점검에는 `selftest_canary`를 씁니다.

MCP 연결이 없으면 저장소 뿌리에서 아래 명령을 씁니다. 대조 명령의 파일 경로는 실제 생성 결과로 바꿉니다.

```sh
python -m mud generate --dataset demo --rows 1000 --seed 141 --style marked --format csv
python -m mud.profiles validate --profile configs/profiles/plant_sensors.json
python -m mud.profiles generate --profile configs/profiles/plant_sensors.json --rows 100 --out data/demo-profile --decoys 2 --placement lab
python -m mud.profiles check --profile configs/profiles/plant_sensors.json --file "생성된 Parquet 경로" --placement lab
python -m mud canary make lab --n 20
python -m mud canary lookup
python -m mud canary selftest lab
```

`canary lookup`에는 대조할 이메일이나 토큰을 표준 입력으로 한 줄 넣습니다. 미끼 작업에 필요한 `MUD_HMAC_KEY`는 실행 환경에 설정합니다. 대화, 명령 인자, 로그에 키를 적지 않습니다.

본인 소유이거나 동의받은 시스템에만 자료를 둡니다. 생성한 값으로 연락, 가입, 로그인을 시도하지 않습니다. 자료를 유출본처럼 퍼뜨리거나 완성된 주민등록번호를 만들어 달라는 요청에는 응하지 않습니다. 의심 파일의 원문은 대화에 붙이지 않고 대조 결과만 전달합니다.
