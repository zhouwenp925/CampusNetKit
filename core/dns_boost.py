"""Rank working IPv4 DNS resolvers using direct UDP questions."""
import ipaddress
import secrets
import socket
import statistics
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from .tune_bridge import call

CANDIDATES = ["223.5.5.5", "119.29.29.29", "1.1.1.1", "8.8.8.8"]
DOMAINS = ("www.baidu.com", "www.microsoft.com", "www.qq.com")


def skip_name(data, pos):
    while pos < len(data):
        n = data[pos]
        if n & 192 == 192:
            if pos + 1 >= len(data) or ((n & 63) << 8 | data[pos+1]) >= pos:
                break
            return pos + 2
        if n > 63:
            break
        pos += n + 1
        if not n:
            return pos
    raise ValueError("DNS 名称无效")


def valid(data, txn, question):
    if len(data) < 12:
        return False
    tid, flags, qd, an = struct.unpack_from("!4H", data)
    if (tid != txn or flags & 0xFA0F != 0x8000 or qd != 1 or
            not data[12:].lower().startswith(question.lower())):
        return False
    pos = 12 + len(question)
    for _ in range(an):
        pos = skip_name(data, pos)
        typ, cls, ttl, size = struct.unpack_from("!HHIH", data, pos)
        pos += 10
        if pos + size > len(data):
            return False
        if typ == cls == 1 and size == 4:
            ip = ipaddress.IPv4Address(data[pos:pos+4])
            return not (ip.is_unspecified or ip.is_loopback or ip.is_multicast)
        pos += size
    return False


def query(server, domain, timeout=1.5, port=53):
    txn = secrets.randbits(16)
    labels = domain.rstrip(".").encode("idna").split(b".")
    question = b"".join(bytes([len(s)]) + s for s in labels) + b"\0\0\1\0\1"
    packet = struct.pack("!6H", txn, 0x100, 1, 0, 0, 0) + question
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.connect((server, port))
        start = time.perf_counter()
        sock.send(packet)
        reply = sock.recv(4096)
        ms = (time.perf_counter() - start) * 1000
        if valid(reply, txn, question):
            return round(ms, 2)
    raise ValueError("无有效 A 记录")


def rank(net, servers=None, test=query):
    pool = dict.fromkeys(net["dns"] + net["dhcp"] + (servers or CANDIDATES))

    def run(ip):
        times = []
        for domain in DOMAINS:
            try:
                times.append(test(str(ipaddress.IPv4Address(ip)), domain))
            except (OSError, ValueError, struct.error):
                continue
        return dict(server=ip, received=len(times),
                    median_ms=statistics.median(times) if times else None)

    with ThreadPoolExecutor(max_workers=8) as executor:
        return sorted(executor.map(run, pool),
                      key=lambda x: (-x["received"], x["median_ms"] or 0))


def choose(net, results):
    if not results or results[0]["received"] != len(DOMAINS):
        raise ValueError("没有通过全部探测的 DNS，保留原设置")
    return list(dict.fromkeys([results[0]["server"]] + net["dhcp"] + net["dns"]))


def change(net, servers=None):
    return call("dns", admin=True, guid=net["guid"], profile=net["profile"],
                gateway=net["gateway"], auto=servers is None, servers=servers or [])
