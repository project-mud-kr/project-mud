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
