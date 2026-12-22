"""Local outbound markings only. Queue selection depends on driver and AP policy."""
from . import tune_bridge as bridge

POLICY_NAME = "CampusNetKit-WMM"


def status():
    return bridge.call("qos", admin=False, op="status")


def apply():
    return bridge.experiment("qos", "apply")


def remove():
    return bridge.experiment("qos", "remove")


def describe(state):
    policies = state.get("policies") or []
    lines = []
    for p in policies:
        lines.append("发现同名策略：%s（DSCP %d / 802.1p %d / 配置文件 %s）" % (
            p.get("name"), p.get("dscp", -1), p.get("priority", -1), p.get("profile")))
    if not policies:
        lines.append("未发现本地同名策略")
    lines.append("TCP 拥塞控制：%s" % (state.get("congestion") or "?"))
    return "\n".join(lines)
