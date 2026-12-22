"""CampusNetKit shared local storage and direct transport."""
import json
import os
from pathlib import Path
import tempfile
import urllib.request
from urllib.parse import urlsplit

from .runtime_paths import get_app_dir, get_data_dir

ROOT = get_app_dir()
DATA = get_data_dir()


class DownloadRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urlsplit(newurl).scheme
        if scheme not in ("http", "https") or (req.type == "https" and scheme != "https"):
            fp.close()
            raise ValueError("拒绝不安全的下载重定向")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), DownloadRedirect)


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     dir=str(path.parent)) as f:
        tmp = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)
