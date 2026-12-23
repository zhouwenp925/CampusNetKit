"""Windows Native Wifi API. No localized netsh parsing."""
from collections import Counter, defaultdict
import ctypes as c
import os
import time
import uuid


class Bss(c.Structure):
    _fields_ = [("length", c.c_uint32), ("ssid", c.c_ubyte * 32),
                ("phy", c.c_uint32), ("mac", c.c_ubyte * 6),
                ("kind", c.c_uint32), ("phy_type", c.c_uint32),
                ("rssi", c.c_int32), ("quality", c.c_uint32),
                ("reg", c.c_ubyte), ("interval", c.c_uint16),
                ("timestamp", c.c_uint64), ("host_time", c.c_uint64),
                ("cap", c.c_uint16), ("khz", c.c_uint32),
                ("rate_count", c.c_uint32), ("rates", c.c_uint16 * 126),
                ("offset", c.c_uint32), ("size", c.c_uint32)]


def channel(mhz):
    if mhz == 2484:
        return "2.4G/14"
    if 2412 <= mhz <= 2472:
        return "2.4G/%d" % ((mhz - 2407) // 5)
    if 5000 <= mhz < 5925:
        return "5G/%d" % ((mhz - 5000) // 5)
    if 5955 <= mhz <= 7115:
        return "6G/%d" % ((mhz - 5950) // 5)
    return "%dMHz" % mhz


def summarize(rows, profile=""):
    aps = {row["bssid"]: row for row in rows}
    names = defaultdict(list)
    for row in aps.values():
        if row["ssid"]:
            names[row["ssid"]].append(row)
    return {"channels": dict(Counter(x["channel"] for x in aps.values())),
            "current_network": names.get(profile, []),
            "multi_ap": {name: len(items) for name, items in names.items() if len(items) > 1},
            "visible": sorted(aps.values(), key=lambda x: -x["dbm"])}


def _association(api, handle, guid):
    """Read the current association without asking Windows to scan nearby channels."""
    class ConnectionPrefix(c.Structure):
        _fields_ = [("state", c.c_uint32), ("mode", c.c_uint32), ("profile", c.c_wchar * 256),
                    ("length", c.c_uint32), ("ssid", c.c_ubyte * 32),
                    ("bss_type", c.c_uint32), ("mac", c.c_ubyte * 6)]
    size, ptr = c.c_uint32(), c.c_void_p()
    # wlan_intf_opcode_current_connection = 7
    if api.WlanQueryInterface(handle, guid, 7, None, c.byref(size), c.byref(ptr), None):
        return "", None
    try:
        if ptr.value and size.value >= c.sizeof(ConnectionPrefix):
            conn = ConnectionPrefix.from_address(ptr.value)
            if conn.state == 1 and 0 < conn.length <= 32:
                mac = bytes(conn.mac)
                return bytes(conn.ssid[:conn.length]).decode("utf-8","replace"), mac if any(mac) else None
        return "", None
    finally:
        api.WlanFreeMemory(ptr)


def scan(net):
    if os.name != "nt":
        raise RuntimeError("无线扫描需要 Windows")
    api = c.WinDLL("wlanapi")
    version, handle, ptr = c.c_uint32(), c.c_void_p(), c.c_void_p()

    def check(code):
        if code == 5:
            raise PermissionError("请允许桌面应用访问位置，再扫描 Wi-Fi")
        if code:
            raise c.WinError(code)

    check(api.WlanOpenHandle(2, None, c.byref(version), c.byref(handle)))
    rows = []
    try:
        check(api.WlanEnumInterfaces(handle, None, c.byref(ptr)))
        try:
            count = c.c_uint32.from_address(ptr.value).value
            # WLAN_INTERFACE_INFO_LIST header, then GUID + WCHAR[256] + DWORD
            ids = [c.string_at(ptr.value + 8 + i * 532, 16) for i in range(count)]
        finally:
            api.WlanFreeMemory(ptr)
        if net.get("medium") == "Wi-Fi" and net.get("guid"):
            ids = [x for x in ids if x == uuid.UUID(net["guid"]).bytes_le]
        if not ids:
            return {"message": "未发现匹配的无线接口"}
        ssid = _association(api, handle, ids[0])[0] if net.get("medium") == "Wi-Fi" else ""
        for guid in ids:
            check(api.WlanScan(handle, guid, None, None, None))
        time.sleep(3)
        for guid in ids:
            check(api.WlanGetNetworkBssList(handle, guid, None, 3, False, None, c.byref(ptr)))
            try:
                total, n = (c.c_uint32 * 2).from_address(ptr.value)
                if n * c.sizeof(Bss) + 8 > total:
                    raise ValueError("WLAN 数据长度异常")
                for entry in (Bss * n).from_address(ptr.value + 8):
                    rows.append(dict(ssid=bytes(entry.ssid[:entry.length]).decode("utf-8", "replace"),
                                     bssid=bytes(entry.mac).hex(":"), dbm=entry.rssi,
                                     privacy=bool(entry.cap & 0x10), infrastructure=entry.kind==1,
                                     channel=channel(entry.khz // 1000)))
            finally:
                api.WlanFreeMemory(ptr)
    finally:
        api.WlanCloseHandle(handle, None)
    return dict(summarize(rows, ssid or net.get("profile")), ssid=ssid)
