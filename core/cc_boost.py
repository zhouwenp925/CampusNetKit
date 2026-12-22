"""Explicit Internet-template experiments. The locked PowerShell transaction owns the baseline."""
from . import tune_bridge as bridge

CHOICES = ("CTCP", "CUBIC")


def status():
    return bridge.call("cc", op="status")


def apply(provider):
    target = provider.strip().upper()
    if target not in CHOICES:
        raise ValueError("仅支持 CTCP、CUBIC")
    return bridge.experiment("cc", "set", provider=target)


def restore():
    return bridge.experiment("cc", "restore")


def describe(state):
    lines = ["Internet 模板 TCP 拥塞控制：%s" % (state.get("internet") or "?")]
    for t in state.get("templates") or []:
        lines.append("  %-16s %s" % (t.get("name"), t.get("provider")))
    return "\n".join(lines)
