"""Local-only, bounded session journal. Always sanitize before publishing."""
from collections import deque
from datetime import datetime
import json
import math
from pathlib import Path
import re
import threading
import time
import traceback
import uuid

from . import DATA, atomic, link_quality

ROOT = DATA / "logs"
MAX_COUNT = 30
MAX_BYTES = 20 * 1024 * 1024
_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{10}")
_SECRET = re.compile(r"password|passwd|pwd|passphrase|secret|token|cookie|credential|authorization|bearer|api.?key|"
                     r"user(name)?|account|session.?key|headers?|query|request.?body|proxyserver|"
                     r"密码|账号|口令|凭据|密钥|令牌|认证地址|url|location|redirect|^auth$|^body$|^form$", re.I)
_URL = re.compile(r"(?:\w+://|www\.)[^\s<>]+|[^\s]*\?[^\s]+|[^\s]+@[^\s]+", re.I)
_GUID = re.compile(r"\{?[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\}?", re.I)
_PATH = re.compile(r"[a-z]:[\\/][^\n]+|/(?:home|Users)/[^\n]+", re.I)
_lock = threading.RLock()


def clean_text(value):
    text = str(value)
    if re.search(r"""(?:password|passwd|pwd|passphrase|cookie|bearer|auth(?:orization)?|token|api.?key|secret|"""
                 r"""account|user(?:name)?|credential|口令|密码|账号|密钥|令牌)\b\s*['"]?\s*(?:[:=：]|\s)""",text,re.I):
        return "[敏感内容已隐藏]"
    text = _PATH.sub("[本地路径]", _URL.sub("[地址已隐藏]", text))
    text = _GUID.sub(lambda m: "…" + m[0].strip("{}")[-6:], text)
    return "".join(c for c in text if ord(c) >= 32 or c == "\n")


def sanitize(value):
    if isinstance(value, dict):
        # Driver-defined property names can themselves designate secret fields.
        if any(_SECRET.search(str(value.get(k,""))) for k in ("key","label","name")):
            return {"result":"敏感属性已隐藏"}
        return {clean_text(k): sanitize(v) for k, v in value.items() if not _SECRET.search(str(k))}
    if isinstance(value, (tuple, list)):
        return [sanitize(v) for v in value]
    if value is None or isinstance(value, (int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return clean_text(value)


def percentile(values, p):
    values = sorted(x for x in values if x is not None and math.isfinite(x))
    if not values:
        return None
    return round(values[max(0, math.ceil(len(values)*p/100)-1)], 2)


def history(root=None):
    try:
        result = json.loads((Path(root or ROOT)/"history.json").read_text("utf-8"))
        return [x for x in result if isinstance(x, dict) and _ID.fullmatch(str(x.get("session_id")))]
    except (ValueError, OSError, TypeError):
        return []


def events(session_id, root=None):
    if not _ID.fullmatch(str(session_id)):
        raise ValueError("无效的会话标识")
    path = Path(root or ROOT) / "sessions" / (session_id + ".jsonl")
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line)
                    if isinstance(event, dict) and all(k in event for k in ("category","ts","data","summary_zh","level")):
                        yield event
                except ValueError:
                    continue  # concurrent or interrupted append
    except FileNotFoundError:
        return


def prune(root=None, max_count=None, max_bytes=None, active=None):
    """Remove only our own dated journal files. Keep the first records and recent tail on overflow."""
    root = Path(root or ROOT)
    count = MAX_COUNT if max_count is None else max_count
    budget = MAX_BYTES if max_bytes is None else max_bytes
    with _lock:
        files = [p for p in (root/"sessions").glob("*.jsonl") if _ID.fullmatch(p.stem)]
        files.sort(key=lambda p: (p==active,p.stat().st_mtime_ns), reverse=True)
        keep = set()
        for i, p in enumerate(files):
            if i == 0 and p.stat().st_size > budget:
                # A single weeks-long session must not force a full rewrite per sample.
                raw = p.read_bytes()
                head = raw[:budget//5].rpartition(b"\n")[0]
                tail = raw[-(budget//2):].partition(b"\n")[2] if budget>1 else b""
                tmp = p.with_suffix(".tmp")
                tmp.write_bytes((head+b"\n" if head else b"") + tail)
                tmp.replace(p)
            size = p.stat().st_size
            if i >= count or size > budget:
                p.unlink(missing_ok=True)
            else:
                budget -= size
                keep.add(p.stem)
        return keep


class Journal:
    def __init__(self, root=None, subscribe=None):
        self.root = Path(root or ROOT)
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
        self.file = self.root / "sessions" / (self.id + ".jsonl")
        self.listeners = []
        if subscribe:
            self.subscribe(subscribe)
        self.stream = deque(maxlen=1200)
        self.start = time.monotonic()
        self.index = {"session_id":self.id, "time":datetime.now().isoformat(timespec="seconds"),
                      "network":"待识别", "before":{}, "post":{}, "average":{}, "count":0,
                      "duration":0, "verdict":"正在检测"}
        self.disk_error = False

    def subscribe(self, callback):
        self.listeners.append(callback)
        return lambda: self.listeners.remove(callback)

    def log(self, category, summary, data=None, level="info", **index):
        event = dict(ts=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                     session_id=self.id, category=clean_text(category), level=clean_text(level),
                     summary_zh=clean_text(summary), data=sanitize(data or {}))
        self.stream.append(event)
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:
                continue
        self.index.update(sanitize(index), duration=int(time.monotonic()-self.start))
        try:
            with _lock:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                with self.file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(event, ensure_ascii=False, separators=(",",":"))+"\n")
                rows = [self.index]+[r for r in history(self.root) if r["session_id"] != self.id][:MAX_COUNT-1]
                # Include the index in the on-disk budget. Prefer a live session across clock jumps.
                while len(rows)>1 and len(json.dumps(rows,ensure_ascii=False).encode())>MAX_BYTES//3:
                    rows.pop()
                index_bytes = len(json.dumps(rows,ensure_ascii=False).encode())
                keep = prune(self.root,max_bytes=max(0,MAX_BYTES-index_bytes),active=self.file)
                atomic(self.root/"history.json", [r for r in rows if r["session_id"] in keep])
                self.disk_error = False
        except OSError:
            self.disk_error = True
        return event

    def error(self, summary, exc):
        # Frame names, files and line numbers, never exception arguments, source lines or locals.
        traces = []
        seen = set()
        while exc and id(exc) not in seen:
            seen.add(id(exc))
            frames = traceback.extract_tb(exc.__traceback__)
            traces.append(dict(type=type(exc).__name__, code=getattr(exc,"winerror",None),
                               frames=["%s:%s %s" % (Path(x.filename).name,x.lineno,x.name) for x in frames]))
            exc = exc.__cause__ or exc.__context__
        self.log("error", summary, {"traceback":traces}, "error")


def matches(event, group="全部", keyword=""):
    category = event["category"]
    if group == "优化与自愈" and category not in ("auto_optimize","self_heal","decision_trace","apply_result","restore_result"):
        return False
    if group == "警告异常" and event["level"] not in ("warning","error"):
        return False
    if group == "采样明细" and category not in ("sample","baseline_probe","post_probe","retest"):
        return False
    return not keyword.strip() or keyword.strip().casefold() in json.dumps(event,ensure_ascii=False).casefold()


def line(event, debug=False):
    if debug:
        return json.dumps(event, ensure_ascii=False, indent=2)
    return "[%s] %s" % (event["ts"][11:19], event["summary_zh"])


def fmt(value, unit=""):
    return "—" if value is None else "%g%s" % (round(value, 2), unit)


def protection_text(row):
    label = "自动保护 %s 次" if "overall" in row else "旧版计数 %s 次（可能含复测）"
    return label % row["count"]


def comparison_text(row):
    lines = []
    fields = [("before","本段基准"),("post","本段复测"),("average","本段均值")]
    if "overall" in row:
        fields.append(("overall","全程均值"))
    else:
        fields = [("before","旧版基准"),("post","旧版复测"),("average","旧版分段均值")]
    for key, label in fields:
        point = row.get(key) or {}
        lines.append("%s   %s   抖动 %s   丢包 %s   DNS %s" % (
            label, fmt(point.get("ms")," ms"),fmt(point.get("jitter")," ms"),fmt(point.get("loss"),"%"),fmt(point.get("dns")," ms")))
    return "\n".join(lines)


def build_debug_report(session_id=None, root=None):
    rows = history(root)
    row = next((r for r in rows if session_id is None or r["session_id"] == session_id), None)
    if not row:
        return "暂无可用会话记录。"
    parts = ["# CampusNetKit · 网络诊断", "%s · 末段 %s · %s 秒 · %s" %
             (row["time"], row["network"], row["duration"], protection_text(row)),
             "## 效果对比", comparison_text(row), row["verdict"]]
    verdict_index = len(parts)-1
    total = row.get("overall")
    if total:
        parts += ["## 全程统计（不含基准，可能跨网络）",
                  "%d 段 · %d 轮 · 主测点收到 %d / %d 包 · HTTPS 成功 %d / %d 次" %
                  (row["segment"],total["rounds"],total["received"],total["sent"],
                   total["https_ok"],total["https_tests"]),
                  "实体网关 %s，丢包 %s · 备用测点 %s，丢包 %s" %
                  (fmt(total.get("gw_ms")," ms"),fmt(total.get("gw_loss"),"%"),
                   fmt(total.get("other_ms")," ms"),fmt(total.get("other_loss"),"%"))]
    samples, actions, failures = [], deque(maxlen=30), deque(maxlen=12)
    evidence = link_quality.Evidence()
    https_times, completed = [], deque(maxlen=8)
    start,network,baseline = "", "未知网络", None
    flushes = writes = retries = 0
    ended = False
    for e in events(row["session_id"], root):
        cat = e["category"]
        if cat == "sample":
            p = e["data"]
            evidence.add(p)
            samples.append(p.get("ms"))
            if p.get("https") and p.get("https_ms") is not None:
                https_times.append(p["https_ms"])
                retries += int(len(p.get("https_attempts") or [])>1)
            continue
        data = dict(e["data"])
        if cat in ("session_start","network"):
            network,start,baseline = data.get("network","未知网络"),e["ts"][11:19],None
        elif cat == "baseline_probe":
            baseline = e["summary_zh"].split(" · ",1)[-1]
        elif cat == "post_probe" and baseline and data.get("ping"):
            completed.append("- %s · %s · 基准 %s → %s" % (start,network,baseline,e["summary_zh"]))
        elif cat == "restore_result":
            ended = True
        elif cat == "apply_result" and data.get("changed"):
            writes += 1
        elif cat == "self_heal" and data.get("protected") and "已刷新本机缓存" in e["summary_zh"]:
            flushes += 1
        props = data.pop("properties",[])
        details = json.dumps(data,ensure_ascii=False,separators=(",",":"))
        block = "- %s · %s\n  %s" % (e["ts"][11:19], e["summary_zh"], details)
        for prop in props or []:
            block += "\n  - %s [%s] · %s → %s · %s" % (
                prop.get("label") or "属性",prop.get("key","—"),prop.get("current","—"),
                prop.get("target","—"),prop.get("result",""))
        if cat == "error":
            failures.append(block)
        else:
            actions.append(block)
    if ended and row.get("verdict") == "正在检测":
        parts[verdict_index] = "已停止，最后一段未完成复测，无法判断该段效果。"
    if completed:
        parts += ["## 最近完成的分段对比", *completed]
    if evidence.paired or flushes:
        parts += ["## 卡顿排查（按保留的采样明细）", *evidence.describe()]
        if flushes:
            parts.append("旧版保护计数包含 %d 次 DNS 缓存刷新，不能据此认定连接改善。" % flushes)
        parts.append("明细中记录了 %d 次实际写入设置的操作。" % writes)
    if https_times:
        parts += ["HTTPS 成功请求耗时（含解析、握手，其中 %d / %d 轮重试了备用站点）" % (retries,len(https_times)),
                  " / ".join("P%d %s" % (p,fmt(percentile(https_times,p)," ms")) for p in (50,90,99))]
    parts += ["## 外网延迟分位数（全程周期采样和手动复测，各轮成功包均值）",
              " / ".join("P%d %s" % (p, fmt(percentile(samples,p)," ms")) for p in (50,90,99)),
              "## 最近决策与操作", *actions, "## 异常", *(list(failures) or ["未记录异常"])]
    return "\n\n".join(parts)


def record_experiment(action, op, result):
    """Keep administrative events separate from active sampling and its history index."""
    def safe(value):
        if action == "cc":
            return value if value in ("CTCP", "CUBIC", "DCTCP", "NEWRENO", "DEFAULT", "NONE") else None
        if isinstance(value, dict):
            return {k: v for k, v in value.items()
                    if k in ("present", "dscp", "priority") and isinstance(v, (bool, int))}
        return None

    data = result or {}
    event = sanitize(dict(time=datetime.now().isoformat(timespec="seconds"), action=action, op=op,
                          before=safe(data.get("before")), after=safe(data.get("after")),
                          result=data.get("result", "failed") if result else "failed"))
    try:
        from .launcher import exclusive
        with _lock, exclusive(ROOT / "experiments.lock"):
            path = ROOT / "experiments.jsonl"
            if path.exists() and path.stat().st_size > 256 * 1024:
                path.replace(path.with_suffix(".previous.jsonl"))
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        if result:
            result["message"] += "（本地日志写入失败）"
