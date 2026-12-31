import os
import subprocess
import sys


def test_launcher_refuses_unsafe_origins_and_writes_no_tokens(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "board"],
        check=False,
        env={
            **os.environ,
            "CREW_DATA": str(tmp_path),
            "CREW_BIND": "0.0.0.0",
            "CREW_ORIGIN": "http://127.0.0.1:8890",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode != 0
    assert "only allowed on loopback" in result.stderr
    assert not list(tmp_path.glob("*.sqlite*"))
