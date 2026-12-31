"""No live board, clipboard, browser, client setup or visible windows."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from base64 import b64encode
from pathlib import Path

import pytest


def test_instructions_are_standalone_and_do_not_read_keys(tmp_path, api):
    from agents import desktop

    key = tmp_path / "Crew's ! (kit) $x" / "agent.key"
    assert not key.exists()
    snippet = desktop.instructions("Other MCP", key)
    server = json.loads(snippet)["mcpServers"]["crew"]
    assert Path(server["command"]).is_absolute()
    assert not server["command"].lower().endswith("pythonw.exe")
    script = Path(desktop.__file__).with_name("crew.py").resolve()
    assert server["args"] == ["-I", "-S", str(script), "--key-file", str(key), "mcp"]
    cmd = desktop.instructions("Hermes", key)
    assert cmd.startswith("hermes.exe mcp add crew --command ")
    assert "--args '-I' '-S'" in cmd and "Crew''s ! (kit) $x" in cmd
    assert cmd.endswith("'mcp'")
    assert desktop.instructions("CLI", key).endswith("'alerts'")
    assert not api.calls and not key.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_powershell_preserves_arguments(tmp_path, api, monkeypatch):
    from agents import desktop

    folder = tmp_path / "McCoy’s ! (& `$x) ' kit"
    folder.mkdir()
    key = folder / "test.key"
    # Substitute an argv recorder for the client. No Hermes dispatch or settings.
    probe = tmp_path / "argv.py"
    probe.write_text("import json,sys; print(json.dumps(sys.argv[1:]))", encoding="utf8")
    monkeypatch.setattr(desktop, "SCRIPT", folder / "crew.py")
    command = desktop.instructions("Hermes", key)
    cli = f"& '{desktop.PYTHON}' '{probe}'" + command.removeprefix("hermes.exe")
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [
            ps,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            b64encode(cli.encode("utf-16le")).decode(),
        ],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == [
        "mcp",
        "add",
        "crew",
        "--command",
        str(desktop.PYTHON),
        "--args",
        "-I",
        "-S",
        str(desktop.SCRIPT),
        "--key-file",
        str(key),
        "mcp",
    ]


@pytest.fixture
def device(api, tmp_path, monkeypatch):
    path = tmp_path / "Crew's ! (kit)" / "device.key"
    monkeypatch.setenv("CREW_AGENT_KEY_FILE", str(path))
    token = os.environ.pop("CREW_AGENT_KEY")
    api.device = secrets.token_urlsafe(32)
    api.routes["device/start"] = [
        (
            200,
            {
                "user_code": "WXYZ-1234",
                "device_code": api.device,
                "verification_uri": "https://unexpected.invalid",
                "interval": 1,
                "expires_in": 60,
            },
        )
    ]
    api.routes["device/token"] = [(200, {"key": token})]
    return path, token


@pytest.fixture
def wizard(device):
    if os.name != "nt":
        pytest.skip("offscreen Windows widgets")
    import tkinter as tk

    from agents import desktop

    root = tk.Tk()
    root.withdraw()
    ui = desktop.Wizard(root)
    try:
        yield ui
    finally:
        ui.cancel()
        root.destroy()


def until(wizard, state):
    deadline = time.monotonic() + 6
    while wizard.state != state and time.monotonic() < deadline:
        wizard.root.update()
        time.sleep(0.01)
    assert not wizard.root.winfo_ismapped()
    assert wizard.state == state


def test_pair_and_copy_offscreen(api, device, wizard, monkeypatch):
    path, token = device
    copied, opened = [], []
    monkeypatch.setattr(os, "startfile", opened.append)
    monkeypatch.setattr(wizard.root, "clipboard_clear", copied.clear)
    monkeypatch.setattr(wizard.root, "clipboard_append", copied.append)
    assert wizard.state == "new" and not api.calls
    wizard.buttons["Other MCP"].invoke()
    wizard.buttons["Get pairing code"].invoke()
    until(wizard, "waiting")
    assert wizard.code == "WXYZ-1234" and not opened and not path.exists()
    wizard.buttons["Open Crew"].invoke()
    assert opened == [api.origin + "/crew/#pair"]
    until(wizard, "paired")
    assert path.read_text() == token and not api.leak
    # Long MCP JSON needs a visible scroll affordance for review before copying.
    assert wizard.root.tk.call("winfo", "class", str(wizard.scroll)) == "TScrollbar"
    for client, marker in [("Other MCP", "mcpServers"), ("Hermes", "hermes.exe"), ("CLI", "alerts")]:
        wizard.buttons[client].invoke()
        wizard.buttons["Copy JSON" if client == "Other MCP" else "Copy command"].invoke()
        assert len(copied) == 1 and marker in copied[0]
        assert all(secret not in copied[0] for secret in (api.device, token, "WXYZ-1234"))
    assert [c[1] for c in api.calls] == ["device/start", "device/token"]


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_launcher_isolated_boot_and_cli(api, device, tmp_path):
    package = tmp_path / "Extracted (team) ! & crew"
    package.mkdir()
    for name in ("desktop.py", "crew.py", "Connect Crew.cmd"):
        shutil.copy(Path(__file__).resolve().parents[1] / name, package)
    # Working directory and PYTHONPATH are not trusted.
    (tmp_path / "tkinter.py").write_text("raise RuntimeError('unsafe import')")
    (tmp_path / "python.cmd").write_text("@exit /b 91")
    env = dict(os.environ, PYTHONPATH=str(tmp_path), PATH=str(tmp_path))
    cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"

    def launch(args):
        return subprocess.run(
            f'"{cmd}" /d /v:off /c call "{package / "Connect Crew.cmd"}" {args}',
            check=False,
            cwd=tmp_path,
            env=env,
            input="2\nn\n\n",
            text=True,
            capture_output=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    for _ in range(2):
        check = launch("--setup-only")
        assert check.returncode == 0 and "Crew desktop ready" in check.stdout, check
    if (Path(os.environ["SystemRoot"]) / "py.exe").is_file():
        # Do not let the known python.org paths mask a broken default py -3.
        env.update(LOCALAPPDATA=str(tmp_path), ProgramFiles=str(tmp_path))
        versioned = launch("--setup-only")
        assert versioned.returncode == 0 and "Crew desktop ready" in versioned.stdout, versioned
        env.update(LOCALAPPDATA=os.environ["LOCALAPPDATA"], ProgramFiles=os.environ["ProgramFiles"])
    assert "mcpServers" in launch("--cli").stdout
    (package / "desktop.py").unlink()
    assert "mcpServers" in launch("").stdout
    assert not list(package.glob("__pycache__"))
    assert not device[0].exists() and not api.calls


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_launch_reports_failure_if_the_hidden_window_cannot_initialize(tmp_path, monkeypatch, api):
    from agents import desktop

    # Tcl can work while the window fails to load Tk resources. Exercise the
    # real detached launcher with a failing program, never open a real window.
    child = tmp_path / "no Tk resources.py"
    child.write_text("raise SystemExit(1)", encoding="utf8")
    monkeypatch.setattr(desktop, "__file__", str(child))
    monkeypatch.setattr(sys, "argv", [str(child), "--launch"])
    monkeypatch.setenv("CREW_AGENT_KEY_FILE", str(tmp_path / "unused.key"))
    assert desktop.main() == 1
    assert not api.calls


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_no_python_fails_without_network_or_prompt(tmp_path, api):
    # Emulate an empty installation in a child process. Don't touch the registry.
    empty = tmp_path / "empty"
    (empty / "System32").mkdir(parents=True)
    launcher = Path(__file__).resolve().parents[1] / "Connect Crew.cmd"
    cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
    wrap = tmp_path / "missing.cmd"
    wrap.write_text(
        '@echo off\nset "SystemRoot=%~dp0empty"\nset "LocalAppData=%~dp0empty"\n'
        'set "ProgramFiles=%~dp0empty"\ncall "%crew_launcher%" --setup-only\n'
    )
    run = subprocess.run(
        [cmd, "/d", "/c", r".\missing.cmd"],
        cwd=tmp_path,
        env=dict(os.environ, crew_launcher=str(launcher)),
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert run.returncode != 0 and "python.org" in run.stdout
    assert not api.calls


@pytest.mark.parametrize("cancel", [False, True])
def test_stop_or_decline_does_not_save(api, device, wizard, cancel):
    api.routes["device/token"] = [(400, {"detail": api.device})]
    wizard.buttons["Get pairing code"].invoke()
    until(wizard, "waiting")
    if cancel:
        wizard.buttons["Cancel"].invoke()
    until(wizard, "failed")
    assert wizard.code == "" and not device[0].exists()
    assert "Get pairing code" in wizard.buttons
    assert not any(label.startswith("Copy") for label in wizard.buttons)
    assert len(api.calls) == (1 if cancel else 2)


@pytest.mark.skipif(os.name != "nt", reason="offscreen Windows widgets")
def test_saved_key_clipboard_failure_and_retry(api, device, monkeypatch):
    import tkinter as tk

    from agents import desktop

    path, token = device
    path.parent.mkdir()
    path.write_text(token)
    root = tk.Tk()
    root.withdraw()
    try:
        ui = desktop.Wizard(root)
        assert ui.state == "existing" and "Get pairing code" not in ui.buttons
        assert token not in ui.snippet

        def busy():
            raise tk.TclError("busy")

        monkeypatch.setattr(root, "clipboard_clear", busy)
        ui.buttons["Copy command"].invoke()
        assert "clipboard" in ui.note.cget("text").lower()
        assert not api.calls and path.read_text() == token
    finally:
        root.destroy()


def test_browser_error_leaves_manual_pairing_available(api, device, wizard, monkeypatch):
    def unavailable(url):
        raise OSError("No handler")

    monkeypatch.setattr(os, "startfile", unavailable)
    wizard.buttons["Get pairing code"].invoke()
    until(wizard, "waiting")
    wizard.buttons["Open Crew"].invoke()
    assert "manually" in wizard.note.cget("text")
    assert api.origin + "/crew/#pair" in wizard.note.cget("text")
    wizard.buttons["Cancel"].invoke()
    until(wizard, "failed")


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_standalone_setup_preserves_powershell_path_arguments(tmp_path, api):
    # Parse the standalone fallback exactly as printed. Never execute its output.
    folder = tmp_path / "McCoy’s ‘session’ ‚one‛ & O'Neil; $Crew"
    folder.mkdir()
    helper = folder / "crew.py"
    shutil.copy(Path(__file__).resolve().parents[1] / "crew.py", helper)
    key = folder / "team’s key.file"
    setup = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-S", "-B", helper, "--key-file", key, "setup"],
        input="1\nn\n",
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    line = next(line for line in setup.stdout.splitlines() if line.startswith("hermes mcp add "))
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    parse = """
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $tokens = $errors = $null
        $tree = [Management.Automation.Language.Parser]::ParseInput(
            $env:CREW_ARGUMENT_TEST, [ref]$tokens, [ref]$errors)
        if ($errors.Count -or $tree.EndBlock.Statements.Count -ne 1) { exit 6 }
        $parts = $tree.EndBlock.Statements[0].PipelineElements
        if ($parts.Count -ne 1) { exit 7 }
        $parts[0].CommandElements | ForEach-Object { $_.Value } | ConvertTo-Json -Compress
    """
    result = subprocess.run(
        [ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", parse],
        env={**os.environ, "CREW_ARGUMENT_TEST": line},
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert result.returncode == 0, "Expected one complete PowerShell statement"
    assert json.loads(result.stdout) == [
        "hermes",
        "mcp",
        "add",
        "crew",
        "--command",
        sys.executable,
        "--args",
        "-I",
        "-S",
        str(helper.resolve()),
        "--key-file",
        str(key),
        "mcp",
    ]
    assert not key.exists() and not api.calls
