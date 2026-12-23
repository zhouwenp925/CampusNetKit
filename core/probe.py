"""ICMP via Windows iphlpapi, TLS via verified HTTPS CONNECT."""
import ctypes as c
import http.client
import os
import socket
import ssl
import statistics
from .telemetry import percentile
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from .tune_bridge import call

TARGET = "223.5.5.5"
SECONDARY = "119.29.29.29"
TLS_HOSTS = ("www.baidu.com", "www.qq.com")


def endpoint(server):
    if not server:
        return None
    if "=" in server:
        pairs = dict(s.strip().split("=", 1) for s in server.split(";") if "=" in s)
        server = pairs.get("https", "")
    try:
        u = urlsplit(server if "://" in server else "http://" + server)
        if u.scheme == "http" and u.hostname and u.port and not u.username and not u.path:
            return u.hostname, u.port
    except ValueError:
        pass
    return None


def tls(server=None, host=None, timeout=4):
    if host is None:
        for site in TLS_HOSTS:
            result = tls(server, site, timeout)
            if result in ("ok", "auth", "unsupported"):
                return result
        return result
    proxy = endpoint(server)
    if server and not proxy:
        return "unsupported"
    conn = http.client.HTTPSConnection(*(proxy or (host, 443)), timeout=timeout,
                                       context=ssl.create_default_context())
    if proxy:
        conn.set_tunnel(host, 443, headers={"Host": host + ":443"})
    try:
        conn.request("HEAD", "/", headers={"Connection": "close"})
        with conn.getresponse() as response:
            return "ok" if response.status != 407 else "auth"
    except (OSError, http.client.HTTPException) as exc:
        if "407" in str(exc):
            return "auth"
        return type(exc).__name__
    finally:
        conn.close()


class Options(c.Structure):
    _fields_ = [("ttl", c.c_ubyte), ("tos", c.c_ubyte), ("flags", c.c_ubyte),
                ("size", c.c_ubyte), ("data", c.c_void_p)]


def echo(ip, payload=32, df=False, timeout=950):
    """Return (IP_STATUS, milliseconds). No locale-dependent ping output."""
    if os.name != "nt":
        raise RuntimeError("ICMP 实测需要 Windows")
    api = c.WinDLL("iphlpapi", use_last_error=True)
    api.IcmpCreateFile.restype = c.c_void_p
    handle = api.IcmpCreateFile()
    if handle in (None, c.c_void_p(-1).value):
        raise c.WinError(c.get_last_error())
    try:
        dest = int.from_bytes(socket.inet_aton(ip), "little")
        buf = c.create_string_buffer(payload + 256)
        opt = Options(64, 0, 2 if df else 0, 0, None)
        n = api.IcmpSendEcho(c.c_void_p(handle), c.c_uint32(dest), b"x" * payload,
                             c.c_ushort(payload), c.byref(opt), buf, len(buf), timeout)
        if not n:
            return c.get_last_error(), None
        status = int.from_bytes(buf[4:8], "little")
        return status, None if status else int.from_bytes(buf[8:12], "little")
    finally:
        api.IcmpCloseHandle(c.c_void_p(handle))


def metrics(samples):
    ok = [x for x in samples if x is not None]
    jitter = [abs(a - b) for a, b in zip(ok, ok[1:])]
    return dict(sent=len(samples), received=len(ok), min_ms=min(ok, default=None),
                max_ms=max(ok, default=None), p95_ms=percentile(ok,95),
                loss_pct=round(100 * (len(samples) - len(ok)) / len(samples), 2),
                avg_ms=round(statistics.mean(ok), 2) if ok else None,
                jitter_ms=round(statistics.mean(jitter), 2) if jitter else None)


def measure(target, count=20):
    ip = socket.gethostbyname(target)
    samples = []
    for _ in range(count):
        samples.append(echo(ip)[1])
        time.sleep(.12)
    return metrics(samples)


def https_sample():
    """Include DNS/TLS and fallback time. Keep per-site attempts separate from ICMP."""
    started = time.monotonic()
    attempts = []
    for host in TLS_HOSTS:
        mark = time.monotonic()
        ok = tls(host=host,timeout=2)=="ok"
        attempts.append(round((time.monotonic()-mark)*1000,1))
        if ok:
            break
    return dict(https=ok,https_ms=round((time.monotonic()-started)*1000,1),https_attempts=attempts)


def https_check():
    return https_sample()["https"]


def path_metrics(ping, net):
    ext = ping.get(TARGET, {})
    other = ping.get(SECONDARY, {})
    virtual = net.get("medium") == "Hotspot/Other"
    local = (net.get("physical") or {}) if virtual else net
    gateway = local.get("gateway")
    gw = ping.get(gateway, {}) if gateway not in (TARGET,SECONDARY) else {}
    return dict(ms=ext.get("avg_ms"), loss=ext.get("loss_pct"), jitter=ext.get("jitter_ms"),
                sent=ext.get("sent",0), received=ext.get("received",0),
                other_ms=other.get("avg_ms"), other_loss=other.get("loss_pct"),
                other_sent=other.get("sent",0), other_received=other.get("received",0),
                gw_ms=gw.get("avg_ms"), gw_loss=gw.get("loss_pct"),
                gw_sent=gw.get("sent",0), gw_received=gw.get("received",0),
                virtual=virtual, physical=local.get("medium"))


def gateway_for(net):
    """Do not attribute a tunnel next hop or a routed probe to the local radio."""
    local = net.get("physical") if net.get("medium") == "Hotspot/Other" else net
    gateway = (local or {}).get("gateway")
    if not gateway or gateway in ("0.0.0.0", TARGET, SECONDARY):
        return None
    if local is not net:
        if os.name != "nt":
            return None
        index = c.c_uint32()
        address = c.c_uint32(int.from_bytes(socket.inet_aton(gateway), "little"))
        if c.windll.iphlpapi.GetBestInterface(address, c.byref(index)) or index.value != local.get("index"):
            return None
    return gateway


def benchmark(net, target=TARGET, count=20):
    hosts = [target]
    if target == TARGET:
        hosts.insert(0, SECONDARY)
    gateway = gateway_for(net)
    if gateway and gateway not in hosts:
        hosts.insert(0, gateway)
    def run(host):
        try:
            return measure(host, count)
        except (OSError, ValueError, RuntimeError):
            return None
    with ThreadPoolExecutor(len(hosts)) as pool:
        return {host:row for host,row in zip(hosts,pool.map(run,hosts)) if row is not None}


def diagnose(results, target=TARGET, gateway=None, https=None):
    main = results.get(target)
    other = results.get(SECONDARY) if target == TARGET else None
    local = results.get(gateway) if gateway else None
    if not main:
        return "主测点没有有效样本"
    if main["loss_pct"] >= 5:
        if other and other["loss_pct"] < 5 and https:
            return "主测点丢包，另一测点与 HTTPS 正常，可能存在单点限速"
        if local and local["received"] and local["loss_pct"] >= 5:
            return "实体网关与外网均有丢包，先检查无线信号或网线"
        if not main["received"] and https:
            return "HTTPS 可达，ICMP 无响应不能判定断网"
        return "外网探测有丢包，建议结合其它目标和应用实际体验复测"
    return "主测点未见明显丢包，若网页慢请检查代理、DNS 与认证"


def pmtu(target, net, send=echo):
    ip = socket.gethostbyname(target)
    low, high = 576, min(int(net.get("mtu") or 1500), 65535)
    best = None
    ceiling = high
    while low <= high:
        mid = (low + high) // 2
        for _ in range(3):
            status, ms = send(ip, mid - 28, True)
            if ms is not None or status == 11009:  # IP_PACKET_TOO_BIG
                break
        if ms is not None:
            best, low = mid, mid + 1
        elif status == 11009:
            high = mid - 1
        else:
            return {"confirmed_min": best, "message": "超时或 ICMP 被过滤，无法确定 PMTU"}
    result = {"max_confirmed": best, "tested_ceiling": ceiling}
    if best and best < ceiling and net.get("index"):
        result["manual_only"] = ("netsh interface ipv4 set subinterface %d mtu=%d store=active"
                                 % (net["index"], best))
    return result


def activity(live=False):
    if live and os.name == "nt":
        os.startfile(os.path.join(os.environ["SystemRoot"], "System32", "resmon.exe"))
    return call("activity")
