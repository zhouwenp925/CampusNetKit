"""JSON protocol to Windows PowerShell 5.1. Never construct shell commands."""
import base64
import json
import os
import re
import subprocess

from . import ROOT, DATA
from .runtime_paths import get_resource_dir, shortcut_target


def call(action, admin=False, **params):
    if os.name != "nt":
        raise RuntimeError("此操作需要 Windows 10/11")
    script = get_resource_dir() / "scripts" / "win_tune.ps1"
    request = json.dumps(dict(action=action, admin=admin, appDir=str(ROOT),
                              entry=shortcut_target(), **params)).encode()
    cmd = [os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell",
                        "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive",
           "-ExecutionPolicy", "Bypass", "-File", str(script),
           base64.b64encode(request).decode("ascii")]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = json.loads(proc.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise RuntimeError("PowerShell 未返回 JSON，请检查策略或权限 " +
                           proc.stderr.decode("utf-8", "replace")[:350]) from None
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("PowerShell 返回的操作结果无效")
    if not result["ok"]:
        raise RuntimeError(result.get("error") or "操作未完成，请检查权限")
    if proc.returncode or "data" not in result:
        raise RuntimeError("PowerShell 异常退出，请检查当前设置和恢复记录")
    return result["data"]


def snapshots():
    return [p.stem for p in sorted((DATA / "snapshots").glob("*.json"), reverse=True)
            if re.fullmatch(r"\d{8}-\d{6}-\d{7}-(tune|proxy|fuse|dns|links|smart|game|rollback)", p.stem)]


def rollback(name=None):
    items = snapshots()
    if not items or (name and name not in items):
        raise ValueError("未找到快照")
    selected = name or items[0]
    for kind, action in (("smart", "restore"), ("game", "gameoff")):
        session = DATA / (kind + "_session.json")
        if session.exists() and json.loads(session.read_text("utf-8"))["snapshot"] == selected:
            return call(action, admin=True, snapshot=selected)
    return call("rollback", admin=True, name=selected)


def tune(env, preset, apply=False, *, automatic=False, accept_restart=False):
    return call("tune" if apply else "preview", admin=apply,
                guid=env["guid"], profile=env["profile"], gateway=env["gateway"], preset=preset,
                automatic=automatic, acceptRestart=accept_restart)


def automatic_plan(net, preset):
    if net["medium"] == "Hotspot/Other":
        return {}
    plan = tune(net, preset, automatic=True)
    return dict(plan, changes=[op for op in plan.get("changes", [])
                               if isinstance(op, dict) and op.get("kind") in ("tcp","ac","dc")])


def experiment(action, op, **params):
    from . import telemetry
    try:
        result = call(action, admin=True, op=op, **params)
    except (RuntimeError, OSError):
        telemetry.record_experiment(action, op, None)
        raise
    telemetry.record_experiment(action, op, result)
    if result.get("result") == "conflict":
        raise RuntimeError(result["message"])
    return result
