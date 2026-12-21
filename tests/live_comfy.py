"""Opt-in only. Run python -m pytest tests/live_comfy.py -m live_comfy."""
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.live_comfy
def test_real_comfy_generation():
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(__file__).with_name("test_e2e_comfy.py"))],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", timeout=900,
    )
    assert result.returncode == 0, result.stdout
    if "结果：SKIP" in result.stdout:
        pytest.skip(result.stdout)
    assert "结果：" in result.stdout and "通过" in result.stdout, result.stdout
