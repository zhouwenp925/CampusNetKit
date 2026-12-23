"""Shared evidence rules. ICMP loss alone is not an application outage."""


def shared_slowdown(p):
    """Require degradation on the LAN and on at least one independent external probe."""
    gateway = (p.get("gw_loss") or 0) > 0 or (p.get("gw_ms") or 0) >= 50
    external = any((p.get(k+"loss") or 0) > 0 or (p.get(k+"ms") or 0) >= 100
                   for k in ("","other_"))
    return gateway and external


def usable_for_dns(p):
    """An absent or lossy control measurement cannot establish DNS-specific delay."""
    return (not p.get("virtual") and p.get("status","online") == "online"
            and p.get("gw_loss") == 0 and p.get("gw_ms") is not None and p["gw_ms"] < 50
            and p.get("loss") == 0 and p.get("ms") is not None and p["ms"] < 100
            and p.get("other_loss") == 0 and p.get("other_ms") is not None and p["other_ms"] < 100)


def advice(p):
    if p.get("physical") == "Wi-Fi":
        if p.get("virtual"):
            return "实体 Wi-Fi 网关和外网同时波动 · 先用网线或换位置对照，暂不改 DNS"
        return "Wi-Fi 网关和外网同时波动 · 可换位置、用网线，或停止监测后在高级工具试换热点"
    return "网关与外网同时波动 · 检查网线、路由器和接入网络，暂不改 DNS"


class Evidence:
    """Bounded counters over paired, same-round samples, including complete timeouts."""
    def __init__(self):
        self.paired = self.loss = self.shared = self.triple = self.wifi = 0
        self.dns_bad = self.dns_shared = self.virtual = 0
        self.https_bad = self.https_shared = 0
        self.aps = {}

    def add(self,p):
        if not (p.get("sent") and p.get("gw_sent") and p.get("other_sent")):
            return
        self.paired += 1
        self.virtual += int(bool(p.get("virtual")))
        gateway = (p.get("gw_loss") or 0) > 0
        ap = p.get("ap")
        if isinstance(ap,int) and 1 <= ap <= 256:
            stats = self.aps.setdefault(ap,[0,0])
            stats[0] += 1
            stats[1] += int(gateway)
        if (p.get("loss") or 0) > 0:
            self.loss += 1
            if gateway:
                self.shared += 1
                self.wifi += int(p.get("physical") == "Wi-Fi")
                self.triple += int((p.get("other_loss") or 0) > 0)
        if p.get("https") is False:
            self.https_bad += 1
            self.https_shared += int(gateway)
        if p.get("dns_tested") and (p.get("dns") is None or p["dns"] > 120):
            self.dns_bad += 1
            self.dns_shared += int(gateway)

    def describe(self):
        if not self.paired:
            return []
        lines = ["同轮测到实体网关及两个外网目标共 %d 轮，其中虚拟接口 %d 轮。" %
                 (self.paired,self.virtual)]
        if self.loss:
            lines.append("主测点丢包 %d 轮，其中 %d 轮实体网关也丢包，%d 轮三个测点均丢包。" %
                         (self.loss,self.shared,self.triple))
        if self.https_bad:
            lines.append("HTTPS 未通过 %d 轮，其中 %d 轮网关也有丢包。" %
                         (self.https_bad,self.https_shared))
        if self.dns_bad:
            lines.append("DNS 超时或超过 120 ms 共 %d 轮，其中 %d 轮网关也有丢包。" %
                         (self.dns_bad,self.dns_shared))
        if self.aps:
            lines.append("接入点网关丢包轮数 / 有效轮数（编号仅本次有效）  " + " · ".join(
                "AP%d %d/%d" % (ap,counts[1],counts[0]) for ap,counts in sorted(self.aps.items())))
        if self.loss >= 5 and self.shared >= self.loss*.6:
            lines.append("主测点与网关经常同时丢包。"+(
                "建议在原位置对比网线或同名 Wi-Fi 的其他接入点。" if self.wifi >= self.shared*.6
                else "先对比其他接入网络，检查本机到网关的链路。"))
        lines.append("ICMP 丢包率只表示探测包未收到回复，无法单独证明应用断网或确定故障设备。")
        return lines
