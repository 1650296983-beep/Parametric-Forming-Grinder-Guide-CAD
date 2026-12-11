from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    os.name == "nt",
    reason="start_web.sh is a POSIX development entrypoint; Linux CI validates it.",
)
def test_start_web_script_has_valid_bash_syntax() -> None:
    script = PROJECT_ROOT / "scripts" / "start_web.sh"

    result = subprocess.run(
        ["bash", "-n", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_start_web_script_does_not_require_login_secrets() -> None:
    script = (PROJECT_ROOT / "scripts" / "start_web.sh").read_text(encoding="utf-8")

    assert "CAD_ADMIN_PASSWORD" not in script
    assert "CAD_SESSION_SECRET" not in script


def test_start_web_script_hardening_guards() -> None:
    script = (PROJECT_ROOT / "scripts" / "start_web.sh").read_text(encoding="utf-8")

    assert "PYTHON_BIN" in script
    assert "--max-time" in script
    assert '"status":"ok"' in script
    assert 'rm -f "$API_LOG"' in script
    assert "command -v lsof" in script
