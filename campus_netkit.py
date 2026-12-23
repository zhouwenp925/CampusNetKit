"""CampusNetKit desktop entry and advanced CLI."""
import argparse
import json
import socket
import sys
import threading
import time

from core import dns_boost, fetcher, launcher, net_env, portal_guard, smart_boost, probe, proxy_fix
from core import tune_bridge as bridge
from core import continuous_boost, telemetry, wifi_scan, wifi_pin
from core import qos_boost, cc_boost
from core import runtime_paths
from core.version import APP_NAME, APP_VERSION

GAME = "游戏预设会尝试关闭 Nagle、加快 ACK。高丢包弱网上小包和重传可能增多，吞吐与延迟可能恶化。"


def show(data):
    print(json.dumps(data, indent=2, ensure_ascii=False) if not isinstance(data, str) else data)


def parser():
    p = argparse.ArgumentParser(prog="CampusNetKit", description="Windows 校园与通用网络工具箱")
    sub = p.add_subparsers(dest="cmd")
    p.add_argument("--version",action="version",version=APP_NAME+" v"+APP_VERSION)
    p.add_argument("--keepalive",action="store_true",help="独立后台守护")
    p.add_argument("--stop-keepalive",action="store_true",help="停止后台守护")
    sub.add_parser("check-update",help="只检查 GitHub 最新版本")
    for cmd, desc in [("env", "路由与门户"), ("wifi", "信道与多 AP"),
                      ("activity", "后台连接与传递优化"), ("proxy", "代理 TLS 检测"),
                      ("snapshots", "列出快照"), ("links", "创建桌面快捷方式"),
                      ("stop", "停止守护"), ("login", "用默认浏览器打开登录页"),
                      ("boost", "一键智能加速"), ("restore", "恢复加速前的设置")]:
        subcommand = sub.add_parser(cmd, help=desc)
        if cmd == "activity":
            subcommand.add_argument("--live", action="store_true", help="同时打开 Windows 资源监视器")
        if cmd == "boost":
            subcommand.add_argument("--watch",action="store_true",help="持续对比与自愈，Ctrl+C 仅停止监测，另用 restore 恢复设置")
            subcommand.add_argument("--interval",type=int,default=12,help="采样间隔（秒）")
    sub.add_parser("logs",help="本机会话对比")
    sub.add_parser("report",help="预览脱敏诊断报告").add_argument("session_id",nargs="?")
    for cmd in ("probe", "tune"):
        s = sub.add_parser(cmd, help="全链路体检" if cmd == "probe" else "调优预览或应用并前后测速")
        s.add_argument("--target", default=probe.TARGET)
        if cmd == "probe":
            s.add_argument("--pmtu", action="store_true")
        else:
            s.add_argument("--preset", choices=["stable", "balanced", "game"], default="stable")
            s.add_argument("--apply", action="store_true")
            s.add_argument("--accept-game-risk", action="store_true")
            s.add_argument("--accept-restart",action="store_true",help="允许一次性驱动调整重启网卡，可能短暂断网")
    s = sub.add_parser("ap", help="按 BSSID 锁定更空闲的同名 AP，避开拥挤接入点")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="列出同名 SSID 的可见 AP 并排序（默认）")
    mode.add_argument("--bench", action="store_true", help="逐个试连并测网关延迟，锁定最佳 AP")
    mode.add_argument("--bssid", help="锁定到指定 BSSID，如 02:00:00:00:00:01")
    mode.add_argument("--watch", action="store_true", help="守护：网关连续劣化时自动换到最佳 AP")
    s.add_argument("--interval", type=int, default=20, help="守护采样间隔（秒）")
    s.add_argument("--cycles", type=int, default=None, help="守护轮数，缺省无限")
    s.add_argument("--count", type=int, default=8, help="每个 AP 的网关探测包数")
    s.add_argument("--top", type=int, default=4, help="只试连排名前 N 个候选 AP")
    s.add_argument("--min-dbm", type=int, default=-78, help="候选 AP 的最低信号")
    mode.add_argument("--calm", action="store_true", help="防自动跳网，保留当前 Wi-Fi")
    mode.add_argument("--restore-calm", action="store_true", help="恢复本次改为手动的 Wi-Fi 配置")
    s = sub.add_parser("qos", help="试验性：本机上行 QoS 标记，调度效果取决于驱动与网络策略")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--apply", action="store_true", help="创建 CampusNetKit-WMM 策略（需要管理员）")
    g.add_argument("--remove", action="store_true", help="删除本工具创建的 QoS 策略（需要管理员）")
    s = sub.add_parser("cc", help="试验性：切换 Internet 模板 TCP 拥塞控制")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--set", type=str.lower, choices=[c.lower() for c in cc_boost.CHOICES], help="设置 Internet 模板算法")
    g.add_argument("--restore", action="store_true", help="恢复切换前保存的算法")
    s = sub.add_parser("dns", help="DNS 排行、应用或还原 DHCP")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--apply", action="store_true")
    g.add_argument("--dhcp", action="store_true")
    s.add_argument("--server", action="append", help="自选候选 IPv4，可多次指定")
    s = sub.add_parser("rollback", help="还原指定或最近快照")
    s.add_argument("name", nargs="?")
    s = sub.add_parser("clean", help="深度清理代理与 DNS 缓存")
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("fetch", help="直连分块下载")
    s.add_argument("url")
    s.add_argument("-o", "--output")
    s.add_argument("-j", "--workers", type=int, default=4)
    s.add_argument("-k", "--block-kb", type=int, default=256)
    s.add_argument("--timeout", type=float, default=10)
    s.add_argument("--max-retries", type=int, default=8, help="每块重试次数，0 为不限")
    s.add_argument("--sha256")
    s = sub.add_parser("keepalive", help="监控掉线，提醒登录并保护本机代理")
    s.add_argument("--interval", type=int, default=60)
    s.add_argument("--once", action="store_true")
    s.add_argument("--no-fuse", action="store_true")
    return p


def ap_table(rows, current):
    out = ["%-2s %-18s %-9s %5s %7s %7s" % ("#", "BSSID", "信道", "dBm", "同信道", "评分")]
    for i, r in enumerate(rows, 1):
        mark = "  <- 当前" if r["bssid"] == current else ""
        out.append("%-2d %-18s %-9s %5d %7d %7.1f%s" % (i, r["bssid"], r["channel"], r["dbm"],
                                                       r["cochannel"], r["score"], mark))
    return "\n".join(out)


def ap_report(a):
    if a.restore_calm:
        return wifi_pin.restore_calm()["message"]
    if a.calm:
        return wifi_pin.calm_others()["message"]
    net = net_env.active()
    if net.get("medium") != "Wi-Fi":
        return "当前上网接口不是 Wi-Fi（%s）。" % net.get("alias")
    guid = net.get("guid")
    with wifi_pin.Wlan(guid) as wlan:
        cur = wlan.current()
    ssid, rows = wifi_pin.candidates(net, a.min_dbm)
    if not cur.get("profile"):
        return "无线接口未连接，先连上 %s 再执行 ap。" % (ssid or net.get("profile"))
    cur_dbm = next((r["dbm"] for r in rows if r["bssid"] == cur.get("bssid")), None)
    head = "SSID %s · 当前 %s（%s dBm，%d Mbps）" % (ssid, cur.get("bssid"), cur_dbm if cur_dbm is not None else "?",
                                                 (cur.get("rx") or 0) // 1000)
    if not rows:
        return head + "\n未扫描到候选 AP（可调低 --min-dbm）。"
    if a.watch:
        print(head)
        wifi_pin.auto_guard(a.interval, cycles=a.cycles, min_dbm=a.min_dbm)
        return "守护已结束。"
    if a.bssid:
        target = a.bssid.lower()
        if target not in [r["bssid"] for r in rows]:
            return head + "\n" + ap_table(rows, cur.get("bssid")) + "\n\nBSSID %s 不在可见的 %s 列表里。" % (a.bssid, ssid)
        profile = cur.get("profile") or net.get("profile")
        with wifi_pin.Wlan(guid) as wlan:
            wlan.connect(profile, ssid, target)
            got = wlan.wait(target, timeout=10)
        if got and got["bssid"] == target:
            return head + "\n已锁定 %s（信道 %s）。" % (target, next(r["channel"] for r in rows if r["bssid"] == target))
        return head + "\n" + ap_table(rows, cur.get("bssid")) + \
            "\n\n按 BSSID 关联被拒绝，网卡回退到了 %s。部分驱动可能忽略指定 BSSID。" % (
                got["bssid"] if got else "未连接")
    if a.bench:
        logs = []
        report = wifi_pin.bench(net, cur.get("profile") or net.get("profile"), ssid, rows[:a.top],
                                count=a.count, log=logs.append)
        out = [head, ap_table(rows, cur.get("bssid")), "",
               "%-18s %-9s %6s %8s %8s %7s" % ("BSSID", "信道", "dBm", "平均ms", "p95ms", "丢包%")]
        for r in report["results"]:
            out.append("%-18s %-9s %6d %8s %8s %7s" % (
                r["bssid"], r["channel"], r["dbm"],
                "-" if r.get("avg_ms") is None else r["avg_ms"],
                "-" if r.get("p95_ms") is None else r["p95_ms"],
                "-" if r.get("loss_pct") is None else r["loss_pct"]))
        if report["best"]:
            out.append("")
            out.append("最佳 AP: %s" % report["best"])
            with wifi_pin.Wlan(guid) as wlan:
                final = wlan.current()
            out.append("当前连接: %s" % final.get("bssid"))
            if final.get("bssid") != report["best"]:
                out.append("说明: 按 BSSID 关联被驱动拒绝，实际连接以当前 BSSID 为准。")
        return "\n".join(out)
    return head + "\n" + ap_table(rows, cur.get("bssid"))


def proxy_report():
    server = proxy_fix.current()
    return {"direct_tls": probe.tls(), "system_proxy_tls": probe.tls(server) if server else "off"}


def qos_report(a):
    if not (a.apply or a.remove):
        return qos_boost.describe(qos_boost.status())
    result = qos_boost.apply() if a.apply else qos_boost.remove()
    return result["message"] + "\n仅影响本机上行与本机发出的 ACK。WMM 队列和调度取决于驱动、Windows 与 AP 策略。"


def cc_report(a):
    if not (a.set or a.restore):
        return cc_boost.describe(cc_boost.status())
    result = cc_boost.apply(a.set) if a.set else cc_boost.restore()
    return result["message"] + "\nCTCP 与 CUBIC 在不同丢包模型下表现各异，建议实测对比后再决定是否保留。"


def optimize(a, net):
    if a.preset == "game":
        print(GAME, file=sys.stderr)
        if a.apply and not a.accept_game_risk:
            raise ValueError("确认风险后附加 --accept-game-risk")
    plan = bridge.tune(net, a.preset)
    show(plan)
    if not a.apply or not plan["changes"]:
        return
    if any(op["kind"] in ("nic","power") for op in plan["changes"]) and not a.accept_restart:
        raise ValueError("修改驱动可能重启网卡并短暂断网，确认后附加 --accept-restart")
    target = socket.gethostbyname(a.target)
    before = probe.benchmark(net, target)
    show({"before": before})
    change = bridge.tune(net, a.preset, True, accept_restart=a.accept_restart)
    show(change)
    for _ in range(8):
        try:
            current = net_env.active()
            if current["guid"] == net["guid"] and current["gateway"] == net["gateway"]:
                break
        except RuntimeError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("路由未恢复或已切换，无法做同路径对照，请检查连接和快照")
    after = probe.benchmark(net, target)
    return {"before": before, "after": after}


def watch(interval):
    def notify(kind, value):
        if kind == "dashboard":
            print("\n%s  %s   保护 %d 次" % (time.strftime("%H:%M:%S"),value["network"],value["count"]))
            for name, key in (("本段基准","before"),("本段复测","post"),("实时","current"),
                              ("近 5 分钟","recent"),("本段均值","average"),("全程均值","overall")):
                print(name, continuous_boost.describe(value[key]))
            print(continuous_boost.path_summary(value["current"]))
            print(value["verdict"], flush=True)
        elif kind == "log" and value["category"] != "sample":
            print(telemetry.line(value),flush=True)
        elif kind == "portal":
            threading.Thread(target=portal_guard.native_notice,args=(kind,value),daemon=True).start()

    engine = continuous_boost.ContinuousBoost(notify,interval)
    print("持续加速 · Ctrl+C 仅停止监测，另用 restore 恢复设置 ·", "管理员自动修复" if engine.admin else "普通权限，仅自动执行免提权保护")
    engine.start()
    wait = threading.Event()
    while engine.thread.is_alive():
        try:
            wait.wait(.3)
        except KeyboardInterrupt:
            engine.stop(restore=False)
            print("正在停止监测并保留恢复记录…")
    if engine.failed:
        raise RuntimeError(engine.outcome)
    return engine.outcome


def execute(a):
    cmd = a.cmd
    if cmd=="check-update":
        from core.updater import check_for_update
        return check_for_update()
    if (cmd in ("restore","rollback") or (cmd=="boost" and not a.watch)
            or (cmd in ("clean","tune","dns") and (a.apply or getattr(a,"dhcp",False)))):
        with launcher.exclusive(continuous_boost.LEASE):
            return _execute(a)
    return _execute(a)


def _execute(a):
    cmd = a.cmd
    if cmd == "logs":
        return "\n\n".join("%s  %s  %s 秒  %s\n%s\n%s" % (
            r["session_id"],r["network"],r["duration"],telemetry.protection_text(r),telemetry.comparison_text(r),r["verdict"])
            for r in telemetry.history()) or "暂无会话记录。"
    if cmd == "report":
        return telemetry.build_debug_report(a.session_id)
    if cmd == "boost" and a.watch:
        return watch(a.interval)
    if cmd == "fetch":
        return fetcher.fetch(a.url, a.output, a.workers, a.block_kb, a.timeout,
                             a.max_retries, a.sha256)
    if cmd == "links":
        return launcher.links()
    if cmd == "stop":
        return launcher.stop()
    if cmd == "keepalive":
        return portal_guard.run(a.interval, not a.no_fuse, a.once)
    if cmd in ("restore", "boost"):
        report = (smart_boost.run_smart_restore() if cmd == "restore"
                  else smart_boost.run_smart_boost())
        return (report["title"] + "\n" + report["details"]).strip()
    if cmd == "login":
        net_env.open_login(net_env.detect()[1])
        return "已请求打开默认浏览器，请在浏览器完成认证。"
    if cmd == "proxy":
        return proxy_report()
    if cmd == "clean":
        return proxy_fix.deep_clean() if a.apply else "追加 --apply 清除用户代理、PAC、WinHTTP 和用户/系统代理环境变量"
    if cmd == "snapshots":
        return bridge.snapshots()
    if cmd == "rollback":
        return bridge.rollback(a.name)
    if cmd == "activity":
        return probe.activity(a.live)
    if cmd == "ap":
        return ap_report(a)
    if cmd == "qos":
        return qos_report(a)
    if cmd == "cc":
        return cc_report(a)
    if cmd == "wifi":
        try:
            net = net_env.active()
        except RuntimeError:
            net = {}
        return wifi_scan.scan(net)
    net = net_env.active()
    if cmd == "env":
        return dict(net, connectivity=net_env.connectivity())
    if cmd == "tune":
        return optimize(a, net)
    if cmd == "dns":
        if a.dhcp:
            return dns_boost.change(net)
        ranking = dns_boost.rank(net, a.server)
        if not a.apply:
            return ranking
        show(ranking)
        if net_env.connectivity() == "portal":
            raise ValueError("请先完成门户认证，再修改 DNS")
        servers = dns_boost.choose(net, ranking)
        show({"servers": servers})
        if net["dns"] == servers:
            return "当前已是推荐顺序"
        return dns_boost.change(net, servers)
    if cmd == "probe":
        if a.pmtu:
            return probe.pmtu(a.target, net)
        samples = probe.benchmark(net, a.target)
        secure = probe.https_check()
        report = dict(network=net, ping=samples, https=secure,
                      advice=probe.diagnose(samples, a.target, probe.gateway_for(net), secure),
                      connectivity=net_env.connectivity(), proxy=proxy_report())
        for key, fn in [("activity", probe.activity), ("dns", lambda: dns_boost.rank(net)),
                        ("wifi", lambda: wifi_scan.scan(net))]:
            if key == "wifi" and net["medium"] != "Wi-Fi":
                continue
            try:
                report[key] = fn()
            except (OSError, RuntimeError, ValueError) as e:
                report[key] = str(e)
        return report


def menu():
    while True:
        print("\nCampusNetKit\n  1  一键智能加速\n  2  一键恢复默认\n  3  去浏览器登录\n  4  退出")
        choice = input("请选择 > ").strip()
        if choice == "4":
            return 0
        if choice in ("1", "2", "3"):
            try:
                show(execute(parser().parse_args([{"1":"boost", "2":"restore", "3":"login"}[choice]])))
            except Exception:
                print("未能完成，请检查网络连接和 Windows 权限。")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("--watch","--keepalive","--guard"):
        from gui_app import launch
        return launch(standalone=bool(argv and argv[0] in ("--keepalive","--guard")))
    if argv == ["--stop-keepalive"]:
        argv = ["stop"]
    if argv == ["--menu"]:
        return menu()
    if argv[0] == "--pmtu":
        argv.insert(0, "probe")
    a = parser().parse_args(argv)
    try:
        result = execute(a)
        if result is not None:
            if not runtime_paths.notify_cli(a.cmd, result):
                show(result)
        return 0
    except Exception as e:
        if a.cmd=="check-update":
            show({"ok":False,"message":str(e)})
        elif not runtime_paths.notify_cli(a.cmd, "操作未完成："+str(e), error=True):
            print("操作未完成", str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1] not in ("--watch","--keepalive","--stop-keepalive"):
        runtime_paths.attach_streams()
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
