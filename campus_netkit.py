"""CampusNetKit desktop entry and advanced CLI."""
import argparse
import json
import socket
import sys
import threading
import time

from core import dns_boost, fetcher, launcher, net_env, portal_guard, smart_boost, probe, proxy_fix
from core import tune_bridge as bridge
from core import continuous_boost, telemetry, wifi_scan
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
            subcommand.add_argument("--watch",action="store_true",help="持续对比与自愈，Ctrl+C 停止并恢复")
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


def proxy_report():
    server = proxy_fix.current()
    return {"direct_tls": probe.tls(), "system_proxy_tls": probe.tls(server) if server else "off"}


def optimize(a, net):
    if a.preset == "game":
        print(GAME, file=sys.stderr)
        if a.apply and not a.accept_game_risk:
            raise ValueError("确认风险后附加 --accept-game-risk")
    plan = bridge.tune(net, a.preset)
    show(plan)
    if not a.apply or not plan["changes"]:
        return
    target = socket.gethostbyname(a.target)
    before = probe.benchmark(net, target)
    show({"before": before})
    change = bridge.tune(net, a.preset, True)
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
            for name, key in (("基准","before"),("刚开启","post"),("实时","current"),
                              ("近 5 分钟","recent"),("持续均值","average")):
                print(name, continuous_boost.describe(value[key]))
            print(value["verdict"], flush=True)
        elif kind == "log" and value["category"] != "sample":
            print(telemetry.line(value),flush=True)
        elif kind == "portal":
            threading.Thread(target=portal_guard.native_notice,args=(kind,value),daemon=True).start()

    engine = continuous_boost.ContinuousBoost(notify,interval)
    print("持续加速 · Ctrl+C 停止并恢复 ·", "管理员自动修复" if engine.admin else "普通权限，仅自动执行免提权保护")
    engine.start()
    wait = threading.Event()
    while engine.thread.is_alive():
        try:
            wait.wait(.3)
        except KeyboardInterrupt:
            engine.stop()
            print("正在停止并核对恢复记录…")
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
        return "\n\n".join("%s  %s  %s 秒  保护 %s 次\n%s\n%s" % (
            r["session_id"],r["network"],r["duration"],r["count"],telemetry.comparison_text(r),r["verdict"])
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
        report = dict(network=net, ping=samples, advice=probe.diagnose(samples),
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
            show(result)
        return 0
    except Exception as e:
        if a.cmd=="check-update":
            show({"ok":False,"message":str(e)})
        else:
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
