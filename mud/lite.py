"""금고를 열 때 쓰는 분포표 계산과 합성 행 생성."""

from calendar import monthrange
from datetime import date
import hashlib
import json
import math
import random
import re

from .storage import CONFIGS


DISTRIBUTIONS = CONFIGS / "distributions.json"
WORLDS = CONFIGS / "worlds"
CUSTOMER_COLUMNS = ("name", "birth_date", "gender", "rrn_masked", "sido", "sigungu", "phone", "account")
PHONE_BLOCKS = ("offrange", "legacy")
PHONE_MIDDLES = {"offrange": (1000, 2000), "legacy": (2000, 10000), "both": (1000, 10000)}
WORLD_BLOCKS = ("real", "decoy")
WORLD_ID_MASKED = r"[0-9]{6}/[A-Z]\*{5}[0-9]"
WORLD_ID_FULL = r"[0-9]{6}/[A-Z][0-9]{6}"
WORLD_TABLES = ("sido", "sigungu", "surnames", "first_syllables", "last_syllables",
                "surname_romanization", "given_romanization")


def world_tables(tables, world):
    if world is None:
        return tables
    return {**tables, **{name: world["tables"][name] for name in WORLD_TABLES}}


def world_identifier(world):
    spec = world["identifier"]
    codes = [spec["codes"][century][gender] for century in ("1900", "2000") for gender in ("남", "여")]
    weights, modulus = spec["weights"], spec["modulus"]
    if (spec["date_format"] != "%d%m%y" or spec["mask"] != "*****"
            or len(set(codes)) != 4 or any(not re.fullmatch("[A-Z]", code) for code in codes)
            or len(weights) != 6 or any(type(weight) is not int or not 1 <= weight <= 99 for weight in weights)
            or type(modulus) is not int or not 2 <= modulus <= 10):
        raise ValueError("가상 식별번호의 날짜, 문자, 가림 또는 검사 숫자 규칙을 확인하세요.")
    return spec


def world_phone_prefixes(world, block):
    bands = world["phone"]
    seen = set()
    for name in WORLD_BLOCKS:
        prefixes = bands[name]
        if (not prefixes or seen.intersection(prefixes)
                or any(not re.fullmatch("0[A-Z]0", prefix) or type(weight) not in (int, float)
                       or not math.isfinite(weight) or weight <= 0 for prefix, weight in prefixes.items())):
            raise ValueError("가상 전화 대역은 서로 다른 0-영문자-0 국번과 양수 비중을 써야 합니다.")
        seen.update(prefixes)
    return bands[block]


def phone_settings(tables, phone_block=None, *, world=None):
    if world is not None:
        block = WORLD_BLOCKS[0] if phone_block is None else phone_block
        if block not in WORLD_BLOCKS:
            raise ValueError("가상 세계의 phone_block은 real 또는 decoy여야 합니다.")
        world_phone_prefixes(world, block)
        return block
    block = tables.get("phone_block", PHONE_BLOCKS[0]) if phone_block is None else phone_block
    if block not in PHONE_BLOCKS:
        raise ValueError("phone_block은 offrange 또는 legacy여야 합니다.")
    return block


def phone_pattern(block, sep="-", *, world=None):
    if world is not None:
        prefixes = "|".join(world_phone_prefixes(world, block))
        return rf"(?:{prefixes}){sep}[0-9]{{4}}{sep}[0-9]{{4}}"
    first = {"offrange": "1", "legacy": "[2-9]", "both": "[1-9]"}[block]
    return rf"010{sep}{first}[0-9]{{3}}{sep}[0-9]{{4}}"


def snapshot(content):
    return json.loads(content), hashlib.sha256(content).hexdigest()


def reference_date(value):
    result = date.fromisoformat(value)
    if value != result.isoformat():
        raise ValueError("기준일은 YYYY-MM-DD 형식으로 입력하세요.")
    return result


def birth_cutoffs(as_of, ranges):
    cutoffs = {}
    for age in range(min(first for first, _ in ranges), max(last for _, last in ranges) + 2):
        year = as_of.year - age
        cutoffs[age] = date(year, as_of.month, min(as_of.day, monthrange(year, as_of.month)[1])).toordinal()
    if min(cutoffs.values()) + 1 < date(1900, 1, 1).toordinal() or max(cutoffs.values()) > date(2099, 12, 31).toordinal():
        raise ValueError("가린 주민등록번호의 출생연도는 1900~2099년이어야 합니다.")
    return cutoffs


def account_groups(tables):
    groups = {key: tuple(map(int, key.split("-"))) for key in tables["account_groups"]["values"]}
    if not groups or any(not 2 <= len(group) <= 4 or not all(1 <= width <= 6 for width in group)
                         or sum(group) in (13, 16) for group in groups.values()):
        raise ValueError("계좌번호 묶음이 잘못되었거나 금지된 자릿수입니다.")
    return groups


def numeric_settings(spec, kind, decimals):
    # 분야 틀에서 쓰는 소수 자리와 경계 보정을 그대로 적용한다.
    if kind not in {"normal", "lognormal", "uniform"} or type(decimals) is not int or not 0 <= decimals <= 9:
        raise ValueError("분야 틀의 분포와 소수 자리를 확인하세요.")
    scale = 10**decimals
    lower, upper = float(spec["min"]), float(spec["max"])
    if any(not math.isfinite(value) or abs(value) * scale > 10**14 for value in (lower, upper)):
        raise ValueError("분야 틀의 수치 범위를 확인하세요.")
    low, high = math.ceil(lower * scale), math.floor(upper * scale)
    if (low - 1) / scale >= lower:
        low -= 1
    if low / scale < lower:
        low += 1
    if (high + 1) / scale <= upper:
        high += 1
    if high / scale > upper:
        high -= 1
    params = () if kind == "uniform" else (float(spec["mean"]), float(spec["std"]))
    if (lower > upper or low > high or any(not math.isfinite(value) or abs(value) > 1e100 for value in params)
            or (params and params[1] < 0)):
        raise ValueError("분야 틀의 수치 범위와 분포 값을 확인하세요.")
    return params, (low, high), decimals


def rows(layout, seed):
    rng = random.Random(seed)
    while True:
        values = layout.decode([rng.getrandbits(128) for _ in range(layout.width)])
        yield dict(zip(layout.columns, values, strict=True))
