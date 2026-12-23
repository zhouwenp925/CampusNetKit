"""One owner, event-driven writes, lightweight read-only sampling between events."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import math
import os
import platform
import threading
import time

from . import DATA, dns_boost, launcher, link_quality, live_link, net_env, portal_guard, probe, proxy_fix
from . import smart_boost as smart, telemetry, tune_bridge
from .telemetry import fmt

IDLE, INITIALIZING, ACTIVE, RESTORING = "IDLE", "INITIALIZING", "CONTINUOUS_ACTIVE", "RESTORING"
LEASE = DATA/"continuous.lock"
KEYS = ("ms", "dns", "loss", "jitter", "gw_ms", "gw_loss", "other_ms", "other_loss")
STATUS = {"online":"已联网", "offline":"连接中断", "portal":"需要登录"}


def is_admin():
    return os.name == "nt" and bool(ctypes.windll.shell32.IsUserAnAdmin())


def web_result(data):
    return {k:data.get(k) for k in ("https","https_ms","https_attempts")}


def point(ping, net, dns, radio, status="online", https=None, https_ms=None, https_attempts=None):
    return dict(probe.path_metrics(ping,net), dns=dns, status=status, https=https, https_ms=https_ms,
                https_attempts=https_attempts,
                **{k:radio.get(k) for k in ("dbm","link","up","down","ap")})


def path_summary(p):
    link = p.get("physical") or "实体链路未知"
    if p.get("ap"):
        link += " AP%d" % p["ap"]
    https = {True:"可达",False:"未通过",None:"—"}[p.get("https")]
    if p.get("https_ms") is not None and p.get("https"):
        if len(p.get("https_attempts") or [])>1:
            https = "备站可达，总计"
        https += " " + fmt(p["https_ms"]," ms")
    return "%s网关 %s / 丢包 %s · 备用测点 %s / 丢包 %s · HTTPS %s" % (
        link+" " if p.get("physical") else "实体", fmt(p.get("gw_ms")," ms"),fmt(p.get("gw_loss"),"%"),
        fmt(p.get("other_ms")," ms"),fmt(p.get("other_loss"),"%"),https)


def describe(p):
    return "延迟 %s · 丢包 %s · DNS %s" % (fmt(p.get("ms")," ms"),fmt(p.get("loss"),"%"),fmt(p.get("dns")," ms"))


def delta(before, current):
    if before and current is not None:
        return round(100*(current-before)/before, 1)


def verdict(before, mean, current):
    if current.get("status", "online") != "online":
        return "等待登录或网络恢复，暂不判断加速效果"
    if link_quality.shared_slowdown(current):
        return link_quality.advice(current)
    if current.get("https") is False:
        return "HTTPS 探测未通过 · 请核对网页、认证和代理状态，不能单凭 Ping 判断"
    if current.get("https") and len(current.get("https_attempts") or [])>1:
        return "首个 HTTPS 站点未通过，备用站点可达 · 总耗时含重试，请核对实际应用"
    if current.get("https") and (current.get("https_ms") or 0)>=1500:
        return "HTTPS 响应较慢 · 单站耗时含解析、握手和响应等待，建议对比实际使用的网站"
    base, now, avg = before.get("ms"), current.get("ms"), mean.get("ms")
    if current.get("https") and (current.get("loss") or 0) >= 10 and current.get("other_loss") == 0:
        return "主测点丢包，备用测点和 HTTPS 正常，不能据此判定断网"
    if current.get("https") and (current.get("other_loss") or 0) >= 10 and current.get("loss") == 0:
        return "备用测点丢包，主测点和 HTTPS 正常，不能据此判定断网"
    if now is None and current.get("https"):
        return "HTTPS 可达，但主测点未响应，暂不比较延迟"
    if current.get("virtual") and current.get("gw_ms") is None and current.get("https"):
        return "虚拟路径可用，实体网关暂无有效样本，暂不定位瓶颈"
    if None in (base, now, avg):
        return "外网探针响应不足，暂无法比较，可能存在 ICMP 限制"
    spike = now > max(base*1.6, base+30) or (current.get("loss") or 0) >= 20
    if spike and (current.get("up") or 0)+(current.get("down") or 0) >= 1024:
        return "本机高负载抢网 · 波动可能由本机高流量传输引起，试试暂停同步或下载"
    gw, old = current.get("gw_ms"), before.get("gw_ms")
    if spike and current.get("virtual"):
        return "虚拟路径波动 · 请分别核对实体网关和隧道连接"
    if (spike and gw is not None and old is not None and gw <= old+5 and current.get("gw_loss") == 0
            and ((current.get("jitter") or 0) > 15 or (current.get("loss") or 0) > 0 or now > base+40)):
        return "网关平稳，外网测点波动 · 单凭探测结果无法定位出口拥堵"
    loss_change = (mean.get("loss") or 0)-(before.get("loss") or 0)
    if avg > base + max(5,base*.15) or loss_change >= 5:
        return "延迟或丢包较基准上升 · 建议复测后核对本段操作记录"
    if avg <= base - max(3,base*.15) and loss_change <= 0:
        return "本段均值下降 · 丢包未增加，仍需排除自然波动"
    if (mean.get("loss") or 0) >= 5:
        return "本段持续有探测丢包 · 结合网关、备用测点与 HTTPS 排查"
    return "持续稳定 · 暂无明显改善或退化"


class Totals:
    """Sent packets weight loss, replies weight RTT. Missing probes have no weight."""
    def __init__(self):
        self.sums = {k:[0,0] for k in KEYS}
        self.rounds = self.offline = self.sent = self.received = 0
        self.https_ok = self.https_tests = 0

    def add(self,p):
        self.rounds += 1
        self.offline += int(p.get("status","online") != "online")
        self.sent += p.get("sent",0)
        self.received += p.get("received",0)
        if p.get("https") is not None:
            self.https_tests += 1
            self.https_ok += int(p["https"])
        for key,pair in self.sums.items():
            if p.get(key) is None:
                continue
            prefix = "other_" if key.startswith("other_") else "gw_" if key.startswith("gw_") else ""
            if key.endswith("loss") and p.get(prefix+"sent"):
                sent = p[prefix+"sent"]
                pair[0] += 100*(sent-p[prefix+"received"])
                pair[1] += sent
            else:
                weight = 1 if key=="dns" else p.get(prefix+"received",1)
                if key=="jitter" and "received" in p:
                    weight = max(0,weight-1)
                pair[0] += p[key]*weight
                pair[1] += weight
        return self.result()

    def result(self):
        return dict({k:round(v/n,2) if n else None for k,(v,n) in self.sums.items()},
                    rounds=self.rounds,offline=self.offline,sent=self.sent,received=self.received,
                    https_ok=self.https_ok,https_tests=self.https_tests)


class Statistics:
    """All-time totals are constant-space. Reset when the comparison network changes."""
    def __init__(self, before=None):
        self.before, self.post = before or {}, {}
        self.window = deque()
        self.series = deque(maxlen=50)
        self.totals = Totals()

    def add(self, p, now, mark=False):
        self.window.append((now,p))
        while self.window and now-self.window[0][0] > 300:
            self.window.popleft()
        self.series.append(dict(p, at=now, mark=mark))
        average = self.totals.add(p)
        recent = Totals()
        for _,sample in self.window:
            recent.add(sample)
        recent = recent.result()
        conclusion = verdict(self.before,average,p)
        affected = sum(link_quality.shared_slowdown(q) for _,q in self.window)
        if (affected >= 3 and affected*4 >= len(self.window) and p.get("status","online")=="online"):
            conclusion = "近 5 分钟 %d/%d 轮网关与外网同时波动 · %s" % (
                affected,len(self.window),link_quality.advice(p).split(" · ")[-1])
        return dict(before=self.before,post=self.post,current=p,average=average,recent=recent,
                    series=list(self.series),verdict=conclusion)


def chart_points(series, baseline, width, height, slots=50):
    """Map to logical pixels. Missing RTT creates a gap, not a fabricated zero."""
    rows = list(series)[-slots:]
    values = [p.get("ms") for p in rows] + [baseline]
    top = max([10]+[x for x in values if x is not None and math.isfinite(x)])
    unit = 10**max(0,math.floor(math.log10(top))-1)
    top = math.ceil(top*1.1/unit)*unit

    def y(value):
        if value is not None and math.isfinite(value):
            return height*(1-min(1,max(0,value/top)))
    step = width/max(1,slots-1)
    pts = [(width-(len(rows)-1-i)*step,y(p.get("ms"))) for i,p in enumerate(rows)]
    return top,y(baseline),pts


class ContinuousBoost:
    def __init__(self, notify=None, interval=12, dns_enabled=True, journal=None, guard=True):
        if not 5 <= interval <= 300:
            raise ValueError("采样间隔应为 5 到 300 秒")
        self.notify = notify or (lambda event,value: None)
        self.interval, self.dns_enabled, self.guard = interval,dns_enabled,guard
        self.journal = journal or telemetry.Journal()
        self.journal.subscribe(lambda e:self.notify("log",e))
        self.cancel, self.wake, self.manual = threading.Event(),threading.Event(),threading.Event()
        self.state, self.thread = IDLE, None
        self.admin, self.pending = is_admin(), False
        self.restore, self.changed, self.authorized = False, False, False
        self.overall = Totals()
        self.segment = 0
        self.underlay = None
        self.probe_note = ""
        self.segment_changed = False
        self.stats, self.net, self.link = Statistics(), {}, {}
        self.meter = live_link.LinkMeter()
        self.breaker = proxy_fix.Breaker()
        self.reminder = portal_guard.PortalGuard(self._remind)
        self.status, self.network, self.label = None,"等待网络",""
        self.count, self.mark, self.heavy = 0,False,False
        self.ready, self.last, self.route = False,None,None
        self.bad_dns, self.cooldown = 0,0
        self.dns_primary = None
        self.unstable = False
        self.outcome, self.failed = "",False
        self.next_sample = 0

    def _state(self, name):
        self.state = name
        self.notify("state",name)

    def _progress(self, n, text):
        self.notify("progress",(n,text))

    def start(self):
        if self.thread is not None:
            raise RuntimeError("会话已启动")
        self.thread = threading.Thread(target=self.run, name="CampusNetKit-watch")
        self.thread.start()
        return self

    def stop(self, restore=False, authorize_restore=False):
        self.restore = restore
        self.authorized = authorize_restore
        self.cancel.set()
        self.wake.set()

    def retest(self):
        self.manual.set()
        self.wake.set()

    def _action(self, text, data=None, category="self_heal", level="info", success=False):
        if success:
            self.probe_note = ""
            self.count += 1
            self.mark = True
        self.journal.log(category,text,dict(data or {},protected=success),level,count=self.count)

    def _remind(self, url):
        self._action("校园网已掉线，请在浏览器中登录",level="warning")
        self.notify("portal",url)

    def _status(self, status, url):
        if self.status != status:
            if self.status is not None:
                self.journal.log("connectivity",STATUS[status],level="info" if status=="online" else "warning")
            self.status = status
            self.notify("connection",(status,url))
        if self.guard:
            self.reminder.update(status,url)
        if status != "online":
            self.breaker.failures = 0
            self.bad_dns = 0

    def _record(self, p):
        packet = self.stats.add(p,time.monotonic(),self.mark)
        packet["overall"] = self.overall.add(p)
        packet["segment"] = self.segment
        self.mark = False
        if packet["verdict"].startswith(("本段均值下降","持续稳定","延迟或丢包")):
            if len(packet["series"])<3:
                packet["verdict"] = "正在积累样本 · 先看即时对比，连续测量后再判断趋势"
            elif not self.segment_changed and packet["verdict"].startswith("本段均值下降"):
                packet["verdict"] = "实测均值下降 · 本段未修改参数，变化可能来自网络自然波动"
        v = packet["verdict"]
        if v.startswith("本机高负载") and not self.heavy:
            self._action(v,{"up":p.get("up"),"down":p.get("down")},level="warning",success=False)
        self.heavy = v.startswith("本机高负载")
        packet.update(network=self.network,label=self.label,pending=self.pending,count=self.count,note=self.probe_note,
                      changed=self.segment_changed,disk_error=self.journal.disk_error)
        self.notify("dashboard",packet)
        return packet

    def _trace(self, info, plan, preview, reason):
        primary = smart.current_dns(info) or {}
        old = primary.get("median_ms")
        options = [r["median_ms"] for r in info["dns"] if r["server"] in dns_boost.CANDIDATES
                   and r["received"]==len(dns_boost.DOMAINS) and r["median_ms"] is not None]
        best = min(options,default=None)
        virtual = info["net"]["medium"] == "Hotspot/Other"
        control = probe.path_metrics(info.get("ping",{}),info["net"])
        decision = ("虚拟接口，保留设置" if virtual else "未开启 DNS 优选" if not self.dns_enabled else
                    "链路波动或对照不足，跳过 DNS 优选" if not link_quality.usable_for_dns(control) else
                    "满足切换条件" if plan["servers"] else "无可靠收益，保留当前 DNS")
        self.journal.log("decision_trace",reason+" · "+decision,dict(
            admin=self.admin, preset=plan["preset"], properties=preview.get("properties",[]),
            changes=preview.get("changes",[]), initial_rto=preview.get("rto"),
            dns=dict(ranking=info["dns"],primary_ms=old,best_ms=best,
                     delta_ms=round(old-best,2) if old is not None and best is not None else None,
                     healthy_ms=60, minimum_gain_ms=20,trigger_ms=120,required_rounds=3,choice=plan["servers"]),
            proxy=info["proxy"],proxy_policy="仅连续三次本机代理失败且直连成功后熔断" if self.guard else "保护已关闭"))

    def _write(self, action, **params):
        if self.cancel.is_set():
            return {}
        with launcher.exclusive(smart.LOCK):
            if net_env.detect()[0] != "online" or self.cancel.is_set():
                return {}
            if live_link.route() != self.route or live_link.underlay_key(self.net) != self.underlay:
                return {}
            start = time.monotonic()
            try:
                result = tune_bridge.call(action,admin=False,**params)
            except Exception as exc:
                self.journal.log("apply_result","调整未完成，请查看异常和恢复记录",
                                 dict(action=action,ok=False,elapsed_ms=round((time.monotonic()-start)*1000),
                                      code=type(exc).__name__),"error")
                raise
            if result.get("changed"):
                self.changed = True
                self.segment_changed = True
                self.probe_note = ""
            self.journal.log("apply_result","已备份并应用 %d 项设置" % len(result.get("changed",[])),
                             dict(result,elapsed_ms=round((time.monotonic()-start)*1000)))
            return result

    def _apply(self, info, reason, dns_only=False):
        plan = smart.decide(info,self.dns_enabled)
        if dns_only and info.get("timeout_servers"):
            plan["servers"] = info["timeout_servers"]
        plan["expected"] = None  # the breaker alone may change ProxyEnable
        virtual = info["net"]["medium"] == "Hotspot/Other"
        preview = {} if dns_only or virtual else tune_bridge.automatic_plan(info["net"],plan["preset"])
        self._trace(info, plan, preview, reason)
        if not plan["servers"] and not preview.get("changes"):
            note = smart.VPN if virtual else ("DNS 暂无可靠替代" if dns_only else
                    "未发现需要自动调整的设置，继续监测")
        elif not self.admin:
            self.pending = True
            note = "发现可调整项，点击「提权自动修复」可在本次运行中自动应用"
            self.notify("permission",note)
        else:
            self._progress(52,"正在备份并应用必要调整" if not dns_only else "正在单独切换 DNS")
            result = self._write("maintain",dnsOnly=dns_only,**plan)
            if result.get("changed"):
                if "dns" in result.get("kinds",[]):
                    self.net["dns"] = plan["servers"]
                return True
            note = "设置或连接已变化，未写入新参数"
        if not dns_only:
            self.probe_note = note
        self.journal.log("apply_result",note,{"changed":[]})
        return False

    def _baseline(self, reason):
        first = self.status is None
        self.probe_note = ""
        self.segment_changed = False
        initial_route = live_link.route()
        initial_routes = live_link.routes()
        info = smart.inspect_network_brief(self._progress,full=True,dns_enabled=self.dns_enabled)
        self.net = info["net"]
        self.route = live_link.route()
        self.underlay = live_link.underlay_key(self.net)
        self.link = self.meter.read(self.net)
        self.network = telemetry.clean_text((self.net.get("alias") if self.net.get("physical") else self.link.get("ssid")) or self.net.get("profile") or
                                             self.net.get("alias") or info["label"])
        self.label = info["label"]
        self.stats = Statistics()
        self.segment += 1
        self.pending = self.ready = False
        self.bad_dns, self.cooldown, self.breaker.failures = 0,0,0
        self.dns_primary = None
        self.unstable = False
        meta = dict(system=platform.platform(),admin=self.admin,adapter=self.net.get("alias"),
                    guid_suffix=self.net.get("guid","")[-6:],network=self.network,medium=self.label,
                    active_scan=False,proxy=info["proxy"],
                    physical=(self.net.get("physical") or {}).get("medium"),
                    dbm=self.link.get("dbm"),link=self.link.get("link"),ap=self.link.get("ap"),interval=self.interval)
        self.journal.log("session_start" if first else "network",reason+" · "+self.network,meta,
                         network=self.network,before={},post={},average={},overall=self.overall.result(),segment=self.segment,verdict="正在检测")
        self._status(info["status"],info["url"])
        if (initial_route != self.route or self.link.get("changed") or
                (self.net.get("physical") and initial_routes != live_link.routes())):
            self.journal.log("decision_trace","测速期间路由切换，丢弃跨网络样本，下一轮重新检测",level="warning")
            return
        if self.status != "online" or self.cancel.is_set():
            self._sample(point({},self.net,None,self.link,self.status))
            return
        self.ready = True
        before = point(info["ping"],self.net,(smart.current_dns(info) or {}).get("median_ms"),self.link,**web_result(info))
        self.stats.before = before
        self.journal.log("baseline_probe","本段基准 20 包 · "+describe(before),
                         dict(ping=info["ping"],dns=info["dns"],**web_result(before)),before=before)
        self._progress(40,"正在核对网卡、DNS 和代理状态")
        applied = False
        try:
            applied = self._apply(info,reason)
        except Exception as exc:
            self.probe_note = "适配未完成，保留监控，请检查网络或恢复记录"
            self.journal.error(self.probe_note,exc)
        if self.cancel.is_set():
            return
        if not first:
            self._action(reason+" · 已重建基准"+("并增量调整" if applied else "，未修改设置"),
                         category="auto_optimize",success=applied)
        self._progress(76,"正在复测 20 包，确认网络与基准一致")
        after = smart._retest(info,cancel=self.cancel)
        if self.cancel.is_set():
            return
        if not after or after["status"] != "online":
            self.ready = False
            if not after and (live_link.route()!=self.route or live_link.underlay_key(self.net)!=self.underlay):
                self.journal.log("post_probe","路径改变，已丢弃复测样本",level="warning")
                return
            self._status(after["status"] if after else "offline",after.get("url") if after else None)
            self.journal.log("post_probe","连接未恢复或网络已切换，跳过本次对比",level="warning")
            self._sample(point({},self.net,None,self.link,self.status))
            return
        self.net = after["net"]
        latest = self.meter.read(self.net)
        if (live_link.route()!=self.route or live_link.underlay_key(self.net)!=self.underlay or latest.get("changed") or
                (latest.get("ssid") and self.link.get("ssid") and latest["ssid"]!=self.link["ssid"])):
            self.ready = False
            self.journal.log("post_probe","复测期间网络发生变化，下一轮重新建立基准",level="warning")
            return
        if latest.get("ap") and self.link.get("ap") and latest["ap"]!=self.link["ap"]:
            self.journal.log("post_probe","复测时 Wi-Fi 已漫游，跳过跨接入点对比",level="warning",
                             before={},verdict="接入点已变化，未对比")
            self.ready = False
            self.stats = Statistics()
            self.link = latest
            return
        self.link = latest
        post = point(after["ping"],self.net,(smart.current_dns(after) or {}).get("median_ms"),self.link,**web_result(after))
        self.stats.post = post
        rate = delta(before["ms"],post["ms"])
        note = "已应用调整" if applied else "未修改参数，仅反映自然波动"
        packet = self._record(post)
        self.journal.log("post_probe","复测 20 包 · "+describe(post)+" · "+note,
                         dict(ping=after["ping"],dns=after["dns"],latency_change_pct=rate,
                              applied=applied,**web_result(post)),
                         post=post,average=packet["average"],overall=packet["overall"],verdict=note)
        self._progress(100,note)

    def _check_dns(self, p, ping, now):
        # Direct UDP bypasses the resolver cache. Flushing it cannot repair a lost UDP answer.
        primary = next(iter(self.net.get("dns",[])),None)
        if self.dns_primary != primary:
            self.bad_dns,self.dns_primary = 0,primary
        if (not self.dns_enabled or not primary or now < self.cooldown or not p.get("dns_tested")
                or not link_quality.usable_for_dns(p)):
            self.bad_dns = 0
            return
        elapsed = p["dns"]
        self.bad_dns = self.bad_dns+1 if elapsed is None or elapsed > 120 else 0
        if self.bad_dns < 3:
            return
        self.cooldown,self.bad_dns = now+300,0
        info = dict(status="online",net=self.net,dns=dns_boost.rank(self.net),ping=ping,proxy="独立检测")
        current = smart.current_dns(info)
        if current and not current["received"]:
            candidates = [r for r in info["dns"] if r["server"] in dns_boost.CANDIDATES
                          and r["received"]==len(dns_boost.DOMAINS) and r["median_ms"] is not None
                          and r["median_ms"] <= 100]
            if candidates:
                info["timeout_servers"] = dns_boost.choose(self.net,candidates)
        if self._apply(info,"链路平稳且 DNS 连慢三轮，重新优选",dns_only=True):
            self._action("已切换 DNS，下一轮验证效果",{"previous_ms":elapsed},success=True)
        else:
            self._action("DNS 已重新测速，保留当前设置")

    def _maintenance(self,p,ping):
        shared = link_quality.shared_slowdown(p)
        if shared and not self.unstable:
            self.journal.log("decision_trace","网关和外网同时波动，暂停 DNS 优选和代理熔断",
                             {k:p[k] for k in ("gw_loss","loss","other_loss","gw_ms")},level="warning")
        self.unstable = shared
        if shared:
            self.breaker.failures = self.bad_dns = 0
            p["proxy"] = "deferred"
            return
        p["proxy"] = self._proxy()
        self._check_dns(p,ping,time.monotonic())

    def _proxy(self):
        if not self.guard:
            return "off"
        server = proxy_fix.current(static_only=True)

        def protect(_, expected):
            if proxy_fix.current(static_only=True) != expected or self.cancel.is_set():
                return False
            return bool(self._write("protect",expected=expected).get("changed"))

        result = self.breaker.check(server,test=probe.tls,mutate=protect)
        if result == "disabled":
            self._action(portal_guard.PROTECTED,success=True)
        elif result == "suspect":
            self.journal.log("decision_trace","本机代理握手失败，直连成功，继续复核",
                             {"round":self.breaker.failures},level="warning")
        return result

    def tick(self, manual=False):
        now = time.time()
        gap = now-self.last if self.last is not None else 0
        self.last = now
        route = live_link.route()
        radio = self.meter.read(self.net)
        changed = (radio.get("changed") or live_link.underlay_key(self.net)!=self.underlay or (route and route != self.route) or any(
            radio.get(k) and self.link.get(k) and radio[k] != self.link[k] for k in ("ssid","network_id")))
        resumed = gap < -3 or gap > self.interval+30
        if self.ready and self.route and not route:
            self.ready = False
            self._status("offline",None)
            self._sample(point({},self.net,None,radio,self.status))
            return
        if (route and changed) or resumed:
            self._baseline("休眠唤醒或时钟跳变" if resumed else "检测到网络切换")
            return
        if not self.ready:
            status,url = net_env.detect()
            if status=="online" and route:
                self._baseline("网络恢复")
                return
            self._status(status if status=="portal" else "offline",url)
            self._sample(point({},self.net,None,radio,self.status))
            return
        if radio.get("ap") and self.link.get("ap") and self.link["ap"]!=radio["ap"]:
            self.journal.log("network_roam","同一 Wi-Fi 的接入点变化 · AP%d → AP%d" % (
                self.link["ap"],radio["ap"]))
            self.bad_dns = self.breaker.failures = 0
        if radio.get("ap"):
            self.link["ap"] = radio["ap"]
        if radio.get("dns_servers"):
            self.net["dns"] = radio["dns_servers"]
        for key in ("ssid","network_id"):
            if radio.get(key):
                self.link[key] = radio[key]
        primary = self.net["dns"][:1]
        status,url = net_env.detect()
        self._status(status,url)
        if manual:
            measured = smart.measure_path(self.net)
            ping,web = measured["ping"],web_result(measured)
            elapsed = (smart.current_dns(dict(measured,net=self.net)) or {}).get("median_ms")
        else:
            with ThreadPoolExecutor(3) as pool:
                tests = pool.submit(smart._optional,probe.benchmark,{},self.net,probe.TARGET,3)
                dns = pool.submit(smart._optional,dns_boost.query,None,primary[0],dns_boost.DOMAINS[0]) if primary else None
                web = smart._optional(probe.https_sample,{}) if status=="online" else {}
                elapsed = dns.result() if dns else None
                ping = tests.result()
        if self.cancel.is_set():
            return
        if live_link.route()!=route or live_link.underlay_key(self.net)!=self.underlay:
            self.ready = False
            self.journal.log("decision_trace","采样中路径改变，已丢弃混合样本")
            return
        p = point(ping,self.net,elapsed,radio,status,**web)
        p["dns_tested"] = bool(primary)
        if not manual and status=="online" and route and route==self.route:
            try:
                self._maintenance(p,ping)
            except Exception as exc:
                self.journal.error("自动保护未完成，下一轮继续检测",exc)
        if manual:
            self.journal.log("retest","手动复测 20 包 · "+describe(p),dict(p,ping=ping))
        self._sample(p)

    def _sample(self,p):
        status = p["status"]
        packet = self._record(p)
        self.journal.log("sample",STATUS[status]+" · "+describe(p),p,
                         level="warning" if status!="online" or p.get("loss") or p.get("gw_loss") or p.get("https") is False else "info",
                         average=packet["average"],overall=packet["overall"],verdict=packet["verdict"])

    def _finish(self):
        self._state(RESTORING)
        if self.journal.index.get("verdict") == "正在检测":
            self.journal.log("decision_trace","末段未完成复测，保留已完成的采样统计",
                             verdict="已停止，最后一段未完成复测，不能判断该段效果")
        self.outcome = "已停止，保留原有恢复记录" if smart.SESSION.exists() else "已停止，没有需要还原的改动"
        if self.restore and smart.SESSION.exists():
            with launcher.exclusive(smart.LOCK):
                saved = json.loads(smart.SESSION.read_text("utf-8"))
                needs_prompt = not self.admin and saved.get("needsAdmin",True)
                if needs_prompt and not self.authorized:
                    self.outcome = "已停止，原有设置需管理员恢复，请点击「恢复设置」"
                else:
                    result = tune_bridge.call("restore",admin=needs_prompt,snapshot=saved["snapshot"])
                    if smart.SESSION.exists():
                        raise RuntimeError("恢复未完成")
                    self.outcome = "已停止，已恢复加速前设置"
                    self.journal.log("restore_result",self.outcome,result)
                    return
        self.journal.log("restore_result",self.outcome)

    def run(self):
        try:
            with launcher.exclusive(LEASE):
                self._state(INITIALIZING)
                try:
                    self._baseline("开启持续加速")
                    if not self.cancel.is_set():
                        self._state(ACTIVE)
                    delay = self.interval
                    while not self.cancel.is_set():
                        self.last = time.time()
                        self.next_sample = time.monotonic()+delay
                        self.wake.wait(delay)
                        self.wake.clear()
                        if self.cancel.is_set():
                            break
                        manual = self.manual.is_set()
                        self.manual.clear()
                        started = time.monotonic()
                        try:
                            self.tick(manual)
                        except Exception as exc:
                            self.journal.error("本轮检测失败，稍后自动重试",exc)
                        delay = max(1,self.interval-(time.monotonic()-started))
                except Exception as exc:
                    self.failed = True
                    self.journal.error("初始化失败，已停止",exc)
                    self.restore = False
                try:
                    self._finish()
                    if self.failed:
                        self.outcome = "初始化失败 · "+self.outcome
                except Exception as exc:
                    self.failed = True
                    self.outcome = "恢复未完成，已保留加密备份。请重试恢复设置"
                    self.journal.error(self.outcome,exc)
        except OSError:
            self.failed = True
            self.outcome = "已有持续加速会话，或无法写入数据目录"
        finally:
            self._state(IDLE)
            self.notify("finished",self.outcome)
