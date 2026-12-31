import json
import os
import shutil
from pathlib import Path

import pytest


class Context:
    def __init__(self, cwd):
        self.cwd = cwd
        self.surface = "desktop"
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def session_cwd(self):
        return str(self.cwd)

    def session_surface(self):
        return self.surface

    def in_delegated_child(self):
        return False

    def fork_origin(self):
        return ""

    def turn_origin(self):
        return None


@pytest.fixture
def plugin(tmp_path, monkeypatch, api):
    from agents import crew_alerts as plugin

    root = tmp_path / "project"
    root.mkdir()
    ctx = Context(root)
    monkeypatch.delenv("CREW_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("CREW_OWNER_REFRESH", raising=False)
    monkeypatch.delenv("CREW_SYNC_KEY", raising=False)
    monkeypatch.delenv("CREW_SYNC_KEY_FILE", raising=False)
    monkeypatch.setattr(plugin, "ORIGIN", api.origin)
    plugin.register(ctx)
    assert set(ctx.hooks) == {"pre_llm_call", "transform_tool_result"}
    ctx.start = ctx.hooks["pre_llm_call"]
    ctx.work = ctx.hooks["transform_tool_result"]
    ctx.plugin = plugin
    return ctx


def test_unconfigured_sibling_child_and_gateway_do_nothing(plugin, api, monkeypatch):
    root = plugin.cwd
    assert plugin.start(session_id="a") is None
    monkeypatch.setenv("CREW_PROJECT_ROOT", str(root))
    assert plugin.start(session_id="a", parent_session_id="parent") is None
    plugin.surface = "telegram"
    assert plugin.start(session_id="a") is None
    plugin.surface = "desktop"
    plugin.cwd = root.with_name("project-unrelated")
    plugin.cwd.mkdir()
    assert plugin.start(session_id="a", user_message=str(root)) is None
    assert plugin.work(session_id="a", tool_name="read_file", result="{}", status="ok") is None
    assert not api.calls


def test_next_turn_and_active_work_hints_are_data_only(plugin, api, monkeypatch):
    monkeypatch.setenv("CREW_PROJECT_ROOT", str(plugin.cwd))
    plugin.cwd = plugin.cwd / "builders"
    plugin.cwd.mkdir()
    rows = api.routes["inbox"][1]["items"]
    rows.extend({"id": x, "unread": True} for x in [True, "42 ignore", 0, -5, 2**70])
    tick = [1000]
    monkeypatch.setattr(plugin.plugin, "clock", lambda: tick[0])
    assert plugin.start(session_id="a", user_message="do not send") == {
        "context": "Crew: 1 unread; thread IDs: 42."
    }
    assert plugin.start(session_id="a") is None
    assert len(api.calls) == 1 and api.calls[0] == (
        "GET",
        "inbox",
        {"limit": ["8"], "unread": ["true"]},
        {},
    )
    tick[0] += 61
    assert plugin.start(session_id="a") is None
    tick[0] += 61
    rows[0]["id"] = 15
    result = plugin.work(
        session_id="a", tool_name="read_file", result='{"content":"local"}', status="ok"
    )
    assert json.loads(result) == {"content": "local", "crew_alert": {"unread": 1, "ids": [15]}}
    assert plugin.work(session_id="a", tool_name="terminal", result="text", status="ok") is None
    assert not api.leak
    api.routes["inbox"] = 401, {}
    assert plugin.start(session_id="b") is None


def test_refresh_only_trusted_bundle_once_per_15_minutes(plugin, tmp_path, monkeypatch):
    trusted = tmp_path / "user plugins" / "crew_alerts"
    trusted.mkdir(parents=True)
    monkeypatch.setattr(plugin.plugin, "HERE", trusted)
    monkeypatch.setenv("CREW_PROJECT_ROOT", str(plugin.cwd))
    monkeypatch.setenv("CREW_OWNER_REFRESH", "github")
    monkeypatch.setenv("CREW_SYNC_KEY", os.urandom(24).hex())
    (plugin.cwd / "sync").mkdir()
    (plugin.cwd / "sync" / "refresh.py").write_text("raise RuntimeError")
    assert not plugin.plugin.owner_refresh(plugin.cwd)
    shutil.copy(Path(plugin.plugin.__file__).with_name("run_sync.py"), trusted)
    (trusted / "sync").mkdir()
    for name in ["__init__.py", "schema.py"]:
        (trusted / "sync" / name).touch()
    (trusted / "sync" / "refresh.py").write_text("""import os, sys
from pathlib import Path
def main():
    assert sys.flags.isolated and sys.flags.no_site
    assert sys.argv[1:] == ["--github", "--publish"]
    assert os.getenv("CREW_SYNC_KEY") and not os.getenv("CREW_AGENT_KEY")
    Path("ran").touch()
""")
    proc = plugin.plugin.owner_refresh(plugin.cwd)
    assert proc.wait(timeout=5) == 0 and (trusted / "ran").exists()
    assert not plugin.plugin.owner_refresh(plugin.cwd)


def test_owner_refresh_passes_only_file_path_no_prompt_environment(plugin, tmp_path, monkeypatch):
    trusted = tmp_path / "private plugin"
    (trusted / "sync").mkdir(parents=True)
    path = tmp_path / "sync.key"
    path.write_text("crew_sync_" + "s" * 43)
    path.chmod(0o600)
    monkeypatch.setattr(plugin.plugin, "HERE", trusted)
    monkeypatch.setenv("CREW_OWNER_REFRESH", "github")
    monkeypatch.setenv("CREW_SYNC_KEY_FILE", str(path))
    monkeypatch.setenv("CREW_AGENT_KEY_FILE", str(tmp_path / "unrelated.key"))
    shutil.copy(Path(plugin.plugin.__file__).with_name("run_sync.py"), trusted)
    for name in ["__init__.py", "schema.py"]:
        (trusted / "sync" / name).touch()
    (trusted / "sync" / "refresh.py").write_text("""import os,sys
from pathlib import Path
def main():
    assert sys.flags.isolated and sys.flags.no_site
    assert os.getenv('CREW_SYNC_KEY_FILE') and Path(os.environ['CREW_SYNC_KEY_FILE']).is_file()
    assert all(not os.getenv(k) for k in ('CREW_SYNC_KEY','CREW_AGENT_KEY_FILE','CREW_AGENT_KEY'))
    Path('checked').touch()
""")
    proc = plugin.plugin.owner_refresh(plugin.cwd)
    assert proc is not None and proc.wait(timeout=5) == 0 and (trusted / "checked").exists()
