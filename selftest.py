"""Offline deterministic tests. Only loopback sockets and temporary files."""
import hashlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from core import ROOT, dns_boost as dns, fetcher, launcher, net_env, portal_guard, smart_boost as smart
from core import probe, proxy_fix, wifi_scan, wifi_trial, link_quality
import campus_netkit as cli
from core import runtime_paths as paths, version, updater
from core import continuous_boost as cb, telemetry as log

CONTENT = bytes(range(256)) * 4100 + b"tail"
DIGEST = hashlib.sha256(CONTENT).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, body=b"", **headers):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_CONNECT(self):
        self.respond(200)  # Closes before TLS. CONNECT alone must not pass.

    def do_GET(self):
        if self.path == "/unexpected":
            self.server.redirected = True
        if self.path == "/portal":
            return self.respond(302, Location="/unexpected")
        if self.path == "/online":
            return self.respond(204)
        if self.path == "/full":
            return self.respond(200, CONTENT)
        req = self.headers["Range"]
        start, end = map(int, req[6:].split("-"))
        with self.server.lock:
            self.server.seen.append(start)
            if start in self.server.drop:
                self.server.drop.remove(start)
                self.close_connection = True
                return
        if start == self.server.fail:
            return self.respond(503)
        offset = start + int(self.path == "/bad" and end > 0)
        headers = {"Content-Range": "bytes %d-%d/%d" % (offset, end, len(CONTENT)),
                   "ETag": '"version1"'}
        self.respond(206, CONTENT[start:end+1], **headers)


class Offline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.http.lock = threading.Lock()
        cls.url = "http://127.0.0.1:%d" % cls.http.server_port
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def setUp(self):
        self.http.seen, self.http.drop, self.http.fail = [], set(), None
        self.http.redirected = False
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.out = self.folder / "测试.bin"

    def download(self, path="/file", **kw):
        return fetcher.fetch(self.url + path, self.out, quiet=True, max_retries=1, **kw)

    def test_drops_and_direct(self):
        self.http.drop = {0, 262144, 524288}
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            result = self.download(expected=DIGEST)
        self.assertEqual(result["sha256"], DIGEST)
        self.assertEqual(result["retries"], 3)
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertEqual(list(self.folder.iterdir()), [self.out])

    def test_resume_and_local_corruption(self):
        self.http.fail = 524288
        with self.assertRaises(OSError):
            self.download(workers=1)
        part = Path(str(self.out) + ".part")
        with part.open("r+b") as f:
            f.write(b"bad")
        self.http.fail, self.http.seen = None, []
        self.assertEqual(self.download()["sha256"], DIGEST)
        self.assertNotIn(262144, self.http.seen)
        self.assertEqual(self.http.seen.count(0), 2)

    def test_bad_range(self):
        with self.assertRaises(ValueError):
            self.download("/bad")
        self.assertFalse(self.out.exists())

    def test_overwrite_guard(self):
        self.out.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            self.download()
        self.assertEqual(self.out.read_bytes(), b"original")

    def test_stream_fallback(self):
        Path(str(self.out) + ".part").write_bytes(b"old")
        self.assertEqual(self.download("/full")["sha256"], DIGEST)

    def test_hash_gate(self):
        with self.assertRaises(ValueError):
            self.download(expected="0" * 64)
        self.assertFalse(self.out.exists())

    def test_dns_udp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(3)

            def respond():
                req, peer = sock.recvfrom(512)
                answer = struct.pack("!HHHIH4s", 0xc00c, 1, 1, 60, 4, b"\1\2\3\4")
                sock.sendto(req[:2] + struct.pack("!5H", 0x8180, 1, 1, 0, 0) +
                            req[12:] + answer, peer)

            thread = threading.Thread(target=respond)
            thread.start()
            self.assertGreaterEqual(dns.query("127.0.0.1", "example.org", port=sock.getsockname()[1]), 0)
            thread.join()
        self.assertFalse(dns.valid(b"bad", 1, b""))
        self.assertFalse(dns.valid(struct.pack("!6H", 2, 0x8180, 1, 1, 0, 0), 1, b""))

    def test_dns_ranking(self):
        net = dict(dns=["10.0.0.1"], dhcp=["10.0.0.2"])
        times = {"10.0.0.1": 33, "10.0.0.2": 41, "1.1.1.1": 2}
        ranked = dns.rank(net, ["1.1.1.1"], lambda ip, domain: times[ip])
        self.assertEqual(dns.choose(net, ranked), ["1.1.1.1", "10.0.0.2", "10.0.0.1"])
        with self.assertRaises(ValueError):
            dns.choose(net, [{"received": 2}])

    def test_portal_detection(self):
        captive = (self.url + "/portal", 204, b"")
        online = (self.url + "/online", 204, b"")
        self.assertEqual(net_env.connectivity([captive]), "portal")
        self.assertEqual(net_env.connectivity([captive, online]), "online")
        self.assertEqual(net_env.connectivity([]), "offline/unknown")
        self.assertFalse(self.http.redirected)

    def test_reminder_cycle(self):
        state, url = net_env.detect([(self.url + "/portal", 204, b"")])
        self.assertEqual(url, self.url + "/unexpected")
        received = []
        guard = portal_guard.PortalGuard(received.append, cooldown=60)
        guard.update("online", now=0)
        guard.update(state, url, now=1)
        guard.update(state, url, now=59)
        self.assertEqual(received, [url])
        guard.update("online", now=60)
        guard.update("portal", url, now=60)
        self.assertEqual(received, [url, url])
        guard.update("portal", url, now=121)
        self.assertEqual(len(received), 3)
        self.assertFalse(self.http.redirected)

    def test_browser_destination(self):
        with patch.object(net_env.webbrowser, "open", return_value=True) as open_url:
            for url in (None, "file:///c:/foo", "javascript:alert(1)", "https://user:pw@host/", "http://bad\n/"):
                net_env.open_login(url)
                open_url.assert_called_with(net_env.FALLBACK)
            net_env.open_login(self.url)
            open_url.assert_called_with(self.url)

    def test_cancel_and_resume(self):
        cancel = threading.Event()
        events = []

        def update(have, total, speed):
            events.append((have, total, speed))
            if have:
                cancel.set()

        with self.assertRaises(InterruptedError):
            self.download(cancel=cancel, progress=update)
        self.assertFalse(self.out.exists())
        self.assertEqual(events[-1][1], len(CONTENT))
        self.assertEqual(self.download()["sha256"], DIGEST)

    def test_tls_required(self):
        self.assertNotEqual(probe.tls(self.url, host="localhost"), "ok")
        self.assertEqual(probe.endpoint("http=a:80;https=[::1]:7890"), ("::1", 7890))

    def test_fuse(self):
        breaker = proxy_fix.Breaker()
        server, mutate = "127.0.0.1:7890", Mock()
        for _ in range(4):
            breaker.check(server, lambda *a: "fail", mutate)
            breaker.check("corp:80", lambda *a: "fail", mutate)
        mutate.assert_not_called()
        for _ in range(3):
            breaker.check(server, lambda *a: "fail" if a else "ok", mutate)
        mutate.assert_called_once_with("fuse", expected=server)

    def test_wifi(self):
        rows = [dict(ssid="Campus", bssid=i, dbm=-70, channel=wifi_scan.channel(5180)) for i in range(3)]
        result = wifi_scan.summarize(rows + rows, "Campus")
        self.assertEqual(result["channels"], {"5G/36": 3})
        self.assertEqual(result["multi_ap"], {"Campus": 3})
        self.assertEqual(wifi_scan.channel(2412), "2.4G/1")

    def test_icmp(self):
        metrics = probe.metrics([10, None, 14, 12])
        self.assertEqual((metrics["loss_pct"], metrics["jitter_ms"]), (25, 3))
        self.assertIsNone(probe.metrics([None]*20)["avg_ms"])
        with patch.object(probe, "echo", return_value=(0, 10)) as ping, patch.object(probe.time, "sleep"):
            probe.benchmark({"gateway": "127.0.0.2"}, "127.0.0.1")
            self.assertEqual(ping.call_count, 40)

    def test_pmtu(self):
        def send(ip, n, df):
            return (0, 1) if n <= 1444 else (11009, None)
        self.assertEqual(probe.pmtu("127.0.0.1", {}, send)["max_confirmed"], 1472)
        self.assertNotIn("manual_only", probe.pmtu("127.0.0.1", {}, lambda *a: (11010, None)))

    def test_keeper(self):
        results = []
        with launcher.keeper(self.folder) as event:
            with self.assertRaises(OSError):
                with launcher.keeper(self.folder):
                    self.fail("duplicate")
            thread = threading.Thread(target=lambda: results.append(launcher.stop(self.folder, 4)))
            thread.start()
            self.assertTrue(event.wait(3))
        thread.join()
        self.assertIn(str(os.getpid()), results[0])
        self.assertFalse(list(self.folder.iterdir()))

    def test_driver_restart_gate(self):
        args = cli.parser().parse_args(["tune","--apply"])
        with patch.object(cli.bridge,"tune",return_value={"changes":[{"kind":"nic"}]}) as plan, \
                patch.object(cli,"show"), self.assertRaisesRegex(ValueError,"accept-restart"):
            cli.optimize(args,{})
        self.assertEqual(plan.call_count,1)

    def test_game_gate(self):
        args = cli.parser().parse_args(["tune", "--preset", "game", "--apply"])
        with self.assertRaises(ValueError), patch("sys.stderr"):
            cli.optimize(args, {})

    def test_monitor_browser_only(self):
        notify = Mock()
        with patch.object(portal_guard, "DATA", self.folder), \
                patch.object(launcher, "keeper", return_value=launcher.keeper(self.folder)), \
                patch.object(net_env, "detect", return_value=("portal", self.url)), \
                patch.object(proxy_fix.Breaker, "check") as breaker, \
                patch.object(net_env, "open_login") as browser:
            portal_guard.run(once=True, notify=notify)
            notify.assert_any_call("portal", self.url)
            breaker.assert_not_called()
            browser.assert_not_called()
        self.assertNotIn(self.url, (self.folder/"keeper.log").read_text("utf-8"))

    def test_monitor_passive(self):
        notify = Mock()
        with patch.object(portal_guard, "DATA", self.folder), \
                patch.object(launcher, "keeper", return_value=launcher.keeper(self.folder)), \
                patch.object(net_env, "detect", return_value=("online", None)):
            self.assertEqual(portal_guard.run(once=True, notify=notify, fuse=False), "已联网")
        self.assertNotIn("portal", [x.args[0] for x in notify.call_args_list])

    def test_rollbacks_only_select_known_files(self):
        with patch.object(cli.bridge, "DATA", self.folder), patch.object(cli.bridge, "call") as call:
            p = self.folder / "snapshots"
            p.mkdir()
            for name in ("20261221-230000-0000000-dns", "20261221-230001-0000000-tune", "unknown"):
                (p / (name + ".json")).touch()
            with self.assertRaises(ValueError):
                cli.bridge.rollback("unknown")
            cli.bridge.rollback()
            call.assert_called_once_with("rollback", admin=True, name="20261221-230001-0000000-tune")

    def test_batch(self):
        for path in ROOT.glob("*.bat"):
            data = path.read_bytes()
            data.decode("ascii")
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_platform(self):
        if os.name == "nt":
            self.assertEqual(probe.echo("127.0.0.1")[0], 0)
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                   str(ROOT / "scripts" / "test_tune.ps1"), str(self.folder)]
            r = subprocess.run(cmd, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
            self.assertTrue(json.loads(r.stdout)["ok"])
        else:
            self.assertIsNone(proxy_fix.current())
            with self.assertRaises(RuntimeError):
                cli.bridge.call("network")
            self.assertEqual(net_env.active()["medium"], "Hotspot/Other")


class Smart(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.session = self.folder / "smart_session.json"
        patcher = patch.multiple(smart, LOCK=self.folder / "smart.lock", SESSION=self.session)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.net = dict(medium="Wi-Fi", profile="school", hotspot=False, guid="wifi1", gateway="192.168.0.1",
                        dhcp=["192.168.0.1"], dns=["10.0.0.1"])
        self.local = "127.0.0.1:7890"
        self.info = dict(status="online", url=None, net=self.net, proxy="ALIVE", server=self.local,
                         ping={probe.TARGET: probe.metrics([70]*20),probe.SECONDARY:probe.metrics([26]*20),
                               self.net["gateway"]:probe.metrics([4]*20)}, wireless={"current_network":[1,2]},
                         dns=[dict(server="10.0.0.1", received=3, median_ms=80),
                              dict(server="223.5.5.5", received=3, median_ms=45)])

    def test_https_duration_and_fallback(self):
        with patch.object(probe,"tls",side_effect=["failure","ok"]) as tls:
            result = probe.https_sample()
            self.assertTrue(result["https"])
            self.assertEqual(len(result["https_attempts"]),2)
            self.assertEqual(tls.call_count,2)
            self.assertIn("重试",cb.verdict({},{},result))
            self.assertIn("备站",cb.path_summary(result))
        self.assertIn("较慢",cb.verdict({},{},dict(https=True,https_ms=1501)))

    def test_symmetric_measurements_without_active_scan(self):
        with patch.object(net_env,"active",return_value=self.net), \
                patch.object(net_env,"detect",return_value=("online",None)), \
                patch.object(proxy_fix,"current",return_value=None), \
                patch.object(wifi_scan,"scan",side_effect=AssertionError("active scan")), \
                patch.object(probe,"measure",return_value=probe.metrics([10]*20)) as ping, \
                patch.object(probe,"https_sample",return_value=dict(https=True,https_ms=50,https_attempts=[50])) as secure, \
                patch.object(dns,"rank",side_effect=lambda *args:[]) as rank:
            before = smart.inspect_network_brief(full=True)
            after = smart._retest(before)
        self.assertTrue(after["https"])
        self.assertEqual(secure.call_count,2)
        self.assertEqual(before["ping"],after["ping"])
        self.assertCountEqual([a[0] for a in ping.call_args_list],
                              [(addr,20) for addr in (self.net["gateway"],probe.TARGET,probe.SECONDARY)]*2)
        self.assertEqual(rank.call_count,3)
        self.assertEqual(rank.call_args_list[0],rank.call_args_list[-1])
        self.assertNotIn(self.net["dns"][0],rank.call_args_list[1][0][1])

    def test_vpn_underlay_and_cross_checks(self):
        tunnel = dict(self.net,medium="Hotspot/Other",guid="meta",gateway="0.0.0.0",physical=self.net)
        self.assertFalse(smart.same_path(tunnel,dict(tunnel,physical=dict(self.net,gateway="10.1.1.1"))))
        stats = {probe.TARGET:probe.metrics([None]*3),probe.SECONDARY:probe.metrics([18]*3),
                 self.net["gateway"]:probe.metrics([2]*3),"0.0.0.0":probe.metrics([0]*3)}
        p = cb.point(stats,tunnel,5,{},https=True)
        self.assertIsNone(p["ms"])
        self.assertEqual((p["gw_ms"],p["physical"],p["other_ms"]),(2,"Wi-Fi",18))
        self.assertIn("主测点丢包",cb.verdict({}, {},p))
        self.assertIn("主测点",probe.diagnose(stats,https=True))
        self.assertIsNone(probe.gateway_for(dict(tunnel,physical=None)))

    def test_network_matrix(self):
        for medium, hotspot, count, policy in (("Wi-Fi", False, 3, "stable"), ("Wi-Fi", False, 1, "balanced"),
                                                ("Wi-Fi", True, 2, "balanced"), ("Ethernet", False, 3, "balanced"),
                                                ("Hotspot/Other", False, 3, "balanced")):
            with self.subTest(medium=medium, count=count):
                net = dict(self.net, medium=medium, hotspot=hotspot)
                plan = smart.decide(dict(self.info, net=net, wireless={"current_network":list(range(count))}))
                self.assertEqual(plan["preset"], policy)
                if medium == "Hotspot/Other":
                    self.assertEqual(plan["servers"], [])

    def test_proxy_matrix(self):
        for state in ("ALIVE","UNKNOWN","NONE"):
            self.assertIsNone(smart.decide(dict(self.info, proxy=state))["expected"])
        dead = dict(self.info, proxy="DEAD")
        self.assertEqual(smart.decide(dead)["expected"], self.local)
        self.assertIsNone(smart.decide(dict(dead,server="proxy.example:80"))["expected"])
        for via, direct, expected in (("ok","ok","ALIVE"),("auth","ok","UNKNOWN"),
                                      ("fail","fail","UNKNOWN"),("fail","ok","DEAD")):
            self.assertEqual(proxy_fix.inspect_proxy(self.local, lambda *a: via if a else direct),expected)

    def test_dns_matrix(self):
        self.assertEqual(smart.decide(self.info)["servers"],["223.5.5.5","192.168.0.1","10.0.0.1"])
        self.assertFalse(smart.decide(self.info, False)["servers"])
        current, public = self.info["dns"]
        for a, n, b, m, change in [(60,3,1,3,False),(61,3,41,3,True),(61,3,41.1,3,False),
                                   (45,2,20,3,True),(100,3,10,2,False),(None,0,1,3,False)]:
            current.update(median_ms=a,received=n)
            public.update(median_ms=b,received=m)
            self.assertEqual(bool(smart.dns_choice(self.info)), change)
        current.update(median_ms=90,received=3)
        public["server"] = "10.9.9.9"
        self.assertFalse(smart.dns_choice(self.info))

    def test_portal_and_offline_block(self):
        for state in ("portal", "offline"):
            with patch.object(net_env,"detect",return_value=(state,"http://login.test/")), \
                    patch.object(net_env,"active",return_value=self.net), \
                    patch.object(smart.tune_bridge,"call") as call:
                report = smart.run_smart_boost()
                self.assertEqual(report["brief"]["status"], state)
                self.assertFalse(report["active"])
                call.assert_not_called()

    def test_during_probe_portal_block(self):
        with patch.object(smart,"inspect_network_brief",return_value=self.info), \
                patch.object(smart.tune_bridge,"tune",return_value={"changes":[1]}), \
                patch.object(net_env,"detect",return_value=("portal",self.local)), \
                patch.object(smart.tune_bridge,"call") as call:
            report = smart.run_smart_boost()
            self.assertEqual(report["brief"]["status"],"portal")
            call.assert_not_called()

    def test_boost_restore_one_request(self):
        calls, steps = [], []
        def transact(action, admin, **params):
            self.assertTrue(admin)
            calls.append(action)
            if action == "smart":
                self.assertEqual(params["expected"], self.local)
                self.assertTrue(params["servers"])
                self.session.write_text(json.dumps({"snapshot":"id"}),encoding="utf-8")
                return dict(changed=["one","two"], kinds=["nic","tcp","dns","user"])
            self.assertEqual(params["snapshot"],"id")
            self.session.unlink()
            return {"changed":["two","one"]}

        with patch.object(smart,"inspect_network_brief",return_value=dict(self.info, proxy="DEAD")), \
                patch.object(smart.tune_bridge,"tune",return_value={"changes":[1]}), \
                patch.object(smart.tune_bridge,"call",side_effect=transact), \
                patch.object(proxy_fix,"current",return_value=self.local), \
                patch.object(proxy_fix,"inspect_proxy",return_value="DEAD"), \
                patch.object(net_env,"detect",return_value=("online",None)), \
                patch.object(net_env,"active",return_value=self.net), \
                patch.object(dns,"rank",return_value=[]), \
                patch.object(probe,"https_sample",return_value=dict(https=True,https_ms=50,https_attempts=[50])), \
                patch.object(probe,"benchmark",return_value={probe.TARGET:probe.metrics([35]*20)}) as ping:
            report = smart.run_smart_boost(lambda n,msg:steps.append(n))
            self.assertTrue(report["active"])
            self.assertIn("降低 50%",report["title"])
            self.assertEqual(steps,sorted(steps))
            ping.assert_called_once_with(self.net,probe.TARGET,20)
            self.assertTrue(smart.run_smart_boost()["active"])
            self.assertEqual(calls,["smart"])
            self.assertFalse(smart.run_smart_restore()["active"])
            self.assertFalse(smart.run_smart_restore()["active"])
            self.assertEqual(calls,["smart","restore"])
            self.assertFalse(list(self.folder.iterdir()))

    def test_no_changes_and_proxy_revived(self):
        with patch.object(smart,"inspect_network_brief",return_value=dict(self.info,proxy="DEAD")), \
                patch.object(smart.tune_bridge,"tune",return_value={"changes":[]}), \
                patch.object(proxy_fix,"current",return_value=self.local), \
                patch.object(proxy_fix,"inspect_proxy",return_value="ALIVE"), \
                patch.object(smart.tune_bridge,"call") as call:
            self.assertFalse(smart.run_smart_boost(dns_enabled=False)["active"])
            call.assert_not_called()

    def test_restore_failure_keeps_session(self):
        self.session.write_text('{"snapshot":"saved"}',encoding='utf-8')
        with patch.object(smart.tune_bridge, "call", side_effect=RuntimeError("denied")):
            with self.assertRaises(RuntimeError):
                smart.run_smart_restore()
        self.assertTrue(self.session.exists())

    def test_congestion(self):
        self.info["ping"][self.net["gateway"]] = probe.metrics([1]*20)
        self.info["ping"][probe.TARGET] = probe.metrics([15]*16+[None]*4)
        self.assertNotIn("出口", smart.congestion(self.info))
        self.info["https"] = True
        self.info["ping"][probe.SECONDARY] = probe.metrics([20]*20)
        self.assertIn("主测点",smart.congestion(self.info))

    def test_headless_gui(self):
        cmd = "import sys;sys.modules['tkinter']=None;import gui_app;assert gui_app.tk is None;gui_app.launch()"
        r = subprocess.run([sys.executable,"-B","-X","utf8","-c",cmd], cwd=str(ROOT), input=b"4\n",
                           capture_output=True, timeout=15)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn("一键智能加速",r.stdout.decode())
        import gui_app
        if gui_app.tk:
            self.assertIsNone(gui_app.tk._default_root)



class LocalLogs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        change = patch.object(log,"ROOT",self.root)
        change.start()
        self.addCleanup(change.stop)

    def test_subscribe_privacy_roundtrip(self):
        pushed = []
        journal = log.Journal()
        remove = journal.subscribe(pushed.append)
        journal.log("session_start","已连接 https://login.test/d?key=private01",
                    dict(cookie="private02",token="private03",password="private04",
                         headers={"Authorization":"Bearer private05"},redirect_url="http://a/?p=private06",
                         nested=["Cookie: private07",{"body":"pwd=private08","peer":"me:private09@host"}],
                         guid="{4b8a374c-aabb-ccdd-1234-102030405060}"),network="校园网")
        remove()
        try:
            raise RuntimeError("Authorization: Bearer private10")
        except RuntimeError as exc:
            journal.error("测试失败",exc)
        out = list(log.events(journal.id))
        self.assertEqual(len(out),2)
        self.assertEqual(pushed,out[:1])
        self.assertEqual(out[0]["data"]["guid"],"…405060")
        self.assertIn("test_subscribe_privacy_roundtrip",str(out[1]))
        self.assertNotIn("private",str(out)+str(pushed)+log.build_debug_report()+journal.file.read_text("utf-8"))
        self.assertNotIn("?",str(out))
        with self.assertRaises(ValueError):
            list(log.events("../outside"))

    def test_index_report_and_filters(self):
        j = log.Journal()
        j.log("decision_trace","匹配 EEE",{"properties":[{"key":"EEE","result":"待修改"}]},
              before={"ms":50},post={"ms":33})
        for i in range(1,11):
            j.log("sample","采样",{"ms":i},average={"ms":5.5})
        warning = j.log("self_heal","刷新本机 DNS",{"cause":"Timeout"},"warning",count=1)
        self.assertTrue(log.matches(warning,"警告异常","dns"))
        self.assertTrue(log.matches(warning,"优化与自愈","timeout"))
        self.assertFalse(log.matches(warning,"采样明细"))
        self.assertTrue(log.matches(j.stream[1],"采样明细","采样"))
        self.assertFalse(log.matches(warning,"全部","程序"))
        report = cli.execute(cli.parser().parse_args(["report",j.id]))
        for phrase in ("P50 5 ms","P90 9 ms","P99 10 ms","EEE","刷新本机 DNS"):
            self.assertIn(phrase,report)
        index = log.history()
        self.assertEqual(len(index),1)
        self.assertEqual(index[0]["average"]["ms"],5.5)
        self.assertIn(j.id,cli.execute(cli.parser().parse_args(["logs"])))
        with j.file.open("a",encoding="utf-8") as f:
            f.write("{")
        self.assertEqual(len(list(log.events(j.id))),12)

    def test_rotation(self):
        for _ in range(33):
            j = log.Journal()
            j.log("session_start","检测")
        self.assertEqual(len(log.history()),30)
        self.assertEqual(len(list(j.file.parent.glob("*.jsonl"))),30)
        with patch.object(log,"MAX_BYTES",2400):
            for i in range(25):
                j.log("sample","测试滚动",{"ms":i})
            self.assertLessEqual(sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file()),2400)
            self.assertEqual(list(log.events(j.id))[-1]["data"]["ms"],24)
            self.assertTrue(all((j.file.parent/(r["session_id"]+".jsonl")).exists() for r in log.history()))

    def test_waveform(self):
        for samples,base in (([],None),([0],0),([None]*50,10),([1,2000000,0,None],300)):
            top,y,points = cb.chart_points([dict(ms=x) for x in samples],base,602,117)
            self.assertGreater(top,0)
            self.assertEqual(len(points),len(samples))
            for (x,v),ms in zip(points,samples):
                self.assertTrue(0<=x<=602)
                self.assertEqual(ms is None,v is None)
                if v is not None:
                    self.assertTrue(0<=v<=117)
        self.assertIsNone(cb.delta(0,10))
        self.assertEqual(cb.delta(50,25),-50)

    def test_averages_and_verdicts(self):
        s = cb.Statistics(dict(ms=50,loss=0,gw_ms=2))
        s.post = dict(ms=40)
        s.add(dict(ms=40,loss=0),0)
        s.add(dict(ms=30,loss=0),250)
        row = s.add(dict(ms=20,loss=0),301,True)
        self.assertEqual([row[k]["ms"] for k in ("before","post","current","average","recent")],
                         [50,40,20,30,25])
        self.assertTrue(row["series"][-1]["mark"])
        self.assertIn("本段均值下降",row["verdict"])
        for p,term in ((dict(ms=49),"持续稳定"),(dict(ms=80),"较基准上升"),
                       (dict(ms=150,gw_ms=3,gw_loss=0),"出口拥堵"),
                       (dict(ms=150,up=10000),"本机高负载")):
            self.assertIn(term,cb.verdict(s.before,p,p))
        self.assertIn("不足",cb.verdict(s.before,s.before,dict(ms=None,loss=100)))


class Watch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.session = self.folder/"smart_session.json"
        self.net = dict(index=2,medium="Wi-Fi",guid="wifi",gateway="10.0.0.1",profile="test",
                        hotspot=False,dhcp=["10.0.0.1"],dns=["10.0.0.1"])
        self.ping = {probe.TARGET:probe.metrics([50]*20),probe.SECONDARY:probe.metrics([25]*20),
                     "10.0.0.1":probe.metrics([2]*20)}
        self.info = dict(net=self.net,wireless={},label="Wi-Fi",status="online",url=None,proxy="NONE",
                         server=None,ping=self.ping,dns=[dict(server="10.0.0.1",received=3,median_ms=25)])
        def stub(module,key,**kw):
            p = patch.object(module,key,**kw)
            self.addCleanup(p.stop)
            return p.start()

        stub(smart,"SESSION",new=self.session)
        stub(smart,"LOCK",new=self.folder/"smart.lock")
        stub(cb,"LEASE",new=self.folder/"continuous.lock")
        self.inspect = stub(smart,"inspect_network_brief",return_value=self.info)
        self.post = stub(smart,"_retest",return_value=self.info)
        self.detect = stub(net_env,"detect",return_value=("online",None))
        self.preview = stub(smart.tune_bridge,"tune",return_value=dict(changes=[],properties=[]))
        self.write = stub(smart.tune_bridge,"call",return_value=dict(changed=["one"],kinds=["tcp"]))
        self.route = stub(cb.live_link,"route",return_value=(2,"10.0.0.1"))
        self.bench = stub(probe,"benchmark",return_value=self.ping)
        self.dns = stub(dns,"query",return_value=20)
        self.rank = stub(dns,"rank",return_value=[])
        self.server = stub(proxy_fix,"current",return_value=None)
        self.secure = stub(probe,"https_sample",return_value=dict(https=True,https_ms=50,https_attempts=[50]))
        self.tls = stub(probe,"tls",return_value="ok")
        self.events = []
        self.e = cb.ContinuousBoost(lambda k,v:self.events.append((k,v)),journal=log.Journal(self.folder/"logs"))
        self.e.admin = False
        self.radio = stub(self.e.meter,"read",return_value=dict(ssid="A",up=1,down=2))

    def test_lifecycle_and_read_only(self):
        self.preview.return_value = dict(changes=[dict(kind="tcp",key="InitialRto")])
        def observe(k,v):
            self.events.append((k,v))
            if k=="state" and v==cb.ACTIVE:
                self.e.retest()
            if k=="log" and v["category"]=="sample":
                self.e.stop()
        self.e.notify = observe
        self.e.start()
        self.e.thread.join(4)
        self.e.stop()
        self.assertFalse(self.e.thread.is_alive())
        self.assertEqual([v for k,v in self.events if k=="state"],[cb.INITIALIZING,cb.ACTIVE,cb.RESTORING,cb.IDLE])
        self.assertTrue(self.e.pending)
        self.write.assert_not_called()
        self.bench.assert_called_once_with(self.net,probe.TARGET,20)
        self.assertFalse(cb.LEASE.exists())

    def test_already_optimal(self):
        self.e.admin = True
        self.e._baseline("开始")
        self.post.assert_called_once()
        self.write.assert_not_called()
        self.assertTrue(self.e.ready)
        self.assertTrue(any("未发现需要" in x["summary_zh"] for x in self.e.journal.stream))

    def test_stable_then_changed_and_wake(self):
        self.e.admin = True
        self.preview.return_value = dict(changes=[dict(kind="tcp",key="InitialRto")])
        self.e._baseline("开始")
        for _ in range(12):
            self.e.tick()
        self.assertEqual(self.write.call_count,1)
        self.assertEqual(self.preview.call_count,1)
        self.assertEqual(self.bench.call_count,12)
        self.bench.assert_called_with(self.net,probe.TARGET,3)
        self.radio.return_value = dict(ssid="B")
        self.e.tick()
        self.assertEqual(self.inspect.call_count,2)
        self.assertEqual(self.write.call_count,2)
        self.assertEqual(len(self.e.stats.series),1)
        self.preview.return_value = dict(changes=[])
        self.e.last -= 200
        self.e.tick()
        self.assertEqual(self.inspect.call_count,3)
        self.assertEqual(self.write.call_count,2)
        self.route.return_value = (8,"10.0.0.2")
        self.e.tick()
        self.assertEqual(self.inspect.call_count,4)
        self.assertTrue(all(not c[1]["admin"] for c in self.write.call_args_list))

    def test_whole_session_across_segments(self):
        self.e._baseline("开始")
        self.bench.return_value = {probe.TARGET:probe.metrics([5,5,None])}
        self.e.tick()
        self.e._baseline("换网")
        packet = [v for k,v in self.events if k=="dashboard"][-1]
        self.assertEqual(packet["segment"],2)
        self.assertEqual(packet["average"]["sent"],20)
        overall = packet["overall"]
        self.assertEqual(overall["sent"],43)
        self.assertEqual(overall["loss"],round(100/43,2))
        self.assertEqual(overall["ms"],round(2010/42,2))
        self.assertEqual(self.e.count,0)
        report = log.build_debug_report(root=self.folder/"logs")
        self.assertIn("42 / 43",report)
        self.assertIn("自动保护 0 次",report)
        self.assertIn("旧版",log.protection_text({"count":5}))

    def test_route_missing(self):
        self.e._baseline("开始")
        self.assertEqual(self.e.count,0)
        self.route.return_value = None
        self.e.tick()
        self.assertFalse(self.e.ready)
        self.assertEqual(self.e.status,"offline")
        self.bench.assert_not_called()
        self.write.assert_not_called()

    def test_shared_loss_blocks_repairs_and_resets_streak(self):
        self.e.admin = True
        self.e._baseline("开始")
        self.dns.side_effect = TimeoutError()
        self.server.return_value = "127.0.0.1:1234"
        self.tls.side_effect = lambda server=None:"error" if server else "ok"
        self.e.tick()
        self.e.tick()
        self.assertEqual((self.e.bad_dns,self.e.breaker.failures),(2,2))
        self.bench.return_value = {k:probe.metrics([None,110,None]) for k in self.ping}
        for _ in range(8):
            self.e.tick()
        self.rank.assert_not_called()
        self.write.assert_not_called()
        self.assertEqual((self.e.bad_dns,self.e.breaker.failures),(0,0))
        report = log.build_debug_report(root=self.folder/"logs")
        self.assertIn("8 轮三个测点均丢包",report)
        self.assertIn("HTTPS 成功请求耗时",report)
        self.assertIn("试换",self.e.journal.index["verdict"])
        self.assertEqual(self.e.count,0)

    def test_passive_roam_only(self):
        self.radio.return_value = dict(ssid="same",ap=1)
        self.e._baseline("开始")
        self.dns.return_value = 160
        self.e.tick()
        self.e.tick()
        self.radio.return_value = dict(ssid="same",ap=2)
        self.e.tick()
        self.rank.assert_not_called()
        self.assertEqual(self.e.bad_dns,1)
        self.assertEqual(self.inspect.call_count,1)
        self.write.assert_not_called()
        self.assertIn("AP2 0/1",log.build_debug_report(root=self.folder/"logs"))

    def test_link_control(self):
        base = cb.point(self.ping,self.net,180,{},https=True)
        self.assertTrue(link_quality.usable_for_dns(base))
        for change in (dict(virtual=True),dict(gw_loss=None),dict(gw_ms=100),dict(other_loss=10),
                       dict(loss=10),dict(status="offline"),dict(ms=None),dict(other_ms=140)):
            self.assertFalse(link_quality.usable_for_dns(dict(base,**change)))
        self.assertFalse(link_quality.shared_slowdown(dict(base,gw_loss=100)))
        self.assertTrue(link_quality.shared_slowdown(dict(base,gw_ms=80,other_ms=110)))
        mixed = dict(self.info,ping={k:probe.metrics([None,80,None]) for k in self.ping})
        mixed["dns"]=[dict(server="10.0.0.1",median_ms=200,received=1),
                      dict(server="223.5.5.5",median_ms=12,received=3)]
        self.assertFalse(smart.decide(mixed)["servers"])

    def test_stopped_cannot_claim_improvement(self):
        self.e.journal.log("session_start","开始",{"network":"A"},network="A")
        self.e.journal.log("baseline_probe","基准 · 15 ms")
        self.e.journal.log("post_probe","复测 · 10 ms",{"ping":self.ping})
        self.e.journal.log("self_heal","已刷新本机缓存",{"protected":True})
        self.e.journal.log("network","切换",{"network":"B"},network="B")
        self.e._finish()
        report=log.build_debug_report(root=self.folder/"logs")
        self.assertIn("未完成复测",report)
        self.assertIn("A · 基准 15 ms",report)
        self.assertIn("1 次 DNS 缓存刷新",report)
        self.assertNotIn("正在检测",report)

    def test_dns_incremental(self):
        self.e.admin = True
        self.write.return_value = dict(changed=["IPv4"],kinds=["dns"])
        self.e._baseline("开始")
        self.dns.side_effect = TimeoutError()
        self.rank.return_value = [dict(server="223.5.5.5",received=3,median_ms=16),
                                  dict(server="10.0.0.1",received=3,median_ms=175)]
        for _ in range(2):
            self.e.tick()
        self.rank.assert_not_called()
        self.e.tick()
        self.rank.assert_called_once()
        self.write.assert_called_once()
        action,params = self.write.call_args
        self.assertEqual(self.e.count,1)
        self.assertEqual(action,("maintain",))
        self.assertTrue(params["dnsOnly"])
        self.assertFalse(params["admin"])
        self.assertEqual(self.net["dns"],["223.5.5.5","10.0.0.1"])
        self.assertEqual(self.preview.call_count,1)
        for _ in range(6):
            self.e.tick()
        self.write.assert_called_once()

    def test_no_uac_when_dns_degrades(self):
        self.e._baseline("开始")
        self.dns.return_value = 190
        self.rank.return_value = [dict(server="223.5.5.5",received=3,median_ms=16),
                                  dict(server="10.0.0.1",received=0,median_ms=None)]
        for _ in range(4):
            self.e.tick()
        self.assertTrue(self.e.pending)
        self.write.assert_not_called()
        self.assertEqual(self.e.count,0)

    def test_proxy_and_portal(self):
        self.e._baseline("开始")
        self.server.return_value = "127.0.0.1:7890"
        self.tls.side_effect = lambda server=None:"error" if server else "ok"
        self.e.tick()
        self.e.tick()
        self.detect.return_value = ("portal","http://login.test/?password=hidden")
        self.e.tick()
        self.e.tick()
        self.assertEqual(len([k for k,v in self.events if k=="portal"]),1)
        self.write.assert_not_called()
        self.detect.return_value = ("online",None)
        for _ in range(3):
            self.e.tick()
        self.write.assert_called_once_with("protect",admin=False,expected="127.0.0.1:7890")
        self.assertNotIn("hidden",self.e.journal.file.read_text("utf-8"))
        self.assertEqual(self.inspect.call_count,1)

    def test_restore_scopes(self):
        self.session.write_text('{"snapshot":"id"}',encoding="utf-8")
        self.e._finish()
        self.write.assert_not_called()
        self.assertTrue(self.session.exists())
        self.session.write_text('{"snapshot":"id","needsAdmin":false}',encoding="utf-8")
        self.write.side_effect = lambda *a,**kw:self.session.unlink() or {"changed":["ProxyEnable"]}
        self.e._finish()
        self.write.assert_not_called()
        self.e.stop(restore=True)
        self.e._finish()
        self.e._finish()
        self.write.assert_called_once_with("restore",admin=False,snapshot="id")

    def test_watch_cli(self):
        args = cli.parser().parse_args(["boost","--watch","--interval","15"])
        with patch.object(cli,"watch",return_value="ok") as run:
            self.assertEqual(cli.execute(args),"ok")
            run.assert_called_once_with(15)

    def test_disconnected_start_then_login(self):
        self.inspect.return_value = smart._disconnected("portal","http://login.test/?secret=value",self.net)
        self.e._baseline("开始")
        self.assertFalse(self.e.ready)
        self.preview.assert_not_called()
        self.assertNotIn("secret=value",self.e.journal.file.read_text("utf-8"))
        self.inspect.return_value = self.info
        self.e.tick()
        self.assertTrue(self.e.ready)
        self.assertEqual(self.e.stats.before["ms"],50)
        self.assertFalse(self.e.stats.series[-1]["mark"])
        self.assertEqual(self.e.count,0)
        self.inspect.assert_called_with(self.e._progress,full=True,dns_enabled=True)
        self.write.assert_not_called()

    def test_virtual_route_skips_writes(self):
        self.net["medium"] = "Hotspot/Other"
        self.e.admin = True
        self.e._baseline("开始")
        self.dns.return_value = 190
        for _ in range(4):
            self.e.tick()
        self.preview.assert_not_called()
        self.write.assert_not_called()
        self.rank.assert_not_called()
        self.assertEqual(self.e.count,0)
        self.assertIn("虚拟",self.e.probe_note)

    def test_session_conflict_does_not_restore(self):
        self.session.write_text('{"snapshot":"other"}',encoding="utf-8")
        self.e.admin = True
        with launcher.exclusive(cb.LEASE):
            self.e.run()
        self.assertTrue(self.e.failed)
        self.write.assert_not_called()
        self.inspect.assert_not_called()

    def test_restore_failure_retains_recovery(self):
        self.e.admin = True
        self.session.write_text('{"snapshot":"original"}',encoding="utf-8")
        self.write.side_effect = RuntimeError("private-error-details")
        self.e.stop(restore=True)
        self.e.run()
        self.assertTrue(self.e.failed)
        self.assertTrue(self.session.exists())
        self.assertEqual(self.e.state,cb.IDLE)
        self.assertNotIn("private-error-details",self.e.journal.file.read_text("utf-8"))
        self.assertEqual(self.e.journal.stream[-1]["category"],"error")

    def test_wake_drift_only(self):
        self.e.admin = True
        self.e._baseline("开始")
        self.e.last = 1
        self.preview.return_value = dict(changes=[dict(kind="nic",key="EEE")])
        self.e.tick()
        self.e.tick()
        self.write.assert_not_called()
        self.assertEqual(self.e.count,0)
        self.assertFalse(any(p["mark"] for p in self.e.stats.series))



class WiFiTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        def replace(module,name,**kw):
            p = patch.object(module,name,**kw)
            self.addCleanup(p.stop)
            return p.start()
        replace(wifi_trial,"SESSION",new=folder/"aptrial_session.json")
        replace(wifi_trial,"LEASE",new=folder/"continuous.lock")
        self.net = dict(medium="Wi-Fi",guid="abc",gateway="10.0.0.1",profile="wifi")
        self.active = replace(net_env,"active",return_value=self.net)
        self.state = replace(net_env,"detect",return_value=("online",None))
        self.tls = replace(probe,"https_check",return_value=True)
        self.a,self.b = "02:03:04:05:06:01","02:03:04:05:06:02"
        self.current = dict(state=1,profile="name",ssid="school",bssid=self.a)
        self.wlan = replace(wifi_trial.wifi_pin,"Wlan").return_value.__enter__.return_value
        self.wlan.current.side_effect = lambda:dict(self.current)
        self.wlan.connect.side_effect = lambda profile,ssid,bssid:self.current.update(bssid=bssid)
        self.wlan.wait.side_effect = lambda *a,**kw:dict(self.current)
        source = dict(bssid=self.a,channel="5G/44",dbm=-60,infrastructure=True,privacy=True)
        self.target = dict(source,bssid=self.b,channel="5G/36")
        self.scan = replace(wifi_trial.wifi_pin,"candidates",return_value=("school",[source,self.target]))
        self.measures = replace(probe,"benchmark")
        self.saved = None
        def backup(action,op,**kw):
            self.assertEqual(action,"aptrial")
            if op=="save":
                self.assertIsNone(self.saved)
                self.wlan.connect.assert_not_called()
                self.saved=dict(snapshot="id",origin=kw["origin"],guid=kw["guid"])
            if op=="clear":
                self.assertEqual(kw["snapshot"],"id")
                self.saved=None
            return self.saved or {}
        self.call = replace(wifi_trial.tune_bridge,"call",side_effect=backup)
        self.bad = {h:probe.metrics([140]*16+[None]*4) for h in (self.net["gateway"],probe.TARGET,probe.SECONDARY)}
        self.good = {h:probe.metrics([10]*20) for h in self.bad}

    def test_try_and_restore(self):
        self.measures.side_effect=[self.bad,self.good]
        plan=wifi_trial.prepare()
        self.assertIn(self.b,wifi_trial.prompt(plan))
        self.wlan.connect.assert_not_called()
        self.assertIn("暂留",wifi_trial.run(plan))
        self.assertEqual(self.current["bssid"],self.b)
        self.assertIsNotNone(self.saved)
        self.assertIn("已核对",wifi_trial.restore())
        self.assertEqual(self.current["bssid"],self.a)
        self.assertIsNone(self.saved)
        self.assertIn("没有",wifi_trial.restore())
        self.assertEqual(self.wlan.connect.call_count,2)

    def test_no_gain_and_probe_error_return(self):
        self.measures.side_effect=[self.bad,self.bad]
        self.assertIn("已确认回到",wifi_trial.run(wifi_trial.prepare()))
        self.assertEqual(self.current["bssid"],self.a)
        self.assertIsNone(self.saved)
        self.wlan.connect.reset_mock()
        self.measures.side_effect=[self.bad,OSError("timeout")]
        self.assertIn("已确认回到",wifi_trial.run(wifi_trial.prepare()))
        self.assertIsNone(self.saved)

    def test_healthy_or_untrusted_skip(self):
        self.measures.return_value=self.good
        self.assertIn("未切换",wifi_trial.run(wifi_trial.prepare()))
        self.target["privacy"]=False
        with self.assertRaises(wifi_trial.TrialError):
            wifi_trial.prepare()
        self.net["medium"]="Hotspot/Other"
        with self.assertRaises(wifi_trial.TrialError):
            wifi_trial.prepare()
        self.wlan.connect.assert_not_called()
        self.call.assert_not_called()

    def test_driver_declines_no_second_reconnect(self):
        self.measures.return_value=self.bad
        self.wlan.connect.side_effect=OSError("driver rejected")
        self.assertIn("已确认回到",wifi_trial.run(wifi_trial.prepare()))
        self.wlan.connect.assert_called_once()
        self.assertIsNone(self.saved)

    def test_bad_snapshot_or_path_change(self):
        self.measures.return_value=self.bad
        plan=wifi_trial.prepare()
        self.current["ssid"]="elsewhere"
        with self.assertRaises(wifi_trial.TrialError):
            wifi_trial.run(plan)
        self.current["ssid"]="school"
        self.call.side_effect=OSError("disk failure")
        with self.assertRaises(OSError):
            wifi_trial.run(plan)
        self.wlan.connect.assert_not_called()

    def test_portal_and_failed_rollback(self):
        self.measures.return_value=self.bad
        self.state.side_effect=[("online",None),("portal",None)]
        self.wlan.wait.side_effect=[dict(self.current,bssid=self.b),None]
        with self.assertRaisesRegex(wifi_trial.TrialError,"保留"):
            wifi_trial.run(wifi_trial.prepare())
        self.assertIsNotNone(self.saved)
        self.current["ssid"]="changed"
        with self.assertRaisesRegex(wifi_trial.TrialError,"未强制"):
            wifi_trial.restore()
        self.assertIsNotNone(self.saved)

    def test_ignore_spurious_gain(self):
        p = probe.path_metrics(self.bad,self.net)
        self.assertFalse(wifi_trial.improved(p,dict(p,gw_ms=3)))
        self.assertFalse(wifi_trial.improved(p,dict(p,gw_ms=3,ms=20,other_loss=40)))
        self.assertTrue(wifi_trial.improved(p,dict(p,gw_ms=3,ms=20)))


class ReleaseSafety(unittest.TestCase):
    def test_source_inventory(self):
        import ast
        import re
        # Assemble legacy identifiers here so the test itself is scanned unchanged.
        removed = "".join(("cu", "t"))
        banned = [("net" + removed), removed + "_state.json", "".join(("sca","py")), "".join(("np","cap")),
                  "".join(("投","毒")), "".join(("key=","clear"))]
        pattern = re.compile(r"\b"+removed+r"\b|" + "|".join(map(re.escape,banned)), re.I)
        self.assertNotRegex(cli.parser().format_help(), pattern)
        for directory, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in {
                ".git", ".venv", ".build-env", "build", "data", "__pycache__", "venv"}]
            for filename in files:
                path = Path(directory)/filename
                if path.suffix.lower() not in {
                        ".py",".ps1",".cmd",".bat",".vbs",".spec",".md",".yml",".yaml",".json",".txt"}:
                    continue
                raw = path.read_bytes()
                src = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
                self.assertNotRegex(filename, pattern)
                self.assertIsNone(pattern.search(src), str(path))
                if path.suffix == ".py" and hasattr(sys, "stdlib_module_names") and path.name != "build_exe.py":
                    local = {"core","gui_app","campus_netkit","build_exe","weaklink"}
                    for node in ast.walk(ast.parse(src)):
                        if isinstance(node, ast.Import):
                            names = [alias.name for alias in node.names]
                        elif isinstance(node, ast.ImportFrom) and not node.level:
                            names = [node.module]
                        else:
                            continue
                        for name in names:
                            self.assertIn(name.split(".")[0], sys.stdlib_module_names | local, str(path))

    def test_experiment_options_and_calm(self):
        from core import cc_boost
        self.assertEqual(set(cc_boost.CHOICES), {"CTCP", "CUBIC"})
        with self.assertRaises(ValueError):
            cc_boost.apply("dctcp")
        with patch.object(cli.bridge, "call", return_value={"message":"ok"}) as ps, \
                patch.object(net_env, "active", side_effect=AssertionError("restore must not require a scan")):
            for arg, op in (("--calm","apply"),("--restore-calm","restore")):
                self.assertEqual(cli.execute(cli.parser().parse_args(["ap",arg])), "ok")
                ps.assert_called_with("calm", op=op)
        self.assertIn("无线", smart._describe(["dc"]))

    def test_cc_baseline_cli_and_failure_log(self):
        from core import cc_boost
        # Test the Python/UAC boundary. Windows also runs real PS transactions
        # with in-memory setters in scripts/test_tune.ps1.
        memory = {"current":"NEWRENO"}
        def bridge(action, admin, op, **kwargs):
            self.assertEqual((action,admin), ("cc",True))
            old = memory["current"]
            if op == "set":
                memory.setdefault("baseline",old)
                memory["current"] = kwargs["provider"]
            else:
                memory["current"] = memory.pop("baseline",old)
            return dict(message="ok",before=old,after=memory["current"],result="changed")
        with tempfile.TemporaryDirectory() as tmp, patch.object(log,"ROOT",Path(tmp)), \
                patch.object(cli.bridge,"call",side_effect=bridge) as call:
            for arg in ("--set ctcp","--set CUBIC","--restore","--restore"):
                cli.execute(cli.parser().parse_args(["cc"]+arg.split()))
            self.assertEqual(memory, {"current":"NEWRENO"})
            call.side_effect = RuntimeError("private detail")
            with self.assertRaisesRegex(RuntimeError,"private detail"):
                cc_boost.restore()
            raw = (Path(tmp)/"experiments.jsonl").read_text("utf-8")
            self.assertNotIn("private detail",raw)
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([r["after"] for r in rows], ["CTCP","CUBIC","NEWRENO","NEWRENO",None])
            self.assertEqual(rows[-1]["result"],"failed")

    def test_qos_ownership_log(self):
        from core import qos_boost
        before = {"present":False}
        after = {"present":True,"dscp":46,"priority":6,"name":"private detail"}
        responses = [dict(before=a,after=b,result=r,message="ok") for a,b,r in (
            (after,after,"conflict"),(before,after,"created"),(after,before,"removed"),
            (before,before,"unchanged"))]
        with tempfile.TemporaryDirectory() as tmp, patch.object(log,"ROOT",Path(tmp)), \
                patch.object(cli.bridge,"call",side_effect=responses) as ps:
            with self.assertRaises(RuntimeError):
                qos_boost.apply()
            for op in ("apply","remove","remove"):
                getattr(qos_boost,op)()
                ps.assert_called_with("qos",admin=True,op=op)
            raw = (Path(tmp)/"experiments.jsonl").read_text("utf-8")
            self.assertNotIn("private detail",raw)
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([r["after"]["present"] for r in rows], [True,True,False,False])
            self.assertEqual(rows[1]["after"]["dscp"],46)

    def test_windowed_result(self):
        import ctypes
        with patch.object(paths,"is_frozen",return_value=True), patch.object(paths.os,"name","nt"), \
                patch.object(ctypes,"windll",create=True) as api, patch.object(sys,"stdout",None), \
                patch.object(sys,"stderr",None):
            self.assertTrue(paths.notify_cli("cc","ok"))
            self.assertTrue(paths.notify_cli("qos","UAC error",True))
            self.assertEqual(api.user32.MessageBoxW.call_count,2)

    @unittest.skipUnless(os.name=="nt","Windows Tk")
    def test_advanced_tools(self):
        import gui_app
        if gui_app.tk is None:
            self.skipTest("Tk unavailable")
        root = gui_app.tk.Tk()
        try:
            with patch.object(cli.bridge,"snapshots",return_value=[]):
                app = gui_app.Desktop(root,autostart=False)
                root.withdraw()
                sample = cb.point({probe.TARGET:probe.metrics([20]*20)},{"medium":"Wi-Fi"},4,{},https=True)
                packet = cb.Statistics(sample).add(sample,0)
                app.dashboard(dict(packet,network="test",label="Wi-Fi",overall=packet["average"],
                                   segment=1,count=0,note="",pending=False,disk_error=False,changed=False))
                self.assertFalse(app.stop_btn.enabled)
                self.assertIn("全程",app.extra.cget("text"))
                app.tools_window()
                app.tools.withdraw()
                root.update_idletasks()
                self.assertTrue(app.tools.winfo_exists())
                app.engine = Mock()
                app.guard_cancel = threading.Event()
                app.stop_monitor()
                app.engine.stop.assert_called_once_with(restore=False)
                self.assertTrue(app.guard_cancel.is_set() and app.guard_paused)
                app.engine = None
                app.busy = False
                app.external = True
                app.guard_cancel.clear()
                app.pause_guard()
                self.assertFalse(app.guard_cancel.is_set())
        finally:
            root.destroy()


class Distribution(unittest.TestCase):
    def test_semver(self):
        cmp = version.compare_versions
        self.assertEqual(cmp("1.0.0+test","v1.0.0"),0)
        self.assertEqual(cmp("v1.2.10","1.2.2"),1)
        order = ["1.2.0-alpha","1.2.0-alpha.1","1.2.0-alpha.beta","1.2.0-beta",
                 "1.2.0-beta.2","1.2.0-beta.11","1.2.0-rc.1","1.2.0","2.0.0"]
        for a,b in zip(order,order[1:]):
            self.assertLess(cmp(a,b),0)
        for bad in ("1.2","01.2.3","1.2.0-01","1.2.3/other"):
            with self.assertRaises(ValueError):
                cmp(bad,"1.0.0")

    def test_frozen_paths(self):
        with tempfile.TemporaryDirectory() as t:
            exe = str(Path(t)/"发行 版"/"CampusNetKit.exe")
            temp = Path(t)/"_MEI999"
            with patch.object(sys,"frozen",True,create=True), patch.object(sys,"_MEIPASS",str(temp),create=True), \
                    patch.object(sys,"executable",exe):
                self.assertEqual(paths.get_resource_dir(),temp)
                self.assertEqual(paths.get_data_dir(),Path(exe).resolve().parent/"data")
                self.assertEqual(paths.build_self_command("--keepalive"),[exe,"--keepalive"])
                self.assertEqual(paths.shortcut_target(),"CampusNetKit.exe")
            self.assertEqual(paths.get_data_dir(),ROOT/"data")
            self.assertEqual(paths.build_self_command("--watch")[1],str(ROOT/"campus_netkit.py"))

    def test_repo_override(self):
        with tempfile.TemporaryDirectory() as t, patch.object(version,"get_data_dir",return_value=Path(t)), \
                patch.dict(os.environ,CAMPUSNETKIT_GITHUB_REPO=""), \
                patch.object(version,"GITHUB_REPO","YOUR_GITHUB_USERNAME/CampusNetKit"), \
                patch.object(updater,"_transfer") as send:
            self.assertEqual(updater.check_for_update()["message"],"尚未配置 GitHub 仓库地址")
            send.assert_not_called()
            (Path(t)/"update_config.json").write_text('{"github_repo":"test/tool"}',encoding="utf-8")
            self.assertEqual(version.repository(),"test/tool")
            os.environ["CAMPUSNETKIT_GITHUB_REPO"]="fork/kit"
            self.assertEqual(version.repository(),"fork/kit")
            os.environ["CAMPUSNETKIT_GITHUB_REPO"]="evil/path?redirect=1"
            with self.assertRaises(ValueError):
                version.repository()

    def test_update_script(self):
        raw = updater.render_update_cmd(3344,"a"*64)
        cmd = raw.decode("ascii")
        self.assertNotIn(b"\n",raw.replace(b"\r\n",b""))
        for term in ("-Id 3344","WaitForExit(20000)",".old","Move($old,$exe)","Get-FileHash",
                     "Move($new,$exe)","Start-Process","del /q"):
            self.assertIn(term,cmd)
        for term in ("data\\","smart_session","rmdir","Remove-Item","taskkill"):
            self.assertNotIn(term,cmd)
        with self.assertRaises(updater.UpdateError):
            updater.apply_exe_update("new.exe","old.exe",123)

    def test_no_restore_on_update_handoff(self):
        with tempfile.TemporaryDirectory() as t:
            baseline = Path(t)/"smart_session.json"
            baseline.write_bytes(b"baseline")
            with patch.object(smart,"SESSION",baseline),patch.object(smart.tune_bridge,"call") as call:
                e = cb.ContinuousBoost(journal=log.Journal(Path(t)/"logs"))
                e.stop(restore=False)
                e._finish()
                call.assert_not_called()
                self.assertEqual(baseline.read_bytes(),b"baseline")


class ReleaseHandler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_GET(self):
        s = self.server
        base = s.url+"/owner/kit/releases"
        prefix = base+"/download/"+s.tag+"/"
        s.requests.append((self.path,self.headers.get("Range")))
        manifest = self.path=="/owner/kit/releases/latest/download/update.json"
        if manifest and s.manifest_error:
            self.send_error(s.manifest_error)
            return
        if not manifest and self.path=="/repos/owner/kit/releases/latest" and s.limited:
            self.send_response(403)
            self.send_header("X-RateLimit-Remaining","0")
            self.end_headers()
            return
        if manifest or self.path=="/repos/owner/kit/releases/latest":
            body = json.dumps(dict(schema=1,repo="owner/kit",tag_name=s.tag,name="CampusNetKit",body="更新说明",
                                   html_url=base+"/tag/"+s.tag,published_at="2026-01-01",
                                   assets=[dict(name=n,browser_download_url=prefix+n,
                                                size=len(b)) for n,b in s.assets.items()])).encode("utf-8")
        elif self.path.rsplit("/",1)[-1] in s.assets:
            body = s.assets[self.path.rsplit("/",1)[-1]]
        else:
            self.send_error(404)
            return
        offset = int(self.headers.get("Range","bytes=0-")[6:-1])
        self.send_response(206 if offset else 200)
        if offset:
            self.send_header("Content-Range",f"bytes {offset}-{len(body)-1}/{len(body)}")
        self.send_header("Content-Length",str(len(body)-offset))
        self.end_headers()
        if s.interrupt and self.path.endswith(".exe"):
            s.interrupt = False
            body = body[:131072]
        try:
            self.wfile.write(body[offset:])
        except OSError:
            pass


class Releases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1",0),ReleaseHandler)
        cls.http.url = "http://127.0.0.1:%d"%cls.http.server_port
        threading.Thread(target=cls.http.serve_forever,daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        s = self.http
        s.tag,s.interrupt,s.requests = "v1.1.0",False,[]
        s.limited,s.manifest_error = False,None
        self.name = updater.PACKAGES[0]
        self.body = b"MZ"+bytes(range(256))*2000
        self.sha = hashlib.sha256(self.body).hexdigest()
        s.assets = {self.name:self.body,updater.SUMS:f"{self.sha}  {self.name}\r\n".encode()}
        for p in (patch.multiple(updater,_API=s.url,_WEB=s.url),
                  patch.object(updater,"updates_dir",return_value=self.folder),
                  patch.object(version,"APP_VERSION","1.0.0"),
                  patch.object(proxy_fix,"current",return_value=None),
                  patch.dict(os.environ,CAMPUSNETKIT_GITHUB_REPO="owner/kit"),
                  patch("urllib.request.getproxies",return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def download(self,progress=None,cancel=None):
        release = updater.check_for_update()
        self.assertTrue(release["available"])
        expected = updater.expected_hash(release)
        return updater.download_update(release["asset"],expected,progress,cancel)

    def test_manifest_without_api(self):
        self.http.limited = True
        info = updater.check_for_update()
        self.assertEqual(info["source"],"manifest")
        self.assertTrue(info["available"])
        self.assertEqual(self.download().read_bytes(),self.body)
        self.assertFalse(any(path.startswith("/repos/") for path,_ in self.http.requests))

    def test_older_release_api_fallback(self):
        self.http.manifest_error = 404
        self.assertEqual(updater.check_for_update()["source"],"api")
        self.http.requests.clear()
        self.http.limited = True
        with self.assertRaisesRegex(updater.UpdateError,"限制"):
            updater.check_for_update()
        self.assertEqual(sum(path.startswith("/repos/") for path,_ in self.http.requests),1)

    def test_manifest_integrity(self):
        from build_exe import write_manifest
        for name,content in self.http.assets.items():
            (self.folder/name).write_bytes(content)
        write_manifest(self.folder,"owner/kit","v1.1.0","说明")
        data = json.loads((self.folder/"update.json").read_bytes())
        with patch.object(updater,"_WEB","https://github.com"):
            def parse(obj):
                return updater._parse_release(json.dumps(obj).encode(),"owner/kit","manifest")
            self.assertEqual(parse(data)["body"],"说明")
            for bad in (dict(data,repo="wrong/repo"),dict(data,assets=[]),dict(data,prerelease=True),
                        dict(data,html_url="https://example.org"),dict(data,schema=2)):
                with self.assertRaises(updater.UpdateError):
                    parse(bad)
            data["assets"][0]["browser_download_url"] = "https://example.org/CampusNetKit.exe"
            with self.assertRaises(updater.UpdateError):
                parse(data)

    def test_discovery_and_retry(self):
        self.http.interrupt = True
        progress = []
        path = self.download(lambda *p:progress.append(p))
        self.assertEqual(path.read_bytes(),self.body)
        self.assertEqual(progress[-1][:2],(len(self.body),len(self.body)))
        self.assertEqual(self.http.requests[-1][1],"bytes=131072-")
        self.http.tag="v1.0.0"
        self.assertFalse(updater.check_for_update()["available"])

    def test_tampered_download(self):
        self.http.assets[self.name] = self.body[:-1]+b"X"
        with self.assertRaisesRegex(updater.UpdateError,"SHA-256"):
            self.download()
        self.assertFalse(list(self.folder.iterdir()))

    def test_cancel(self):
        cancel = threading.Event()
        with self.assertRaises(InterruptedError):
            self.download(lambda *_:cancel.set(),cancel)
        self.assertFalse(list(self.folder.iterdir()))

    def test_checksum_exact_match(self):
        for data in (b"bad",self.http.assets[updater.SUMS]*2,
                     self.http.assets[updater.SUMS].replace(b".exe",b".exe.bak")):
            self.http.assets[updater.SUMS]=data
            with self.assertRaises(updater.UpdateError):
                self.download()
        del self.http.assets[updater.SUMS]
        with self.assertRaises(updater.UpdateError):
            self.download()
        self.assertFalse(any(path.endswith(".exe") for path,_ in self.http.requests))

    def test_proxy_fallback(self):
        direct = updater._openers()[0]
        bad = Mock()
        bad.open.side_effect = TimeoutError()
        with patch.object(proxy_fix,"current",return_value="127.0.0.1:7890"), \
                patch.object(proxy_fix,"inspect_proxy",return_value="ALIVE"), \
                patch("urllib.request.build_opener",side_effect=[direct,bad]):
            self.assertTrue(updater.check_for_update()["available"])
            bad.open.assert_called_once()
            self.assertEqual(bad.open.call_args.kwargs["timeout"],10)
        with patch.object(updater,"_openers",return_value=[bad,direct]):
            self.assertTrue(updater.check_for_update()["available"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
