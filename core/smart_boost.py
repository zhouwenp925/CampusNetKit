"""Read-only diagnosis, conservative planning and one transactional Windows change."""
from concurrent.futures import ThreadPoolExecutor
import json
import time

from . import DATA, dns_boost, launcher, link_quality, net_env, probe, proxy_fix, tune_bridge

SESSION = DATA / "smart_session.json"
GAME = DATA / "game_session.json"
DRIVER = DATA / "driver_session.json"
LOCK = DATA / "smart.lock"
OFFLINE = "当前未连网，请先检查 Wi-Fi 或网线"
PORTAL = "当前校园网尚未登录或已掉线，请先在浏览器完成登录，再点击加速。"
VPN = "当前流量经过虚拟或未知接口，已跳过物理网卡和 DNS 设置。"


def _progress(callback, percent, text):
    if callback:
        callback(percent, text)


def _optional(task, default, *args):
    try:
        return task(*args)
    except (RuntimeError, OSError, ValueError):
        return default


def _classify(net, wireless):
    if not net:
        return "未连接网络", "balanced"
    if net.get("hotspot"):
        return "手机热点", "balanced"
    if net["medium"] == "Wi-Fi":
        if len(wireless.get("current_network", [])) > 1:
            return "校园 Wi-Fi · 多热点", "stable"
        return "Wi-Fi", "balanced"
    if net["medium"] == "Ethernet":
        return "有线网络", "balanced"
    return "VPN / 虚拟或其他网络", "balanced"


def _disconnected(status, url=None, net=None):
    return dict(status=status, url=url, net=net or {}, ping={}, dns=[], proxy="UNKNOWN",
                server=None, label=_classify(net, {})[0], preset="balanced", wireless={})


def measure_path(net, count=20):
    """Same targets and workload on both sides. No active scan or DNS race."""
    primary = net["dns"][:1]
    ping = _optional(probe.benchmark, {}, net, probe.TARGET, count)
    # Only measure the current resolver here. Rank candidates outside this window.
    dns = _optional(dns_boost.rank, [], dict(dns=primary, dhcp=[]), primary) if primary else []
    return dict(ping=ping,dns=dns,**_optional(probe.https_sample,{"https":None}))


def same_path(a,b):
    def key(net):
        local = net.get("physical") or {}
        return (net.get("guid"), net.get("gateway"), net.get("profile"),
                local.get("guid"), local.get("gateway"))
    return key(a) == key(b)


def inspect_network_brief(progress=None, *, full=False, dns_enabled=True):
    _progress(progress, 6, "正在识别网络和登录状态")
    with ThreadPoolExecutor(2) as pool:
        detection = pool.submit(net_env.detect)
        try:
            net = net_env.active()
        except RuntimeError as e:
            if "无活动 IPv4 默认路由" not in str(e):
                raise
            net = None
        status, url = detection.result()
    if status != "online" or not net or not net.get("guid"):
        return _disconnected("portal" if status == "portal" else "offline", url, net)

    _progress(progress, 20, "正在测量延迟、丢包和网页解析速度")
    server = proxy_fix.current(static_only=True)
    measured = measure_path(net, 20 if full else 4)
    proxy = _optional(proxy_fix.inspect_proxy, "UNKNOWN", server)
    # Keep the measured primary value. Only probe alternative servers afterwards.
    primary = next(iter(measured["dns"]), {})
    slow = (primary.get("received") != len(dns_boost.DOMAINS) or
            primary.get("median_ms") is None or primary["median_ms"] > 60)
    if full and dns_enabled and slow and link_quality.usable_for_dns(probe.path_metrics(measured["ping"], net)):
        candidates = [x for x in dict.fromkeys(net["dns"][1:]+net["dhcp"]+list(dns_boost.CANDIDATES))
                      if x not in net["dns"][:1]]
        if candidates:
            measured["dns"] += _optional(dns_boost.rank, [], dict(dns=[],dhcp=[]), candidates)
    label, preset = _classify(net, {})
    return dict(status=status, url=None, net=net, label=label, preset=preset, wireless={},
                proxy=proxy, server=server, **measured)


def current_dns(info):
    primary = info["net"].get("dns", [])[:1]
    return next((row for row in info["dns"] if row["server"] in primary), None)


def dns_choice(info):
    """Only compare measured medians. A complete timeout gives no reliable delta."""
    net = info["net"]
    primary = current_dns(info)
    if net["medium"] == "Hotspot/Other" or not primary or primary["median_ms"] is None:
        return []
    count = len(dns_boost.DOMAINS)
    if primary["received"] == count and primary["median_ms"] <= 60:
        return []
    public = [row for row in info["dns"] if row["server"] in dns_boost.CANDIDATES
              and row["received"] == count and row["median_ms"] is not None
              and primary["median_ms"] - row["median_ms"] >= 20]
    return dns_boost.choose(net, sorted(public, key=lambda row: row["median_ms"])) if public else []


def decide(info, dns_enabled=True):
    if info["status"] != "online":
        return None
    net = info["net"]
    _, preset = _classify(net, info.get("wireless", {}))
    server = info.get("server")
    path = probe.path_metrics(info.get("ping",{}),net)
    if link_quality.shared_slowdown(path):
        server = None
    return dict(guid=net["guid"], profile=net["profile"], gateway=net["gateway"], preset=preset,
                expected=server if info["proxy"] == "DEAD" and proxy_fix.local(server) else None,
                servers=dns_choice(info) if dns_enabled and link_quality.usable_for_dns(path) else [], previousDns=net["dns"])


def measurements(ping):
    point = ping.get(probe.TARGET, {})
    if point.get("avg_ms") is None:
        return "外网测速暂无响应" if ping else "暂无测速数据"
    return "延迟 %g 毫秒   ·   丢包 %g%%" % (point["avg_ms"], point["loss_pct"])


def comparison(before, after):
    a, b = (row.get(probe.TARGET, {}) for row in (before, after))
    old, new = a.get("avg_ms"), b.get("avg_ms")
    if old is None or new is None:
        return "测速样本不足，暂时无法比较。"
    trend = ""
    if old and old != new:
        trend = "（%s %.0f%%）" % ("降低" if new < old else "上升", abs(new - old) * 100 / old)
    return "延迟 %g → %g 毫秒%s    丢包 %g%% → %g%%" % (
        old, new, trend, a["loss_pct"], b["loss_pct"])


def congestion(info):
    ping = info.get("ping", {})
    path = probe.path_metrics(ping,info["net"])
    if link_quality.shared_slowdown(path):
        return link_quality.advice(path)
    if (ping.get(probe.TARGET, {}).get("loss_pct") or 0) < 10:
        return ""
    if info.get("https") and ping.get(probe.SECONDARY, {}).get("loss_pct") == 0:
        return "主测点丢包，备用测点和 HTTPS 正常，无法据此判定断网。"
    return "外网探测出现丢包，请结合实体网关、备用测点和 HTTPS 结果判断。"


def _result(title, brief=None, details="", **extra):
    return dict(title=title, brief=brief, details=details, active=SESSION.exists(), **extra)


def _blocked(info):
    return _result(PORTAL if info["status"] == "portal" else OFFLINE, info)


def _retest(info,cancel=None):
    # Compare the same adapter, gateway and fixed external IP across both measurement windows.
    original = info["net"]
    deadline = time.monotonic() + 32
    current = None
    while time.monotonic() < deadline:
        if cancel is not None and cancel.is_set():
            return None
        current = _optional(net_env.active, None)
        if current and same_path(original, current):
            state, url = net_env.detect()
            if state == "portal":
                return _disconnected(state, url, current)
            if state == "online":
                result = measure_path(current)
                final = _optional(net_env.active, None)
                if not final or not same_path(current, final):
                    return None
                return dict(info, net=current, server=None, proxy="UNKNOWN", **result)
        if cancel is not None:
            cancel.wait(1)
        else:
            time.sleep(1)
    return None


def _describe(kinds):
    items = []
    if "user" in kinds:
        items.append("已关闭失效的本机代理")
    if set(kinds).intersection(("ac", "dc")):
        items.append("已调整无线电源计划")
    if "tcp" in kinds:
        items.append("已调整连接重试时间")
    if "dns" in kinds:
        items.append("已优选 DNS 并保留原地址")
    return "，".join(items)


def run_smart_boost(progress=None, dns_enabled=True):
    """One write request at most. PowerShell owns the baseline and its commit under a file lock."""
    with launcher.exclusive(LOCK):
        if SESSION.exists():
            return _result("加速设置已生效，无需重复应用。")
        info = inspect_network_brief(progress, full=True, dns_enabled=dns_enabled)
        plan = decide(info, dns_enabled)
        if not plan:
            return _blocked(info)
        _progress(progress, 40, "正在匹配当前网络的安全设置")
        net = info["net"]
        preview = tune_bridge.automatic_plan(net, plan["preset"])
        if plan["expected"]:
            now = proxy_fix.current(static_only=True)
            if now != plan["expected"] or proxy_fix.inspect_proxy(now) != "DEAD":
                plan["expected"] = None
        notes = [VPN] if net["medium"] == "Hotspot/Other" else []
        if not preview.get("changes") and not plan["expected"] and not plan["servers"]:
            notes.append(congestion(info) or "未发现有明确收益的调整，已保留原设置。")
            return _result("本次未修改设置", info, " ".join(notes))
        status, url = net_env.detect()
        if status != "online":
            return _blocked(_disconnected(status, url, net))
        _progress(progress, 53, "正在备份原设置，请允许 Windows 权限请求")
        changed = tune_bridge.call("smart", admin=True, **plan)
        if not changed.get("changed"):
            return _result("无需进一步调整", info, " ".join(notes))
        _progress(progress, 76, "已应用非驱动设置，正在重新确认路径")
        notes.insert(0, _describe(changed["kinds"]))
        _progress(progress, 85, "正在按相同条件复测")
        result = _retest(info)
        if not result:
            title = "已应用设置，网络尚未恢复或已切换，请刷新"
        elif result["status"] == "portal":
            title = "已应用设置，请重新登录网络"
        else:
            title = comparison(info["ping"], result["ping"])
            notes.append(congestion(result))
        _progress(progress, 100, "已完成")
        return _result(title, result, " ".join(x for x in notes if x),
                       before=info["ping"], after=result["ping"] if result else {})


def _restore(path, action):
    if not path.exists():
        return False
    saved = json.loads(path.read_text("utf-8"))
    tune_bridge.call(action, admin=saved.get("needsAdmin",True), snapshot=saved["snapshot"])
    if path.exists():
        raise RuntimeError("恢复未完成，已保留备份，请稍后重试")
    return True


def run_smart_restore(progress=None):
    with launcher.exclusive(LOCK):
        _progress(progress, 18, "正在核对加速前的备份")
        if not SESSION.exists():
            return _result("没有需要恢复的加速设置。")
        _progress(progress, 55, "正在按相反顺序恢复原设置")
        _restore(SESSION, "restore")
        _progress(progress, 100, "恢复完成")
        return _result("已恢复加速前的网络设置", details="已按备份还原本次加速涉及的设置。")


def toggle_game():
    with launcher.exclusive(LOCK):
        if _restore(GAME, "gameoff"):
            return "已恢复游戏模式开启前的设置。"
        net = net_env.active()
        if net["medium"] == "Hotspot/Other":
            return "请先连接实体网卡，再使用游戏模式。"
        tune_bridge.call("game", admin=True, **{k: net[k] for k in ("guid", "gateway", "profile")})
        return "已开启游戏模式，部分程序需要重新连接。"


def toggle_driver(restore):
    """Explicit GUI operation. Keep its encrypted baseline beyond history rotation."""
    with launcher.exclusive(LOCK):
        if DRIVER.exists() != restore:
            raise RuntimeError("恢复记录已变化，请刷新后重试")
        if restore:
            saved = json.loads(DRIVER.read_text("utf-8"))
            tune_bridge.call("driveroff", admin=True, snapshot=saved["snapshot"], acceptRestart=True)
            if DRIVER.exists():
                raise RuntimeError("恢复失败，已保留恢复记录")
            return "已恢复上次单独调整的网卡驱动设置。"
        net = net_env.active()
        if net["medium"] not in ("Wi-Fi","Ethernet"):
            return "当前默认路由不是实体网卡，未调整驱动。"
        result = tune_bridge.call("driver", admin=True, acceptRestart=True,
                                  **{k:net[k] for k in ("guid","profile","gateway")})
        if not result.get("changed"):
            return "未发现需要调整的驱动项。"
        return "已单独调整 %d 项驱动设置，可在这里恢复。" % len(result["changed"])
