"""Default IPv4 route and conservative, redirect-free portal detection."""
import http.client
import os
import webbrowser
from urllib.parse import urljoin, urlsplit

from .tune_bridge import call

CHECKS = (("http://www.msftconnecttest.com/connecttest.txt", 200, b"Microsoft Connect Test"),
          ("http://connectivitycheck.platform.hicloud.com/generate_204", 204, b""))


def active():
    if os.name != "nt":
        return dict(medium="Hotspot/Other", gateway=None, dns=[], dhcp=[], guid="",
                    profile="", index=None, mtu=1500, hotspot=False)
    net = call("network")
    net["network_type"] = "Hotspot/Other" if net["hotspot"] else net["medium"]
    return net


FALLBACK = "http://www.msftconnecttest.com/redirect"


def safe_login_url(url):
    if not url or len(url) > 4096 or "\\" in url or '"' in url or any(ord(c) < 33 for c in url):
        return None
    try:
        u = urlsplit(url)
        if u.scheme in ("http", "https") and u.hostname and u.username is None and u.port != 0:
            return url
    except ValueError:
        pass
    return None


def open_login(url=None):
    if not webbrowser.open(safe_login_url(url) or FALLBACK):
        raise RuntimeError("无法打开默认浏览器，请检查浏览器设置")


def detect(checks=CHECKS, timeout=3):
    """Return status and an in-memory browser destination. Never follow a redirect."""
    suspect = False
    redirect = None
    for url, status, body in checks:
        u = urlsplit(url)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
        try:
            conn.request("GET", u.path, headers={"Cache-Control": "no-cache"})
            with conn.getresponse() as r:
                if r.status in (301, 302, 303, 307, 308, 511):
                    suspect = True
                    dest = r.getheader("Location")
                    if dest and not redirect:
                        redirect = safe_login_url(urljoin(url, dest))
                    continue
                data = r.read(1024)
                if r.status == status and data.strip() == body:
                    return "online", None
                suspect |= r.status == 200 and (b"<html" in data.lower() or b"<form" in data.lower())
        except (OSError, ValueError, http.client.HTTPException):
            continue
        finally:
            conn.close()
    if suspect:
        return "portal", redirect or FALLBACK
    if checks is CHECKS:
        from . import probe
        if probe.https_check():
            return "online", None
    return "offline", None


def connectivity(checks=CHECKS, timeout=3):
    status, _ = detect(checks, timeout)
    return "offline/unknown" if status == "offline" else status
