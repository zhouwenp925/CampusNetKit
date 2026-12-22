"""Request a Wi-Fi BSSID and compare gateway performance across access points.

Windows exposes a per-BSSID connect through the Native Wifi API
(WLAN_CONNECTION_PARAMETERS.pDesiredBssidList). netsh cannot do this.
The driver can ignore the requested association.
"""
import ctypes as c
from collections import Counter
import os
import time
import uuid

from . import probe, wifi_scan

MAX_BSSIDS = 8


class Dot11Ssid(c.Structure):
    _fields_ = [("uSSIDLength", c.c_uint32), ("ucSSID", c.c_ubyte * 32)]


class BssidList(c.Structure):
    """DOT11_BSSID_LIST: NDIS_OBJECT_HEADER + 2 ULONG + UCHAR[][6]."""
    _fields_ = [("Type", c.c_ubyte), ("Revision", c.c_ubyte), ("Size", c.c_ushort),
                ("uNumOfEntries", c.c_uint32), ("uTotalNumOfEntries", c.c_uint32),
                ("BSSIDs", (c.c_ubyte * 6) * MAX_BSSIDS)]


class ConnectionParameters(c.Structure):
    _fields_ = [("wlanConnectionMode", c.c_int), ("strProfile", c.c_wchar_p),
                ("pDot11Ssid", c.POINTER(Dot11Ssid)),
                ("pDesiredBssidList", c.POINTER(BssidList)),
                ("dot11BssType", c.c_int), ("dwFlags", c.c_uint32)]


class AssociationAttributes(c.Structure):
    _fields_ = [("dot11Ssid", Dot11Ssid), ("dot11BssType", c.c_int),
                ("dot11Bssid", c.c_ubyte * 6), ("dot11PhyType", c.c_int),
                ("uDot11PhyIndex", c.c_uint32), ("wlanSignalQuality", c.c_uint32),
                ("ulRxRate", c.c_uint32), ("ulTxRate", c.c_uint32)]


class ConnectionAttributes(c.Structure):
    _fields_ = [("wlanInterfaceState", c.c_int), ("wlanConnectionMode", c.c_int),
                ("strProfileName", c.c_wchar * 256),
                ("wlanAssociationAttributes", AssociationAttributes)]


def parse_bssid(text):
    raw = bytes.fromhex(text.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError("BSSID 应为 aa:bb:cc:dd:ee:ff")
    return raw


class Wlan:
    """Thin Native Wifi wrapper bound to one interface."""

    def __init__(self, guid_hint=None):
        if os.name != "nt":
            raise RuntimeError("锁定 AP 需要 Windows")
        self.api = c.WinDLL("wlanapi", use_last_error=True)
        self.api.WlanOpenHandle.argtypes = [c.c_uint32, c.c_void_p,
                                            c.POINTER(c.c_uint32), c.POINTER(c.c_void_p)]
        self.api.WlanOpenHandle.restype = c.c_uint32
        self.api.WlanCloseHandle.argtypes = [c.c_void_p, c.c_void_p]
        self.api.WlanCloseHandle.restype = c.c_uint32
        self.api.WlanEnumInterfaces.argtypes = [c.c_void_p, c.c_void_p, c.POINTER(c.c_void_p)]
        self.api.WlanEnumInterfaces.restype = c.c_uint32
        self.api.WlanQueryInterface.argtypes = [c.c_void_p, c.c_void_p, c.c_int, c.c_void_p,
                                                c.POINTER(c.c_uint32), c.POINTER(c.c_void_p),
                                                c.c_void_p]
        self.api.WlanQueryInterface.restype = c.c_uint32
        self.api.WlanConnect.argtypes = [c.c_void_p, c.c_void_p,
                                         c.POINTER(ConnectionParameters), c.c_void_p]
        self.api.WlanConnect.restype = c.c_uint32
        self.api.WlanFreeMemory.argtypes = [c.c_void_p]
        version, self.handle = c.c_uint32(), c.c_void_p()
        code = self.api.WlanOpenHandle(2, None, c.byref(version), c.byref(self.handle))
        if code:
            raise c.WinError(code)
        try:
            self.guid = self._pick_guid(guid_hint)
        except Exception:
            self.close()
            raise

    def close(self):
        if self.handle:
            self.api.WlanCloseHandle(self.handle, None)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _pick_guid(self, hint):
        ptr = c.c_void_p()
        code = self.api.WlanEnumInterfaces(self.handle, None, c.byref(ptr))
        if code:
            raise c.WinError(code)
        try:
            count = c.c_uint32.from_address(ptr.value).value
            ids = [c.string_at(ptr.value + 8 + i * 532, 16) for i in range(count)]
        finally:
            self.api.WlanFreeMemory(ptr)
        if hint:
            try:
                wanted = uuid.UUID(hint).bytes_le
                if wanted in ids:
                    return wanted
            except ValueError:
                pass
            raise RuntimeError("当前无线接口已变化")
        if not ids:
            raise RuntimeError("未发现无线接口")
        return ids[0]

    def current(self):
        size, ptr = c.c_uint32(), c.c_void_p()
        buf = c.create_string_buffer(self.guid, 16)
        # wlan_intf_opcode_current_connection = 7
        code = self.api.WlanQueryInterface(self.handle, buf, 7, None,
                                           c.byref(size), c.byref(ptr), None)
        if code == 5023:  # ERROR_INVALID_STATE: 未连接
            return dict(state=0, profile="", ssid="", bssid="", signal=0, rx=0, tx=0)
        if code:
            raise c.WinError(code)
        try:
            a = c.cast(ptr, c.POINTER(ConnectionAttributes)).contents
            assoc = a.wlanAssociationAttributes
            ssid = bytes(assoc.dot11Ssid.ucSSID[:assoc.dot11Ssid.uSSIDLength]).decode("utf-8", "replace")
            return dict(state=a.wlanInterfaceState, profile=a.strProfileName, ssid=ssid,
                        bssid=bytes(assoc.dot11Bssid).hex(":"), signal=assoc.wlanSignalQuality,
                        rx=assoc.ulRxRate, tx=assoc.ulTxRate)
        finally:
            self.api.WlanFreeMemory(ptr)

    def connect(self, profile, ssid, bssid=None, mode=0):
        """Connect using a profile (mode 0), discovery (2/3) or temporary profile (1)."""
        ssid_raw = ssid.encode("utf-8")[:32]
        dot11 = Dot11Ssid()
        dot11.uSSIDLength = len(ssid_raw)
        for i, b in enumerate(ssid_raw):
            dot11.ucSSID[i] = b
        blist = None
        if bssid:
            bssids = [bssid] if isinstance(bssid, str) else list(bssid)
            if not 1 <= len(bssids) <= MAX_BSSIDS:
                raise ValueError("BSSID 数量应为 1..%d" % MAX_BSSIDS)
            blist = BssidList()
            blist.Type = 0x80                      # NDIS_OBJECT_TYPE_DEFAULT
            blist.Revision = 1                     # DOT11_BSSID_LIST_REVISION_1
            blist.Size = (12 + 6 * len(bssids) + 3) & ~3
            blist.uNumOfEntries = len(bssids)
            blist.uTotalNumOfEntries = len(bssids)
            for i, b in enumerate(bssids):
                mac = parse_bssid(b) if isinstance(b, str) else bytes(b)
                for j in range(6):
                    blist.BSSIDs[i][j] = mac[j]
        params = ConnectionParameters(mode, profile if mode == 0 else None,
                                      c.pointer(dot11),
                                      c.pointer(blist) if blist is not None else None,
                                      1, 0)             # dot11_BSS_type_infrastructure
        buf = c.create_string_buffer(self.guid, 16)
        code = self.api.WlanConnect(self.handle, buf, c.byref(params), None)
        if code:
            raise c.WinError(code)
        return True

    def wait(self, bssid=None, timeout=8.0):
        """Poll until associated; returns current() or None on timeout."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                cur = self.current()
            except OSError:
                cur = None
            if cur and cur["state"] == 1 and (not bssid or cur["bssid"].lower() == bssid.lower()):
                return cur
            time.sleep(0.3)
        return None


def candidates(net, min_dbm=-78):
    """Visible BSSIDs of the connected SSID, ranked by signal and co-channel load."""
    report = wifi_scan.scan(net)
    ssid = report.get("ssid") or net.get("profile")
    rows = [r for r in report.get("visible", []) if r.get("ssid") == ssid and r.get("dbm", -99) >= min_dbm]
    counts = Counter(r["channel"] for r in rows)
    for r in rows:
        co = counts[r["channel"]] - 1
        r["cochannel"] = co
        r["score"] = round(r["dbm"] - 4 * co, 1)
    rows.sort(key=lambda r: (-r["score"], -r["dbm"]))
    return ssid, rows


def _rank_cost(result):
    return (result["p95_ms"] or 999) + 8 * (result["loss_pct"] or 0) + max(0, -65 - result["dbm"]) * 1.5


def bench(net, profile, ssid, rows, count=8, log=print):
    """Connect to each candidate in turn, ping the gateway, keep the best."""
    gateway = net.get("gateway") or probe.TARGET
    results = []
    with Wlan(net.get("guid")) as wlan:
        origin = wlan.current()
        for row in rows:
            log("测试 %s  信道 %s  %d dBm …" % (row["bssid"], row["channel"], row["dbm"]))
            item = dict(row)
            try:
                wlan.connect(profile, ssid, row["bssid"])
                cur = wlan.wait(row["bssid"], timeout=8)
            except OSError as exc:
                cur, item["error"] = None, str(exc)
            if not cur:
                item.update(ok=False, avg_ms=None, p95_ms=None, loss_pct=100.0)
                item["error"] = item.get("error") or "关联超时"
            else:
                time.sleep(0.6)
                stats = probe.measure(gateway, count)
                item.update(ok=True, avg_ms=stats["avg_ms"], p95_ms=stats["p95_ms"],
                            loss_pct=stats["loss_pct"], signal=cur["signal"],
                            rx=cur["rx"], tx=cur["tx"])
            results.append(item)
            log("  -> 平均 %s ms · 丢包 %s%% · p95 %s ms" % (item.get("avg_ms"),
                                                           item.get("loss_pct"), item.get("p95_ms")))
        good = [r for r in results if r.get("ok")]
        best = min(good, key=_rank_cost) if good else None
        if best:
            log("锁定最佳 AP：%s（信道 %s，%s dBm）" % (best["bssid"], best["channel"], best["dbm"]))
            try:
                wlan.connect(profile, ssid, best["bssid"])
                wlan.wait(best["bssid"], timeout=8)
            except OSError as exc:
                log("锁定失败：%s；恢复原 AP" % exc)
                if origin and origin.get("bssid"):
                    try:
                        wlan.connect(origin["profile"] or profile, ssid, origin["bssid"])
                    except OSError:
                        pass
        elif origin and origin.get("bssid"):
            try:
                wlan.connect(origin["profile"] or profile, ssid, origin["bssid"])
            except OSError:
                pass
    return {"ssid": ssid, "profile": profile, "gateway": gateway, "results": results,
            "best": best["bssid"] if best else None}


def auto_guard(interval=20, bad_loss=17.0, bad_avg=80.0, min_dbm=-78,
               cooldown=180, cycles=None, log=print):
    """Watch the gateway and re-pin to the best AP when the current one goes bad."""
    from . import net_env
    last_switch, streak, n = 0.0, 0, 0
    while cycles is None or n < cycles:
        n += 1
        try:
            net = net_env.active()
            if net.get("medium") != "Wi-Fi":
                log("当前不是 Wi-Fi，暂停 AP 守护")
            else:
                with Wlan(net.get("guid")) as wlan:
                    cur = wlan.current()
                stats = probe.measure(net["gateway"], 6)
                bad = stats["loss_pct"] >= bad_loss or (stats["avg_ms"] or 0) >= bad_avg
                log("%s  %s  gw=%s ms loss=%s%% %s" % (
                    time.strftime("%H:%M:%S"), cur["bssid"], stats["avg_ms"], stats["loss_pct"],
                    "劣化" if bad else "ok"))
                streak = streak + 1 if bad else 0
                if streak >= 2 and time.time() - last_switch >= cooldown:
                    last_switch = time.time()
                    streak = 0
                    log("网关连续劣化，扫描并挑选最佳 AP …")
                    ssid, rows = candidates(net, min_dbm)
                    if len(rows) > 1:
                        report = bench(net, cur.get("profile") or net.get("profile"), ssid, rows, log=log)
                        log("本轮结果：%s" % report.get("best"))
                    else:
                        log("没有其它可见 AP，保持当前连接")
        except Exception as exc:  # keep guarding after transient failures
            log("本轮失败：%s" % exc)
        if cycles is None or n < cycles:
            end = time.monotonic() + interval
            while time.monotonic() < end:
                time.sleep(min(1.0, max(0.0, end - time.monotonic())))


def calm_others():
    """Keep the connected profile. The bridge rechecks it under the change lock."""
    from . import tune_bridge
    return tune_bridge.call("calm", op="apply")


def restore_calm():
    """Restore only the saved profiles of the original adapter."""
    from . import tune_bridge
    return tune_bridge.call("calm", op="restore")
