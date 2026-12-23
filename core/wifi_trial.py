"""One explicit Wi-Fi comparison at a time. No new profiles or persistent pinning."""
import time

from . import DATA, launcher, net_env, probe, tune_bridge, wifi_pin
from .continuous_boost import LEASE
from .smart_boost import same_path
from .telemetry import fmt

SESSION = DATA / "aptrial_session.json"


class TrialError(RuntimeError):
    """Safe to display in the desktop application."""


def _matches(cur, origin, address):
    return (cur and cur.get("state")==1 and cur.get("profile")==origin["profile"]
            and cur.get("ssid")==origin["ssid"] and cur.get("bssid")==address)


def _check(wlan, net, origin, address):
    actual = net_env.active()
    if (actual.get("medium") != "Wi-Fi" or not same_path(actual,net)
            or not _matches(wlan.current(),origin,address)):
        raise TrialError("路径、网关或接入点发生变化，停止比较。")


def prepare():
    """Read-only scan. The candidate is shown to the user before association."""
    with launcher.exclusive(LEASE):
        if SESSION.exists():
            raise TrialError("请先恢复上一次试换的接入点。")
        net = net_env.active()
        if net.get("medium") != "Wi-Fi" or net.get("hotspot") or not probe.gateway_for(net):
            raise TrialError("仅在 Wi-Fi 直接上网时可试换。虚拟接口、手机热点或有线连接均保留现状。")
        with wifi_pin.Wlan(net["guid"]) as wlan:
            cur = wlan.current()
            if (cur["state"]!=1 or not cur["profile"] or not cur["ssid"] or not cur["bssid"]
                    or "\ufffd" in cur["ssid"] or not cur["ssid"].isprintable()):
                raise TrialError("无法确认已连接 Wi-Fi 的名称和配置，已跳过。")
            origin = {k:cur[k] for k in ("profile","ssid","bssid")}
            ssid, rows = wifi_pin.candidates(net,min_dbm=-100)
            source = next((r for r in rows if r["bssid"]==origin["bssid"]),None)
            if not source or not source.get("infrastructure") or ssid != origin["ssid"]:
                raise TrialError("扫描未确认原接入点，保留连接。")
            target = next((r for r in rows if r["bssid"] != origin["bssid"]
                           and r.get("infrastructure") and r["privacy"]==source["privacy"]
                           and r["dbm"] >= -72),None)
            if not target:
                raise TrialError("未找到信号足够的同名候选接入点。建议换位置或用网线对照。")
            _check(wlan,net,origin,origin["bssid"])
            return dict(net=net,origin=origin,target=target,source=source,at=time.monotonic())


def prompt(plan):
    a,b = plan["source"],plan["target"]
    return ("仅使用当前 Wi-Fi 的原有配置。网络 %s\n"
            "原接入点  %s  %s  %s dBm\n候选点      %s  %s  %s dBm\n\n"
            "同名不能证明热点可信。只在确认候选属于可信网络时继续。"
            "试换可能短暂断网或要求重新认证，请避开通话、游戏和远程连接。"
            "无明确改善会尝试切回。原接入点消失或驱动拒绝时可能需要手动重连。") % (
                plan["origin"]["ssid"],a["bssid"],a["channel"],a["dbm"],b["bssid"],b["channel"],b["dbm"])


def _measure(wlan,net,origin,address):
    _check(wlan,net,origin,address)
    if net_env.detect()[0] != "online":
        raise TrialError("连接不可用或需登录，无法比较。")
    results = probe.benchmark(net,probe.TARGET,20)
    if not probe.https_check():
        raise TrialError("HTTPS 请求未通过。")
    _check(wlan,net,origin,address)
    if any(not results.get(k,{}).get("received") or results[k]["sent"]!=20
           for k in (net["gateway"],probe.TARGET,probe.SECONDARY)):
        raise TrialError("网关或外网测点缺少有效回复，无法可靠比较。")
    return probe.path_metrics(results,net)


def worth_trying(p):
    return ((p["gw_loss"] >= 5 or p["gw_ms"] >= 50) and
            any(p[k+"loss"] >= 5 or p[k+"ms"] >= 100 for k in ("","other_")))


def improved(before,after):
    """Reject tradeoffs between loss and latency, or a regression on a control host."""
    better = {}
    for prefix in ("gw_","","other_"):
        old,new = before[prefix+"ms"],after[prefix+"ms"]
        loss = prefix+"loss"
        if after[loss] > before[loss] or new > old+max(5,old*.1):
            return False
        better[prefix] = before[loss]-after[loss] >= 5 or old-new >= max(15,old*.2)
    return better["gw_"] and (better[""] or better["other_"])


def _summary(p):
    return " · ".join("%s %s / %s" % (label,fmt(p[k+"ms"],"ms"),fmt(p[k+"loss"],"%"))
                      for k,label in (("gw_","网关"),("","主测点"),("other_","备用")))


def _return(wlan,origin,snapshot):
    # Never take over a different Wi-Fi network, even during a failed trial.
    current = wlan.current()
    if current["state"]==1 and (current["profile"]!=origin["profile"] or current["ssid"]!=origin["ssid"]):
        raise TrialError("当前 Wi-Fi 已不同，未强制重连。恢复记录已保留。")
    if not _matches(current,origin,origin["bssid"]):
        wlan.connect(origin["profile"],origin["ssid"],origin["bssid"])
        if not _matches(wlan.wait(origin["bssid"],timeout=12),origin,origin["bssid"]):
            raise TrialError("无法确认原接入点，已保留记录。请检查覆盖范围并重试恢复。")
    if not _matches(wlan.current(),origin,origin["bssid"]):
        raise TrialError("连接再次发生变化，已保留恢复记录。")
    tune_bridge.call("aptrial",op="clear",snapshot=snapshot)


def restore():
    with launcher.exclusive(LEASE):
        saved = tune_bridge.call("aptrial",op="load")
        if not saved.get("snapshot"):
            return "没有需要恢复的接入点。"
        with wifi_pin.Wlan(saved["guid"]) as wlan:
            _return(wlan,saved["origin"],saved["snapshot"])
        return "已核对原 Wi-Fi 接入点，恢复记录已清除。"


def run(plan):
    """Run only after the user approves this exact target. Retain recovery on failure."""
    net,origin = plan["net"],plan["origin"]
    target = plan["target"]["bssid"]
    with launcher.exclusive(LEASE), wifi_pin.Wlan(net["guid"]) as wlan:
        if SESSION.exists() or time.monotonic()-plan["at"] > 120:
            raise TrialError("扫描结果过期或存在恢复记录，请重新检查。")
        before = _measure(wlan,net,origin,origin["bssid"])
        summary = "原连接 · "+_summary(before)
        if not worth_trying(before):
            return "当前未复现网关和外网同时劣化，未切换。\n"+summary
        snapshot = tune_bridge.call("aptrial",op="save",origin=origin,guid=net["guid"],
                                    gateway=net["gateway"])["snapshot"]
        if not _matches(wlan.current(),origin,origin["bssid"]):
            tune_bridge.call("aptrial",op="clear",snapshot=snapshot)
            raise TrialError("原接入点已变化，未执行切换。")
        keep = False
        try:
            wlan.connect(origin["profile"],origin["ssid"],target)
            if not _matches(wlan.wait(target,timeout=12),origin,target):
                raise TrialError("驱动未确认目标接入点。")
            after = _measure(wlan,net,origin,target)
            summary += "\n候选点 · "+_summary(after)
            keep = improved(before,after)
            result = "本轮网关和外网均改善，暂留候选点。可点「恢复原接入点」。" if keep else "改善不足。"
        except (OSError,RuntimeError,ValueError) as exc:
            result = str(exc) if isinstance(exc,TrialError) else "候选连接或复测失败。"
        finally:
            if not keep:
                try:
                    _return(wlan,origin,snapshot)
                except (OSError,RuntimeError,ValueError) as exc:
                    raise TrialError("未确认恢复成功，请检查连接并点「恢复原接入点」重试。恢复记录已保留。") from exc
        return result+("" if keep else "已确认回到原接入点。")+"\n"+summary
