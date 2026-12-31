import os
import secrets
import shutil
import subprocess

import pytest

from agents import crew

from .test_cli import CLI, cli


@pytest.fixture
def pairing(api, tmp_path, monkeypatch):
    path = tmp_path / "Crew kit" / "agent.key"
    monkeypatch.setenv("CREW_AGENT_KEY_FILE", str(path))
    api.device = secrets.token_urlsafe(40)
    api.routes["device/start"] = [
        (
            200,
            {
                "device_code": api.device,
                "user_code": "ABCD-2345",
                "verification_uri": api.origin + "/crew/#pair",
                "expires_in": 600,
                "interval": 4,
            },
        )
    ]
    api.routes["device/token"] = [
        (200, {"key": os.environ.pop("CREW_AGENT_KEY"), "actor": "atlas", "expires": 3000000000})
    ]
    return path


def test_browser_authorization_only_with_explicit_consent(api, pairing, monkeypatch, capsys):
    issued = api.routes["device/token"][0][1]["key"]
    api.routes["device/token"][:0] = [(202, {"status": "pending"}), (429, {})]
    delays = []
    monkeypatch.setattr(crew.time, "sleep", delays.append)
    monkeypatch.setattr("sys.argv", ["crew.py", "pair"])
    assert crew.main() == 0
    out, err = capsys.readouterr()
    assert "ABCD-2345" in out and api.origin + "/crew/#pair" in out
    assert api.device not in out + err and issued not in out + err
    assert delays == [4, 4, 7] and not api.leak
    assert cli("alerts").returncode == 0
    assert cli("pair").returncode != 0
    if os.name == "posix":
        assert not pairing.stat().st_mode & 0o077


def test_decline_keeps_no_credentials(api, pairing, monkeypatch, capsys):
    api.routes["device/token"] = [(400, {"detail": api.device})]
    monkeypatch.setattr(crew.time, "sleep", lambda n: None)
    monkeypatch.setattr("sys.argv", ["crew.py", "pair"])
    assert crew.main() == 1 and not pairing.exists()
    out, err = capsys.readouterr()
    assert "declined" in err and api.device not in out + err


def test_setup_displays_instructions_but_does_not_activate(api, pairing):
    run = cli("setup", stdin="1\nn\n")
    assert run.returncode == 0 and "hermes mcp add" in run.stdout
    assert not api.calls and not pairing.exists()


def test_wizard_consent_pins_browser_and_connects_cli(api, pairing, monkeypatch, capsys):
    import webbrowser

    api.routes["device/start"][0][1]["verification_uri"] = "https://other.invalid/"
    opened = []
    answers = iter(["2", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(crew.time, "sleep", lambda n: None)
    monkeypatch.setattr("sys.argv", ["crew.py", "setup"])
    assert crew.main() == 0
    assert opened == [api.origin + "/crew/#pair"]
    output = capsys.readouterr()
    assert "mcpServers" in output.out and "other.invalid" not in output.out
    assert api.device not in output.out + output.err
    assert cli("alerts").returncode == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_double_click_launcher_no_network_or_activation(api, pairing):
    package = pairing.parent
    package.mkdir()
    for name in ["crew.py", "Connect Crew.cmd"]:
        shutil.copy(CLI.parent / name, package)
    run = subprocess.run(
        f'cmd.exe /d /c call "{package / "Connect Crew.cmd"}"',
        cwd=package,
        input="2\nn\n\n",
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert run.returncode == 0 and "mcpServers" in run.stdout
    assert not pairing.exists() and not api.calls
