"""Lightweight native link data. No PowerShell process in the steady sampling loop."""
import ctypes as c
import os
import socket
import struct
import time
import uuid

from . import wifi_scan

D, Q, B = c.c_uint32, c.c_uint64, c.c_ubyte


class InterfaceRow(c.Structure):
    # MIB_IF_ROW2 from netioapi.h. Counters begin with InOctets, OutOctets at index 9.
    _fields_ = [("luid", Q), ("index", D), ("guid", B*16), ("alias", c.c_uint16*257),
                ("description", c.c_uint16*257), ("addr_len", D), ("addresses", B*64),
                ("mtu", D), ("type", D), ("tunnel", D), ("media", D), ("physical", D),
                ("access", D), ("direction", D), ("flags", B), ("oper", D), ("admin", D),
                ("connected", D), ("network", B*16), ("connection", D), ("send_speed", Q),
                ("receive_speed", Q), ("counters", Q*18)]


def routes():
    if os.name != "nt":
        return None
    fn = c.windll.iphlpapi.GetIpForwardTable
    length = D()
    fn(None,c.byref(length),False)
    buf = c.create_string_buffer(length.value+2048)
    length.value = len(buf)
    if fn(buf,c.byref(length),False):
        return None
    rows = []
    for i in range(struct.unpack_from("<I",buf)[0]):
        fields = struct.unpack_from("<14I",buf,4+i*56)
        if fields[0] or fields[1] or fields[5] == 2:
            continue
        rows.append((fields[9],fields[4],socket.inet_ntoa(struct.pack("<I",fields[3]))))
    return sorted(rows)


def route():
    rows = routes()
    return rows[0][1:] if rows else None


def underlay_key(net):
    """Detect changes below a stable VPN without issuing PowerShell every tick."""
    if net.get("medium") != "Hotspot/Other":
        return None
    return tuple((index,hop) for _,index,hop in (routes() or []) if index != net.get("index"))


def _radio(guid):
    api = c.WinDLL("wlanapi")
    handle, version = c.c_void_p(), D()
    if api.WlanOpenHandle(2,None,c.byref(version),c.byref(handle)):
        return {}
    try:
        raw = uuid.UUID(guid).bytes_le
        ssid,mac = wifi_scan._association(api,handle,raw)
        result = {"ssid":ssid,"mac":mac}
        size, ptr = D(), c.c_void_p()
        if not api.WlanQueryInterface(handle,raw,0x10000102,None,c.byref(size),c.byref(ptr),None):
            try:
                if ptr.value and size.value == 4:
                    value = c.c_int32.from_address(ptr.value).value
                    if -127 <= value < 0:
                        result["dbm"] = value
            finally:
                api.WlanFreeMemory(ptr)
        return result
    finally:
        api.WlanCloseHandle(handle,None)


def _dns(guid):
    import winreg
    key = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces" + "\\" + guid
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,key) as k:
        for name in ("NameServer","DhcpNameServer"):
            try:
                text = winreg.QueryValueEx(k,name)[0]
                if text:
                    return [ip for ip in text.replace(","," ").split() if ":" not in ip]
            except FileNotFoundError:
                continue
    return []


class LinkMeter:
    def __init__(self):
        self.last = None
        self.physical = None
        self.ap_ids = {}

    def read(self, net):
        if os.name != "nt" or not net.get("index"):
            return {}
        underlay = net.get("physical")
        if net.get("medium") == "Hotspot/Other" and underlay:
            if self.physical is None:
                self.physical = LinkMeter()
            point = self.physical.read(underlay)
            # DNS and control actions must always use the actual default interface.
            point.pop("dns_servers", None)
            point["physical_medium"] = underlay["medium"]
            point["physical_alias"] = underlay.get("alias")
            return point
        row = InterfaceRow(index=net["index"])
        if c.windll.iphlpapi.GetIfEntry2(c.byref(row)):
            return {}
        guid = "{%s}" % uuid.UUID(bytes_le=bytes(row.guid))
        if guid.strip("{}") != net["guid"].lower().strip("{}"):
            return {"changed":True}
        now = time.monotonic()
        rx,tx = row.counters[0],row.counters[9]
        point = {"link":round(row.receive_speed/1e6,1) if 0 < row.receive_speed < 10**15 else None,
                 "network_id":bytes(row.network).hex()}
        if self.last and self.last[0] == guid:
            _,previous,old_rx,old_tx = self.last
            if now-previous > .1 and rx>=old_rx and tx>=old_tx:
                point.update(down=round((rx-old_rx)/1024/(now-previous),2),
                             up=round((tx-old_tx)/1024/(now-previous),2))
        self.last = (guid,now,rx,tx)
        try:
            point["dns_servers"] = _dns(guid)
        except OSError:
            pass
        try:
            if net["medium"] == "Wi-Fi":
                radio = _radio(guid)
                mac = radio.pop("mac",None)
                if mac:
                    # The journal gets a session-local ordinal, never a hardware address.
                    ids = self.ap_ids
                    if mac in ids or len(ids)<256:
                        point["ap"] = ids.setdefault(mac,len(ids)+1)
                point.update(radio)
        except (OSError,ValueError):
            pass
        return point
