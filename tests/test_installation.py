from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "deploy/setup_ubuntu.sh"


def test_uvicorn_examples_turn_off_access_logging():
    paths = [ROOT / "README.md", ROOT / "README.en.md", *(p for p in (ROOT / "docs").glob("*.md") if not p.name.startswith(("REQ_", "RESULT_")))]
    commands = [line for path in paths for line in path.read_text(encoding="utf-8").splitlines()
                if "uvicorn mud.web:app" in line]
    assert commands and all("--no-access-log" in command.split() for command in commands)


def test_installation_limits_service_writes_to_data_and_results():
    install = INSTALLER.read_text(encoding="utf-8")
    assert "UMask=0077" in install
    assert 'install -d -m 0700 -o mud -g mud -- "$APP/$dir"' in install
    assert "ProtectSystem=strict" in install
    assert "ReadWritePaths=$APP/data $APP/results" in install


def test_installation_creates_a_trusted_checkout_and_virtualenv():
    install = INSTALLER.read_text(encoding="utf-8")
    assert "sudo -u mud git" not in install
    assert not re.search(r"\bchown\s+-R\b", install)
    assert 'root_dir "$APP" && root_dir "$APP/.git"' in install
    assert 'git clone --depth 1 "$REPO" "$stage/app"' in install
    assert 'root_dir "$APP/.venv"' in install


def test_public_dashboard_imports_without_heavy_packages():
    # 작은 서버에는 fastapi·uvicorn·jinja2만 설치한다. 공개 화면이 다른 묶음을 요구하면 서버가 뜨지 않는다.
    import subprocess
    import sys
    code = (
        'import sys\n'
        'for name in ("numpy", "polars", "sklearn"): sys.modules[name] = None\n'
        'import mud.web'
    )
    assert subprocess.run([sys.executable, '-c', code]).returncode == 0


def test_guard_requirements_match_extra():
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    guard = (ROOT / "requirements-guard.txt").read_text(encoding="utf-8").splitlines()
    assert project["optional-dependencies"]["guard"] == guard
    assert {line.split(">=")[0] for line in guard} == {"fastapi", "uvicorn"}


def test_installed_gate_reads_wordlist(workdir):
    import shutil
    import subprocess
    import sys
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = project["tool"]["setuptools"]["package-data"]["configs"]
    source = ROOT / "configs"
    filename = "honeywords_en.txt"
    assert any(source / filename in source.glob(pattern) for pattern in patterns)

    # 설치 때처럼 두 꾸러미를 나란히 두고 저장소 밖에서 불러온다.
    installed = workdir / "site-packages"
    (installed / "configs").mkdir(parents=True)
    shutil.copyfile(source / filename, installed / "configs" / filename)
    shutil.copytree(ROOT / "mud", installed / "mud", ignore=shutil.ignore_patterns("__pycache__"))
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
for module in ("numpy", "polars", "sklearn"):
    sys.modules[module] = None
from mud import gate

words = gate._wordlist()
assert gate.WORDLIST.is_relative_to(sys.argv[1])
assert words and sorted(set(words)) == list(words)
assert all(word.isascii() and word.isalpha() and word.islower() and 3 <= len(word) <= 9 for word in words)
'''
    subprocess.run([sys.executable, "-S", "-B", "-c", code, str(installed)], cwd=workdir, check=True)


def test_guard_runtime_works_with_only_standard_library(workdir, monkeypatch):
    import json
    import secrets
    import subprocess
    import sys

    from mud import combokey, honeycheck, lite, vault
    from mud.generator import sample_chunk
    from mud.profiles import load_profile

    root, bundle, source = (workdir / name for name in ("vault", "records.vault", "input.csv"))
    spec, _ = combokey._settings(None)
    sample_chunk(4, 0, 141, spec).select(lite.CUSTOMER_COLUMNS).write_csv(source)
    original = vault._read_csv(source)[1][0]
    vault.initialize(root, workdir / "shares")
    vault.Vault(root).seal(source, bundle)
    profile = workdir / "field-profile.json"
    profile.write_bytes((ROOT / "configs" / "profiles" / "plant_sensors.json").read_bytes())
    field_model = load_profile(profile)
    columns = [name for name, column in field_model.columns.items()
               if column["type"] in {"category", "uniform", "normal", "lognormal", "by_category"}]
    field_model.generate(4, 142).select(columns).write_csv(source)
    vault.Vault(root).seal(source, workdir / "field.vault", profile=profile)
    profile.unlink()
    check_key = secrets.token_bytes(32)
    (workdir / "check.key").write_bytes(check_key)
    tag = honeycheck.identifier_digest(check_key, "phone", original["phone"])
    (workdir / "ledger.json").write_text(json.dumps({
        "format": honeycheck.FORMAT, "version": 1, "columns": ["phone"], "lists": {"시험": [tag]},
    }), encoding="utf-8", newline="\n")
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    code = '''
import sys
from pathlib import Path
for name in ("numpy", "polars", "sklearn", "pandas", "fastapi", "uvicorn"):
    sys.modules[name] = None
from mud import combokey, gate, honeycheck, vault, vault_service

workdir = Path(sys.argv[1])
instance = vault.Vault(workdir / "vault", workdir / "records.vault", response_floor=0)
row = instance.open_row(min(instance._real), caller="조회")
assert instance.lookup("phone", row["phone"], caller="조회") == row
guard = gate.Gate(workdir / "gate", max_fails=2, vault=instance, decoy_on_lockout=True)
assert guard.attempt("시험 계정", ok=False, caller="시험").action == "deny"
result = guard.attempt("시험 계정", ok=False, caller="시험")
assert result.action == "decoy"
fake = instance.open_row(min(instance._real), caller="시험")
assert fake != row
instance._layout.encode(fake)
copies = guard.decoy_export(result.decoy_seed, 8)
assert all(copy["phone"] != row["phone"] for copy in copies)
assert guard.check_token("phone", copies[0]["phone"])
standalone = gate.Gate(workdir / "standalone", max_fails=1, decoy_on_lockout=True)
seed = standalone.attempt("시험 계정", ok=False).decoy_seed
assert standalone.decoy_records(seed, 1)
field = vault.Vault(workdir / "vault", workdir / "field.vault", response_floor=0)
assert field.open_row(min(field._real), caller="분야")
field.set_honey("분야")
field._layout.encode(field.open_row(-1, caller="분야"))
checker = honeycheck.Checker(workdir / "ledger.json", workdir / "check.key")
assert checker.check("phone", row["phone"]) == "decoy"
assert checker.check("phone", "") == "unknown"
'''
    subprocess.run([sys.executable, "-S", "-B", "-c", code, str(workdir)], cwd=ROOT, check=True)
