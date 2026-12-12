"""로컬 MCP 도구에서 기존 합성 자료와 미끼 기능을 사용한다."""

from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

import polars as pl

from . import canary, generator, profiles
from .honeytoken import MissingHmacKey, get_hmac_key
from .storage import CONFIGS, read_json, write_json


WORK_DIR = Path(os.environ.get("MUD_MCP_DIR") or "mud-output").absolute()
PROFILE_DIR = CONFIGS / "profiles"
INLINE_LIMIT = 50
DEFAULT_MAX_ROWS = 100_000
KEY_REQUIRED = "키를 환경변수로 주세요"
USE_CONDITIONS = (
    "본인 소유이거나 동의받은 시스템에만 둡니다. 만든 값으로 연락, 가입, "
    "로그인을 시도하지 않고 실제 유출 자료처럼 퍼뜨리지 않습니다."
)
_CANARY_LOCK = Lock()
_RRN = r"(^|[^0-9])[0-9]{2}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])-?[0-9]{7}([^0-9]|$)"


class ToolInputError(ValueError):
    """입력 원문 없이 안내할 수 있는 오류."""


def _tool(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except MissingHmacKey:
            return {"error": KEY_REQUIRED}
        except ToolInputError as error:
            return {"error": str(error)}
        except Exception:
            # 라이브러리 오류에는 읽은 행이나 설정 원문이 들어갈 수 있다.
            return {"error": "처리하지 못했습니다. 입력 형식과 파일을 확인하세요."}

    return call


def _max_rows():
    try:
        limit = int(os.environ.get("MUD_MCP_MAX_ROWS", DEFAULT_MAX_ROWS))
    except ValueError:
        limit = 0
    if limit < 1:
        raise ToolInputError("MUD_MCP_MAX_ROWS에는 양의 정수를 설정하세요.")
    return limit


def _check_count(count, minimum=1, maximum=None):
    limit = _max_rows()
    if maximum is not None:
        limit = min(limit, maximum)
    if type(count) is not int or not minimum <= count <= limit:
        raise ToolInputError(f"건수는 {minimum:,}~{limit:,} 사이의 정수여야 합니다.")


def _check_path(path, *, directory):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ToolInputError("파일이나 폴더의 링크는 사용할 수 없습니다.")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise ToolInputError("폴더를 지정하세요.")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ToolInputError("링크가 없는 일반 파일을 지정하세요.")


def _local_path(value, *, directory=False):
    relative = PureWindowsPath(value)
    if (relative.anchor or not value or (not relative.parts and not directory)
            or any(part == ".." or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                   or re.search(r'[<>:"|?*\x00-\x1f]', part) for part in relative.parts)):
        raise ToolInputError("작업 폴더 안의 상대 경로를 지정하세요.")
    if WORK_DIR.drive.startswith("\\\\") or ".." in WORK_DIR.parts:
        raise ToolInputError("MUD_MCP_DIR에는 로컬 작업 폴더를 지정하세요.")
    for parent in reversed(WORK_DIR.parents):
        _check_path(parent, directory=True)
    _check_path(WORK_DIR, directory=True)
    path = WORK_DIR
    for index, part in enumerate(relative.parts, 1):
        path = path / part
        _check_path(path, directory=directory or index < len(relative.parts))
    return path


def _relative(path):
    return path.relative_to(WORK_DIR).as_posix()


def _load_profile(name):
    if re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        path = PROFILE_DIR / f"{name}.json"
    else:
        path = _local_path(name)
    if path.suffix.lower() != ".json":
        raise ToolInputError("기본 분야 틀 이름이나 작업 폴더 안의 JSON을 지정하세요.")
    try:
        return profiles.load_profile(path)
    except (ValueError, OSError):
        raise ToolInputError("분야 틀 JSON을 읽거나 검증할 수 없습니다.") from None


def _read_table(path, *, schema=None, n_rows=None):
    with path.open("rb") as source:
        if path.suffix.lower() == ".csv":
            return pl.read_csv(source, schema_overrides=schema, infer_schema=schema is not None, n_rows=n_rows)
        if path.suffix.lower() == ".parquet":
            return pl.read_parquet(source, n_rows=n_rows)
    raise ToolInputError("CSV 또는 Parquet 파일을 지정하세요.")


def _save_table(path, write, *, placements=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = path.with_suffix(".placements.json")
    with NamedTemporaryFile(dir=path.parent, delete=False) as target:
        staged = Path(target.name)
        try:
            write(target)
            target.close()
            if placements is not None:
                write_json(manifest, placements)
            staged.replace(path)
        except Exception:
            target.close()
            staged.unlink(missing_ok=True)
            if placements is not None:
                manifest.unlink(missing_ok=True)
            raise


@_tool
def generate_records(rows: int, seed: int = 141, style: str = "realistic", output_dir: str | None = None,
                     service_domain: str | None = None, public_mail_share: float | None = None,
                     phone_block: str | None = None) -> dict:
    """가짜 고객 자료를 만듭니다. 이메일은 기본으로 example.com 도메인만 씁니다.

    service_domain으로 도메인을 바꾸고 public_mail_share(0~1)로 이전 도메인을 섞습니다.
    phone_block은 기본 offrange이며, 이전 대역을 재현할 때 legacy를 씁니다.
    50건 초과 시 output_dir에 CSV로 저장합니다.
    """
    _check_count(rows)
    if type(seed) is not int or seed < 0 or style not in generator.STYLES:
        raise ToolInputError("시드는 0 이상의 정수이고 스타일은 realistic 또는 marked여야 합니다.")
    if phone_block is not None and phone_block not in generator.PHONE_BLOCKS:
        raise ToolInputError("phone_block은 offrange 또는 legacy여야 합니다.")
    if rows > INLINE_LIMIT and output_dir is None:
        raise ToolInputError("50건을 넘으면 저장할 폴더를 지정하세요.")
    directory = _local_path(output_dir, directory=True) if output_dir is not None else None
    try:
        frame = generator.sample_chunk(rows, 0, seed, read_json(generator.DISTRIBUTIONS), style=style,
                                       service_domain=service_domain, public_mail_share=public_mail_share,
                                       phone_block=phone_block)
    except generator.EmailSettingsError as error:
        raise ToolInputError(str(error)) from None
    if rows <= INLINE_LIMIT:
        records = frame.with_columns(pl.col("birth_date").cast(pl.String)).to_dicts()
        return {"rows": rows, "records": records}
    path = directory / f"records-{uuid4().hex}.csv"
    _save_table(path, frame.write_csv)
    return {"file": _relative(path), "rows": rows}


@_tool
def list_profiles() -> dict:
    """설치할 때 함께 들어오는 분야 틀 이름을 보여 줍니다."""
    return {"profiles": sorted(path.stem for path in PROFILE_DIR.glob("*.json"))}


@_tool
def validate_profile(profile: str) -> dict:
    """기본 분야 틀 이름이나 작업 폴더 안의 JSON 설정을 검사합니다."""
    _load_profile(profile)
    return {"valid": True}


@_tool
def generate_profile(profile: str, output_dir: str, rows: int | None = None, seed: int = 0,
                     decoys: int = 0, placement: str | None = None, input_file: str | None = None) -> dict:
    """분야 자료를 만들거나 기존 합성 표에 미끼 행을 추가해 새 Parquet로 저장합니다."""
    key = get_hmac_key() if decoys else None
    _check_count(decoys, minimum=0)
    if decoys and placement is None:
        raise ToolInputError("미끼 행을 만들려면 배치 이름을 지정하세요.")
    if input_file is not None and rows is not None:
        raise ToolInputError("기존 표와 새로 만들 행 수 중 하나를 지정하세요.")
    directory = _local_path(output_dir, directory=True)
    model = _load_profile(profile)
    if input_file is not None:
        schema = model.generate(0, seed).schema
        frame = _read_table(_local_path(input_file), schema=schema, n_rows=_max_rows() + 1)
        _check_count(frame.height + decoys)
    else:
        count = model.rows_default if rows is None else rows
        _check_count(count, minimum=0)
        _check_count(count + decoys)
        frame = model.generate(count, seed)
    if decoys:
        frame = model.plant(frame, decoys, key, placement)
    if any(re.search(_RRN, name) for name in frame.columns) or frame.select(
        pl.any_horizontal(pl.all().cast(pl.String).str.contains(_RRN)).any()
    ).item():
        raise ToolInputError("완성된 주민등록번호 모양이 들어 있는 표는 저장할 수 없습니다.")

    path = directory / f"profile-{uuid4().hex}.parquet"
    _save_table(path, frame.write_parquet, placements=[placement] if decoys else [])
    return {"file": _relative(path), "rows": frame.height, "decoys": decoys}


@_tool
def check_profile(profile: str, file: str, placements: list[str] | None = None) -> dict:
    """CSV 또는 Parquet에서 미끼를 찾아 행 번호와 배치 이름만 돌려줍니다."""
    key = get_hmac_key()
    path = _local_path(file)
    model = _load_profile(profile)
    if placements is None:
        manifest = _local_path(_relative(path.with_suffix(".placements.json")))
        if not manifest.is_file():
            raise ToolInputError("배치 목록이 없습니다. 배치 이름을 지정하세요.")
        placements = read_json(manifest)
        if not isinstance(placements, list):
            raise ToolInputError("배치 목록은 JSON 배열이어야 합니다.")
    frame = _read_table(path)
    return {"rows": frame.height, "matches": model.check(frame, key, placements)}


@contextmanager
def _canary_state(*, check_records=False):
    # 기존 미끼 모듈은 모듈 변수에서 대장 경로를 읽는다.
    with _CANARY_LOCK:
        directory = _local_path("canary/sets", directory=True)
        _local_path("canary/.lock")
        for batch in directory.glob("set-*"):
            _local_path(_relative(batch), directory=True)
            _local_path(_relative(batch / "placement.jsonl"))
            if check_records:
                _local_path(_relative(batch / "records.json"))
        previous = canary.CANARY_DIR
        canary.CANARY_DIR = directory
        try:
            yield
        finally:
            canary.CANARY_DIR = previous


@_tool
def make_canaries(placement: str, rows: int = 20, seed: int = 141) -> dict:
    """가짜 고객 미끼와 대조용 대장을 로컬 파일로 만듭니다."""
    get_hmac_key()
    _check_count(rows, maximum=canary.MAX_RECORDS)
    with _canary_state():
        path = canary.make_set(placement, rows, seed, persist_tokens=False)
    return {"file": _relative(path), "rows": rows}


@_tool
def lookup_canary(email_or_token: str) -> dict:
    """의심 자료에서 찾은 이메일 또는 토큰 한 건을 로컬 미끼 대장과 대조합니다."""
    get_hmac_key()
    with _canary_state():
        match = canary._find(email_or_token)
    if match is None:
        return {"matched": False}
    return {"matched": True, "placement": match[0]}


@_tool
def selftest_canary(placement: str) -> dict:
    """미끼가 일반 합성 기록과 얼마나 쉽게 구별되는지 AUC로 점검합니다."""
    get_hmac_key()
    records = []
    with _canary_state(check_records=True):
        for ledger in canary._placement_files():
            if read_json(ledger)["placement"] == placement:
                rows = read_json(ledger.with_name("records.json"))["records"]
                _check_count(len(records) + len(rows))
                records.extend(rows)
    if len(records) < 2:
        raise ToolInputError("자체 점검에는 해당 배치의 미끼가 2건 이상 필요합니다.")
    auc = canary.selftest(records)
    return {"auc": auc, "passed": auc <= canary._SELFTEST_LIMIT}


TOOLS = (generate_records, list_profiles, validate_profile, generate_profile, check_profile,
         make_canaries, lookup_canary, selftest_canary)


def main():
    try:
        from mcp.server import MCPServer
    except ImportError:
        print('MCP 서버를 쓰려면 python -m pip install -e ".[mcp]"를 실행하세요.', file=sys.stderr)
        return 1

    try:
        _max_rows()
        _local_path(".", directory=True)
    except (ToolInputError, OSError):
        print("MUD_MCP_DIR와 MUD_MCP_MAX_ROWS 설정을 확인하세요.", file=sys.stderr)
        return 1

    server = MCPServer("Project MUD")
    for tool in TOOLS:
        server.add_tool(tool, description=f"{tool.__doc__}\n\n{USE_CONDITIONS}")
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
