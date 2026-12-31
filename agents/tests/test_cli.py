import json
import subprocess
import sys
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "crew.py"


def cli(*args, stdin=""):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(CLI), *args],
        input=stdin,
        capture_output=True,
        encoding="utf-8",
        timeout=8,
        check=False,
    )


def test_standalone_python_inbox_is_read_only(api):
    result = cli("inbox")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == api.routes["inbox"][1]
    assert api.calls == [("GET", "inbox", {"unread": ["true"], "limit": ["30"]}, {})]
    assert not api.leak


def test_untrusted_origin_and_redirect_are_not_followed(api, monkeypatch):
    api.routes["inbox"] = (302, {"detail": "not for output"})
    rejected = cli("inbox")
    assert rejected.returncode == 1 and "302" in rejected.stderr
    assert "not for output" not in rejected.stderr and not rejected.stdout
    monkeypatch.setenv("CREW_TEST_ORIGIN", api.origin + "/@other.invalid")
    assert cli("alerts").returncode == 1
    assert len(api.calls) == 1
