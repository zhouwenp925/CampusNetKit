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


def benchmark(net, target=TARGET, count=20):
    hosts = [target]
    if net.get("gateway") not in (None, "", "0.0.0.0", target):
        hosts.insert(0, net["gateway"])
    with ThreadPoolExecutor(2) as pool:
        return dict(zip(hosts, pool.map(lambda h: measure(h, count), hosts)))


def diagnose(results):
    first, last = list(results.values())[0], list(results.values())[-1]
    if not last["received"]:
        return "目标无 ICMP 响应，可能限流或过滤，结合网页直连结果判断"
    if len(results) > 1 and first["received"] and first["loss_pct"] >= 5 and last["loss_pct"] >= 5:
        return "网关与外部均丢包，先检查信道、信号或网线"
    if last["loss_pct"] >= 5:
        return "外部丢包，换目标复测并检查出口拥塞与后台流量"
    return "外部未见明显丢包，若网页慢请检查代理、DNS 与认证"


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
