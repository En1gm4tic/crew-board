"""Isolated interpreter target. No CLI, gateway, LLM, user profile, or real credential access."""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path


def check():
    path, origin, tid = sys.argv[1:]
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", origin)
    home = Path(os.environ["HERMES_HOME"])
    assert home.name == "qa-home" and home.parent == Path.cwd().parents[2]
    import yaml
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
    from tools.calls import _tool_result_observer_fields

    manifest = PluginManifest(
        **yaml.safe_load((Path(path) / "plugin.yaml").read_text(encoding="utf8")),
        source="user",
        path=path,
    )
    manager = PluginManager(scope_key=str(home), owner_home=home)
    manager._cli_ref = object()  # The host's own CLI surface + launch directory implementation.
    ctx = PluginContext(manifest, manager)
    assert ctx.session_surface() == "cli" and Path(ctx.session_cwd()) == Path.cwd()
    spec = importlib.util.spec_from_file_location("qa_crew", Path(path) / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ORIGIN = origin
    module.register(ctx)

    def turn(session):
        return [
            r
            for r in manager.invoke_hook(
                "pre_llm_call",
                session_id=session,
                parent_session_id="",
                user_message="No forwarding",
                is_first_turn=True,
                platform="cli",
            )
            if r
        ]

    original = Path.cwd()
    os.chdir(home)
    assert not turn("outside")
    os.chdir(original)
    assert turn("new") == [{"context": f"Crew: 1 unread; thread IDs: {tid}."}]
    assert not turn("new")
    body = json.dumps({"output": "example", "exit_code": 0})
    status, kind, detail = _tool_result_observer_fields("terminal", body)
    result = manager.invoke_hook(
        "transform_tool_result",
        session_id="active",
        tool_name="terminal",
        args={},
        result=body,
        status=status,
        error_type=kind,
        error_message=detail,
        duration_ms=12,
    )
    assert len(result) == 1 and json.loads(result[0]) == {
        **json.loads(body),
        "crew_alert": {"unread": 1, "ids": [int(tid)]},
    }
    print(
        "SCOPED HOST ALERTS OK: real Hermes plugin context + dispatcher; project-entry and active-work IDs only; skipped outside workspace"
    )


if __name__ == "__main__":
    check()
