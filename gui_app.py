"""CampusNetKit desktop. All Tcl/Tk calls stay on the main thread."""
from collections import deque
import time
import ctypes
from core import continuous_boost as continuous, telemetry, live_link
from core.telemetry import fmt
from core import runtime_paths
from core.version import APP_VERSION
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from core import ROOT, DATA, fetcher, launcher, net_env, portal_guard, probe, smart_boost as smart
from core import tune_bridge, wifi_scan, wifi_pin, wifi_trial

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    tk = None

BG, WHITE, INK, MUTED = "#f1f5fb", "#ffffff", "#142b4f", "#596f8d"
BLUE, PALE, EDGE = "#215dec", "#eaf1ff", "#dce5f1"
GREEN, AMBER, RED = "#087e60", "#ad5707", "#bd3540"
STATES = {"online": ("已联网", GREEN), "portal": ("需要登录", AMBER),
          "offline": ("连接中断", RED), "checking": ("检测中", BLUE)}
HISTORY = {"smart": "智能加速", "game": "游戏设置", "dns": "网页解析", "tune": "网络调优",
           "fuse": "代理保护", "proxy": "代理清理", "links": "桌面快捷方式", "rollback": "恢复前备份"}


def account_name():
    buffer = ctypes.create_unicode_buffer(512)
    size = ctypes.c_ulong(len(buffer))
    if not ctypes.windll.secur32.GetUserNameExW(2,buffer,ctypes.byref(size)):
        raise ctypes.WinError()
    return buffer.value


def enable_dpi():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()


def friendly(exc):
    msg = str(exc)
    if isinstance(exc,wifi_trial.TrialError):
        return msg
    if "部分 Wi-Fi 未能恢复" in msg or "无法确认当前 Wi-Fi" in msg:
        return msg.split(" (PS line")[0]
    if isinstance(exc, FileExistsError):
        return "目标文件已存在，请换个文件名或保存目录。"
    if isinstance(exc, InterruptedError):
        return "已暂停。再次开始时会尝试续传。"
    if isinstance(exc, PermissionError) or "权限" in msg or "拒绝访问" in msg:
        return "请检查文件夹写入权限和 Windows 授权。无线扫描还需要允许位置访问。"
    if isinstance(exc, FileNotFoundError):
        return "找不到文件或目录，请确认工具包已完整解压。"
    if isinstance(exc, BlockingIOError) or getattr(exc, "winerror", None) == 32:
        return "另一个操作还在进行，请稍后重试。"
    for key, advice in (("无活动", smart.OFFLINE), ("取消", "操作已取消，设置未更改。"),
                        ("已变化", "网络或设置发生变化，请刷新后重试。"),
                        ("恢复失败项", "应用设置时遇到问题。请检查网络，必要时从备份恢复。"),
                        ("SHA-256", "文件校验未通过，请核对下载来源。"),
                        ("快照", "无法读取备份，请使用原电脑和原 Windows 账户。"),
                        ("浏览器", "无法打开默认浏览器，请检查系统设置。")):
        if key in msg:
            return advice
    return "未能完成操作，请检查网络连接和系统权限后重试。"


class Desktop:
    def __init__(self, root, standalone=False, autostart=True):
        self.root, self.standalone = root, standalone
        root.withdraw()
        root.title("CampusNetKit  ·  网络助手")
        root.configure(bg=BG)
        self.scale = min(root.winfo_fpixels("1i") / 96, (root.winfo_screenheight()-112) / 762,
                         (root.winfo_screenwidth()-30) / 852)
        self.events = queue.Queue()
        self.busy = False
        self.engine = self.viewer = None
        self.stream = deque(maxlen=1200)
        self.anim = 0
        self.drawer_open = self.exit_after = False
        self.packet = {}
        self.admin = continuous.is_admin()
        self.opening = False
        self.closing = False
        self.notice = self.tools = self.downloader = None
        self.downloading = False
        self.updating = False
        self.update_view = None
        self.guard_running = self.external = self.guard_paused = False
        self.guard_cancel = None
        self.guard_on = tk.BooleanVar(root, True)
        self.dns_on = tk.BooleanVar(root, True)
        self.brief = None
        self.url = None
        self.state = "checking"
        self.session = smart.SESSION.exists()
        self.generation = 0
        self.reminder = portal_guard.PortalGuard(lambda url: self.emit("portal", url))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Cnk.Horizontal.TProgressbar", background=BLUE, troughcolor=PALE,
                        lightcolor=BLUE, darkcolor=BLUE, bordercolor=PALE, thickness=self.p(5))
        root.protocol("WM_DELETE_WINDOW", self.close)
        if not standalone:
            self.build()
            self.position(root, 852, 762)
            root.resizable(False, False)
            root.deiconify()
        root.after(45, self.drain)
        if autostart:
            self.start_guard()
            if not standalone:
                self.refresh()

    def p(self, value):
        return round(value * self.scale)

    def font(self, size, bold=False):
        return ("Microsoft YaHei UI", -self.p(size), "bold" if bold else "normal")

    def position(self, window, w, h):
        w, h = self.p(w), self.p(h)
        x, y = (window.winfo_screenwidth()-w)//2, (window.winfo_screenheight()-h)//2
        window.geometry("%dx%d+%d+%d" % (w, h, x, max(0, y-16)))

    def place(self, widget, x, y, w, h):
        widget.place(x=self.p(x), y=self.p(y), width=self.p(w), height=self.p(h))
        return widget

    def label(self, parent, text, size=14, color=INK, bold=False, **kw):
        return tk.Label(parent, text=text, fg=color, bg=parent["bg"], anchor=kw.pop("anchor", "w"),
                        font=self.font(size, bold), bd=0, padx=0, pady=0, **kw)

    def rounded(self, c, x, y, w, h, r, fill, edge=None):
        xy = [x+r,y, x+w-r,y, x+w,y, x+w,y+r, x+w,y+h-r, x+w,y+h,
              x+w-r,y+h, x+r,y+h, x,y+h, x,y+h-r, x,y+r, x,y]
        c.create_polygon(*map(self.p, xy), smooth=True, splinesteps=24,
                         outline=edge or fill, fill=fill, width=1)

    def icon(self, c, name, cx, cy, color=BLUE, scale=1):
        def coords(values):
            return [self.p((cx if i % 2 == 0 else cy) + v * scale) for i, v in enumerate(values)]

        def line(*xy):
            c.create_line(*coords(xy), fill=color, width=max(1, self.p(1.9*scale)),
                          capstyle="round", joinstyle="round")

        def dot(x, y, r):
            c.create_oval(*coords((x-r,y-r,x+r,y+r)), fill=color, outline="")

        def arc(box, start, extent):
            c.create_arc(*coords(box), start=start, extent=extent, outline=color,
                         style="arc", width=max(1, self.p(1.9*scale)))

        if name == "bolt":
            c.create_polygon(*coords((2,-11,-8,2,-1,2,-3,11,8,-3,1,-3)), fill=color)
        elif name in ("restore", "refresh"):
            arc((-8,-8,8,8), 140 if name == "refresh" else 158, 301)
            if name == "restore":
                line(-9,-9,-9,-3,-3,-3)
            else:
                line(8,-8,8,-2,2,-2)
        elif name == "download":
            line(0,-9,0,3)
            line(-5,-2,0,3,5,-2)
            line(-9,3,-9,8,9,8,9,3)
        elif name == "tools":
            for y,x in ((-6,4),(0,-4),(6,2)):
                line(-9,y,x-3,y)
                line(x+3,y,9,y)
                c.create_oval(*coords((x-2,y-2,x+2,y+2)), outline=color, width=max(1,self.p(1.7)))
        elif name == "signal":
            for i, height in enumerate((5,9,14,19)):
                x = -9 + i*5
                self.rounded(c, cx+x*scale, cy+(9-height)*scale, 2.8*scale, height*scale, 1.3*scale, color)
        elif name == "globe":
            for r in (9,4):
                c.create_oval(*coords((-r,-9,r,9)), outline=color, width=self.p(1.6))
            line(-9,0,9,0)
        elif name == "shield":
            line(0,-10,8,-7,8,0,6,5,0,10,-6,5,-8,0,-8,-7,0,-10)
            line(-3,0,-1,2,4,-3)
        elif name == "logo":
            line(-10,4,-3,-3,3,2,10,-6)
            for x,y in ((-10,4),(-3,-3),(3,2),(10,-6)):
                dot(x,y,2.35)

    def canvas(self, parent, x, y, w, h):
        return self.place(tk.Canvas(parent, bg=parent["bg"], bd=0, highlightthickness=0), x, y, w, h)

    def card(self, x, y, w, h):
        bg = self.canvas(self.root, x, y, w, h)
        self.rounded(bg, 1, 1, w-2, h-2, 20, WHITE, EDGE)
        return self.place(tk.Frame(self.root, bg=WHITE), x+8, y+8, w-16, h-16)

    def button(self, parent, x, y, w, h, text, fn, icon=None, mode="lite", size=14):
        c = self.canvas(parent, x, y, w, h)
        c.configure(takefocus=1, cursor="hand2")
        c.hover = False
        c.caption, c.symbol, c.mode, c.enabled = text, icon, mode, True

        def draw():
            c.delete("all")
            bg, hot, fg = {"main": (BLUE,"#134acd",WHITE), "lite": (PALE,"#dce8ff",BLUE),
                           "plain": (WHITE,"#f7faff",INK), "warning": ("#fff0d9","#ffe5be",AMBER),
                           "restore": ("#eaf1ff","#dbe8ff",BLUE)}[c.mode]
            if not c.enabled:
                bg = hot = "#e7edf6"
                fg = MUTED
            focused = c.focus_get() == c
            border = BLUE if focused else (EDGE if c.mode == "plain" else None)
            self.rounded(c, 1, 1, w-2, h-2, min(h/2, 15), hot if c.hover else bg, border)
            t = c.create_text(self.p(w/2 + (15 if c.symbol else 0)), self.p(h/2),
                              text=c.caption, font=self.font(size, True), fill=fg)
            if c.symbol:
                left = c.bbox(t)[0] / self.scale
                self.icon(c, c.symbol, left-17, h/2, fg if c.mode != "plain" else BLUE, 1.16 if size>18 else .9)
            c.configure(cursor="hand2" if c.enabled else "arrow")

        def hover(event):
            c.hover = event.type == tk.EventType.Enter
            draw()

        c.draw = draw
        for event in ("<Enter>", "<Leave>"):
            c.bind(event, hover)
        for event in ("<FocusIn>", "<FocusOut>"):
            c.bind(event, lambda e: draw())
        for event in ("<ButtonRelease-1>", "<Return>", "<space>"):
            c.bind(event, lambda e: fn() if c.enabled else None)
        draw()
        return c

    def build(self):
        r = self.root
        brand = self.canvas(r,24,15,38,38)
        self.rounded(brand,1,1,36,36,11,BLUE)
        self.icon(brand,"logo",19,19,WHITE,1.04)
        self.place(self.label(r,"CampusNetKit",22,INK,True),73,14,190,40)
        self.guard_label = self.place(self.label(r,"正在启动保护",12,MUTED),247,11,120,22)
        self.place(self.label(r,"v"+APP_VERSION,12,MUTED),247,33,118,19)
        self.button(r,368,14,107,39,"检查更新",self.open_update,mode="lite",size=13)
        r.title("CampusNetKit  v"+APP_VERSION+"  ·  网络助手")
        self.button(r,483,14,130,39,"防断流下载",self.download_window,"download","plain")
        self.button(r,621,14,105,39,"高级工具",self.tools_window,"tools","plain")
        self.button(r,734,14,94,39,"刷新",self.refresh,"refresh","plain")
        info = self.card(22,65,808,105)
        self.name = self.place(self.label(info,"正在识别网络",17,INK,True),15,1,359,33)
        self.signal = self.place(self.label(info,"",13,MUTED,anchor="e"),376,2,290,32)
        self.state_label = self.place(self.label(info,"检测中",14,BLUE,True,anchor="e"),670,1,105,33)
        self.login_btn = self.button(info,642,0,136,36,"打开登录页",self.login,"globe","warning")
        self.login_btn.place_forget()
        self.place(tk.Frame(info,bg=EDGE),15,40,760,1)
        self.pulse = self.place(self.label(info,"",15,BLUE,True),15,42,758,27)
        self.path_note = self.place(self.label(info,"",12,MUTED),15,69,758,19)
        self.update_pulse({})

        panel = self.card(22,181,808,100)
        self.checks = []
        for n,(var,title,fn) in enumerate(((self.dns_on,"自动优选 DNS",None),
                                           (self.guard_on,"掉线与代理保护",self.switch_guard))):
            chk = tk.Checkbutton(panel,text=title,variable=var,command=fn,font=self.font(13),
                                 anchor="w",bg=WHITE,activebackground=WHITE,fg=INK,bd=0)
            self.checks.append(self.place(chk,10,7+n*32,158,29))
        self.primary = self.button(panel,185,4,414,50,"开启持续加速",self.perform,"bolt","main",20)
        self.badge = self.label(panel,"",15,GREEN,True,anchor="center")
        self.badge.configure(bg="#e3f9ef")
        self.permission = self.place(self.label(panel,"",13,GREEN,True,anchor="center"),620,3,157,26)
        self.elevate_btn = self.button(panel,620,32,157,39,"提权自动修复",self.elevate,"shield","lite",13)
        self.summary = self.place(self.label(panel,"",13,MUTED,anchor="center"),158,57,458,24)
        self.bar = ttk.Progressbar(panel,style="Cnk.Horizontal.TProgressbar",maximum=100)
        self.summary.config(text="已有加密备份，可点「恢复设置」" if self.session else "同条件复测 · 自动模式不会重启网卡")

        card = self.card(22,292,808,146)
        self.columns = []
        for i,title in enumerate(("本段基准","当前实时","本段均值")):
            x = 18+261*i
            if i:
                self.place(tk.Frame(card,bg=EDGE),x-17,6,1,79)
            self.place(self.label(card,title,14,MUTED,True),x,1,144,21)
            change = self.place(self.label(card,"",13,MUTED,True,anchor="e"),x+132,1,90,21)
            latency = self.place(self.label(card,"—",24,BLUE if i==1 else INK,True),x,22,234,36)
            details = self.place(self.label(card,"抖动 —   丢包 —   DNS —",12,MUTED),x,59,236,23)
            self.columns.append((latency,details,change))
        self.place(tk.Frame(card,bg=EDGE),15,89,760,1)
        self.detail = self.place(self.label(card,"开启后自动对比。延迟、丢包和 DNS 耗时越低越好。",14,INK,True),
                                 15,96,766,30)

        graph = self.card(22,449,808,204)
        self.place(self.label(graph,"外网延迟趋势",16,INK,True),15,1,165,26)
        for i,(label,color) in enumerate((("┄ 基准",MUTED),("━ 实时",BLUE),("● 保护",GREEN),("● 丢包 / 断网",RED))):
            self.place(self.label(graph,label,13,color,True),417+i*87,1,110,25)
        self.plot = self.canvas(graph,12,32,767,151)
        self.drawer = tk.Text(graph,wrap="none",height=4,bg="#f3f7fc",fg=INK,relief="flat",bd=0,
                              font=self.font(13),padx=self.p(10),pady=self.p(5),state="disabled")
        self.drawer.tag_configure("warning",foreground=AMBER)
        self.drawer.tag_configure("error",foreground=RED)
        self.drawer.tag_configure("repair",foreground=GREEN)
        self.drawer.configure(state="normal")
        self.drawer.insert("end","点击「开启持续加速」后，检测结果和自动保护记录会在这里更新。")
        self.drawer.configure(state="disabled")
        self.draw_chart()
        self.extra = self.place(self.label(r,"保持窗口运行即可持续检测，最小化后也能工作。",13,MUTED,anchor="center"),15,656,820,29)
        self.stop_btn = self.button(r,22,693,132,49,"停止监测",self.stop_monitor,mode="warning")
        self.restore_btn = self.button(r,162,693,136,49,"恢复设置",self.restore,"restore","plain")
        self.recheck = self.button(r,306,693,163,49,"复测 20 包",self.retest,"refresh","plain")
        self.expand = self.button(r,477,693,162,49,"展开实时日志",self.toggle_drawer,mode="plain")
        self.button(r,647,693,183,49,"日志与历史对比",self.open_logs,mode="main",size=15)
        self.sync_primary()
        self.heartbeat()

    def sync_primary(self):
        self.session = smart.SESSION.exists()
        active = self.engine is not None
        self.primary.enabled = not self.busy and not active
        self.stop_btn.enabled = active and not self.busy
        self.restore_btn.enabled = self.session and not active and not self.busy
        self.recheck.enabled = not self.busy and (not active or self.engine.state==continuous.ACTIVE)
        self.elevate_btn.enabled = not self.admin and not self.busy
        self.permission.configure(text="管理员 · 自动修复" if self.admin else "普通权限 · 基础保护",
                                  fg=GREEN if self.admin else MUTED)
        if self.admin:
            self.elevate_btn.place_forget()
            self.place(self.permission,615,18,164,37)
        for b in self.primary,self.recheck,self.stop_btn,self.restore_btn,self.elevate_btn:
            b.draw()
        for chk in self.checks:
            chk.configure(state="disabled" if active or self.busy else "normal")
        if active:
            self.primary.place_forget()
            self.place(self.badge,170,4,444,47)
        else:
            self.elevate_btn.mode = "lite"
            self.elevate_btn.draw()
            self.badge.place_forget()
            self.place(self.primary,185,4,414,50)

    def heartbeat(self):
        e = self.engine
        if e and e.state==continuous.ACTIVE and not self.busy:
            seconds = int(time.monotonic()-e.journal.start)
            self.badge.configure(text="●  持续监测中  ·  %02d 分 %02d 秒  ·  自动保护 %d 次" %
                                 (seconds//60,seconds%60,e.count),
                                 bg="#e2f8ee" if seconds%2 else "#d7f5e7",fg=GREEN)
        self.root.after(900,self.heartbeat)

    def show_state(self, state, url=None):
        self.state,self.url = state,url
        if state != "portal":
            self.dismiss()
        if self.standalone:
            return
        title,color = STATES[state]
        self.state_label.configure(text="●  "+title,fg=color)
        if state == "portal":
            self.place(self.login_btn,642,0,136,36)
            self.signal.configure(text="")
        else:
            self.login_btn.place_forget()

    def update_pulse(self,p):
        self.path_note.configure(text=continuous.path_summary(p) if p else "")
        self.pulse.configure(text="%s     |     ↑ %s    ↓ %s KiB/s" % (
            continuous.describe(p).replace(" · ","     |     "),fmt(p.get("up")),fmt(p.get("down"))))
        if self.state!="portal":
            self.signal.configure(text="%s   %s" % (fmt(p.get("dbm")," dBm") if p.get("dbm") else "",
                                                     fmt(p.get("link")," Mbps") if p.get("link") else ""))

    def dashboard(self, data):
        old = self.packet.get("series",[])
        self.packet = data
        self.name.config(text=data["network"]+"   ·   "+data["label"])
        self.sync_primary()
        self.update_pulse(data["current"])
        for i,key in enumerate(("before","current","average")):
            p = data[key]
            ms,info,diff = self.columns[i]
            ms.config(text=fmt(p.get("ms")," ms"))
            info.config(text="抖动 %s   丢包 %s   DNS %s" % (
                fmt(p.get("jitter"),"ms"),fmt(p.get("loss"),"%"),fmt(p.get("dns"),"ms")))
            rate = continuous.delta(data["before"].get("ms"),p.get("ms"))
            if i:
                diff.configure(text="" if rate is None else ("%+.1f%%" % rate),
                               fg=MUTED if not rate else GREEN if rate<0 else RED)
        self.detail.configure(text=data["verdict"],fg=INK)
        self.extra.configure(text="本段复测 %s   ｜   全程 %d 段 · %s   ｜   近 5 分钟 %s" % (
            fmt(data["post"].get("ms")," ms"),data["segment"],continuous.describe(data["overall"]),
            fmt(data["recent"].get("ms")," ms")))
        self.elevate_btn.mode = "warning" if data["pending"] else "lite"
        self.elevate_btn.draw()
        if data["disk_error"]:
            self.summary.config(text="无法保存到磁盘，仍可在线查看本次实时日志",fg=AMBER)
        elif data["pending"]:
            self.summary.config(text="发现可修复项，提权后可自动应用",fg=AMBER)
        elif self.engine:
            self.summary.config(fg=MUTED,text=data.get("note") or ("已按需应用调整，持续检查变化"
                if data["changed"] else "当前未修改参数，已开启持续动态守护与对比"))
        self.bar.place_forget()
        self.anim += 1
        self.draw_chart(7 if old and len(data["series"])>1 else 0,self.anim)

    def draw_chart(self, frame=0, token=None):
        if token is not None and token != self.anim:
            return
        c = self.plot
        c.delete("all")
        h,w = (38 if self.drawer_open else 118),697
        rows = self.packet.get("series",[])
        base = self.packet.get("before",{}).get("ms")
        top,baseline,pts = continuous.chart_points(rows,base,w,h)
        if not rows:
            top = 100
        def line(x,y,u,v,color,width=1,**kw):
            c.create_line(self.p(x),self.p(y),self.p(u),self.p(v),fill=color,width=self.p(width),**kw)
        def text(x,y,value,anchor="w",color=MUTED):
            c.create_text(self.p(x),self.p(y),text=value,anchor=anchor,font=self.font(12),fill=color)
        for i in ([0,1] if self.drawer_open else [0,.5,1]):
            y = 10+h*i
            text(49,y,"%g"%round(top*(1-i),1),"e")
            line(58,y,755,y,"#e7eef7")
        if baseline is not None:
            line(58,10+baseline,755,10+baseline,"#92a2b9",1.6,dash=(5,4))
        prev = None
        for (x,y),p in zip(pts,rows):
            x = 58+x+frame*w/49/8
            py = 10+(y if y is not None else h)
            if p["mark"]:
                line(x,10,x,10+h,GREEN,1.5)
            if prev and y is not None:
                line(*prev,x,py,BLUE,2.4,capstyle="round")
            prev = (x,py) if y is not None else None
            warn = p["status"]!="online" or (p.get("loss") or 0)>0
            color = RED if warn else GREEN if p["mark"] else BLUE
            r = 3.8 if warn or p["mark"] or p is rows[-1] else 2.1
            if warn or p["mark"] or y is not None:
                c.create_oval(self.p(x-r),self.p(py-r),self.p(x+r),self.p(py+r),outline="",fill=color)
        if not rows:
            text(401,10+h/2,"开启持续加速后，这里将显示最近 50 轮实测走势","center")
        if not self.drawer_open:
            text(57,142,"毫秒   ·   最近 %d / 50 轮" % len(rows))
            text(755,142,"现在","e")
        if frame:
            self.root.after(24,lambda:self.draw_chart(frame-1,token))

    def toggle_drawer(self):
        self.drawer_open = not self.drawer_open
        if self.drawer_open:
            self.place(self.plot,12,32,767,57)
            self.place(self.drawer,12,94,768,91)
            self.drawer.see("end")
        else:
            self.drawer.place_forget()
            self.place(self.plot,12,32,767,151)
        self.expand.caption = "收起实时日志" if self.drawer_open else "展开实时日志"
        self.expand.draw()
        self.draw_chart()

    def log_event(self,event):
        self.stream.append(event)
        w = self.drawer
        w.configure(state="normal")
        tag = "repair" if event["data"].get("protected") else event["level"]
        w.insert("end",telemetry.line(event)+"\n",tag)
        if int(w.index("end-1c").split(".")[0])>250:
            w.delete("1.0","2.0")
        w.see("end")
        w.configure(state="disabled")
        if self.viewer and self.viewer.win.winfo_exists():
            self.viewer.append(event)

    def open_update(self):
        from core.update_view import UpdateWindow
        if self.update_view and self.update_view.win.winfo_exists():
            self.update_view.win.deiconify()
            self.update_view.win.lift()
        else:
            self.update_view = UpdateWindow(self)

    def open_logs(self):
        from core.log_viewer import LogViewer
        if self.viewer and self.viewer.win.winfo_exists():
            self.viewer.win.lift()
        else:
            self.viewer = LogViewer(self)

    def post(self, fn, *args):
        self.events.put((fn, args))

    def drain(self):
        try:
            for _ in range(100):
                fn, args = self.events.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        finally:
            if not self.closing:
                self.root.after(45, self.drain)

    def async_task(self, job, done, fail=None, durable=False):
        def work():
            try:
                self.post(done, job())
            except Exception as exc:
                self.post(fail or self.error, friendly(exc))
        threading.Thread(target=work, daemon=not durable).start()

    def error(self, text):
        messagebox.showwarning("网络助手", text, parent=self.root)

    def refresh(self, preserve=False, full=False):
        if self.engine:
            return self.retest()
        if self.busy or self.opening:
            return
        self.opening = True
        self.generation += 1
        tag = self.generation
        self.show_state("checking")
        if full:
            self.summary.config(text="正在单独复测 20 包…",fg=BLUE)
        def job():
            info = smart.inspect_network_brief(full=full,dns_enabled=False)
            return info,live_link.LinkMeter().read(info["net"])

        def done(value):
            if tag != self.generation:
                return
            self.opening = False
            if isinstance(value,str):
                self.show_state("offline")
                self.name.config(text="暂时无法识别网络")
                self.summary.config(text=value,fg=AMBER)
                return
            info,radio = value
            self.show_state(info["status"],info["url"])
            self.name.config(text=(radio.get("ssid") or info["net"].get("profile") or
                                   info["net"].get("alias") or "当前网络")+"  ·  "+info["label"])
            p = continuous.point(info["ping"],info["net"],(smart.current_dns(info) or {}).get("median_ms"),
                                 radio,info["status"],**continuous.web_result(info))
            self.update_pulse(p)
            if not preserve and full:
                self.summary.configure(text="本次 20 包 · "+continuous.describe(p),fg=INK)
            elif not preserve and info["status"]!="online":
                self.summary.configure(text="开启后会在连接恢复时自动建立基准",fg=AMBER)
        self.async_task(job,done,done)

    def perform(self):
        if self.busy or self.engine or self.updating or self.closing:
            return
        if self.opening:
            self.summary.config(text="等待当前检测完成，再建立独立基准…",fg=BLUE)
            self.root.after(250,self.perform)
            return
        self.generation += 1
        self.opening = False
        self.packet = {}
        self.anim += 1
        self.draw_chart()
        self.stream.clear()
        self.drawer.configure(state="normal")
        self.drawer.delete("1.0","end")
        self.drawer.configure(state="disabled")
        if self.viewer and self.viewer.win.winfo_exists():
            self.viewer.reset()
        for row in self.columns:
            for widget in row:
                widget.configure(text="—")
        self.detail.config(text="正在建立本次比较基准，请稍候。",fg=INK)
        self.extra.configure(text="")
        self.badge.configure(text="正在开启持续加速…",fg=BLUE,bg=PALE)
        if self.guard_on.get() and not self.external:
            self.guard_label.config(text="●  掉线保护已开启",fg=GREEN)
        self.engine = continuous.ContinuousBoost(lambda k,v:self.post(self.on_watch,k,v),
                                                dns_enabled=self.dns_on.get(),guard=self.guard_on.get())
        self.sync_primary()
        self.engine.start()

    def retest(self):
        if self.engine:
            if self.engine.state==continuous.ACTIVE and not self.busy:
                self.engine.retest()
                self.summary.config(text="正在复测 20 包，保留原始基准",fg=BLUE)
        else:
            self.refresh(full=True)

    def on_watch(self, event, value):
        if event=="log":
            self.log_event(value)
            if value["category"]=="error":
                self.detail.config(text=value["summary_zh"],fg=RED)
        elif event=="progress":
            n,msg = value
            if n<100:
                self.place(self.bar,178,52,424,4)
                self.bar["value"] = n
            else:
                self.bar.place_forget()
            if not self.busy and n<100:
                self.summary.config(text=msg,fg=BLUE if n<100 else MUTED)
        elif event=="state":
            self.sync_primary()
            if value==continuous.RESTORING:
                self.badge.config(text="正在核对恢复记录…",fg=AMBER)
        elif event=="connection":
            self.show_state(*value)
        elif event=="portal":
            self.show_notice(value)
        elif event=="dashboard":
            self.dashboard(value)
        elif event=="finished":
            self.pause_guard()
            failed = self.engine.failed
            self.engine = None
            self.busy = False
            self.bar.place_forget()
            self.sync_primary()
            self.summary.config(text=value,fg=RED if failed else INK)
            if self.exit_after and not failed:
                self.close()
            elif failed:
                self.exit_after = False
                self.error(value)

    def stop_monitor(self):
        if self.busy or self.updating or not self.engine:
            return
        self.busy = True
        self.sync_primary()
        self.badge.config(text="等待本轮采样结束…",fg=AMBER)
        self.summary.config(text="仅停止监测，保留设置和恢复记录",fg=AMBER)
        self.pause_guard()
        self.engine.stop(restore=False)

    def pause_guard(self):
        # Do not let the desktop keeper resume as soon as the session releases its lock.
        if not self.external and self.guard_on.get():
            self.guard_paused = True
            if self.guard_cancel:
                self.guard_cancel.set()
            self.dismiss()
            self.guard_label.config(text="保护已暂停",fg=MUTED)

    def restore(self):
        if self.busy or self.updating or self.engine or not smart.SESSION.exists():
            return
        if not messagebox.askokcancel("恢复自动调整的设置？",
                "将恢复首次自动调整前的设置。旧版记录若包含驱动参数，恢复时可能重启网卡并短暂断网。"
                "单独的网卡调优需在高级工具中恢复。",parent=self.root):
            return
        self.busy = True
        self.sync_primary()
        self.summary.config(text="正在核对加密备份…",fg=AMBER)

        def job():
            with launcher.exclusive(continuous.LEASE):
                return smart.run_smart_restore()["title"]
        def done(text):
            self.busy = False
            self.sync_primary()
            self.summary.config(text=text,fg=AMBER if self.session else INK)
            self.refresh(True)
        self.async_task(job,done,done,durable=True)

    def elevate(self):
        if self.admin or self.busy or self.updating or os.name!="nt":
            return
        if self.downloading:
            return self.error("提权会重新打开主窗口，请先暂停下载。")
        exe,*args = runtime_paths.build_self_command("--watch",account_name())
        if not self.guard_on.get():
            args.append("--no-guard")
        if not self.dns_on.get():
            args.append("--no-dns")
        previous = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
        try:
            if runtime_paths.is_frozen():
                os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            result = ctypes.windll.shell32.ShellExecuteW(None,"runas",exe,
                                                          subprocess.list2cmdline(args),str(ROOT),1)
        finally:
            if previous is None:
                os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT",None)
            else:
                os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = previous
        if result<=32:
            self.summary.config(text="未完成提权，继续使用普通权限",fg=MUTED)
            return
        if self.engine:
            self.exit_after = self.busy = True
            self.sync_primary()
            self.engine.stop(restore=False)
        else:
            self.close()

    def accept_handoff(self):
        if not self.admin:
            self.error("未取得管理员权限，保留普通权限。")
            return
        self.dns_on.set("--no-dns" not in sys.argv)
        self.guard_on.set("--no-guard" not in sys.argv)
        self.summary.config(text="正在等待普通权限会话交接…")
        self.busy = True
        self.sync_primary()
        deadline = time.monotonic()+100
        def wait():
            if continuous.LEASE.exists() and time.monotonic()<deadline:
                self.root.after(300,wait)
                return
            self.busy = False
            if self.guard_on.get():
                self.start_guard()
            else:
                self.guard_label.config(text="保护未开启",fg=MUTED)
            self.perform()
        wait()

    def login(self):
        url = self.url
        self.dismiss()
        self.async_task(lambda: net_env.open_login(url), lambda _: None)

    def dismiss(self):
        if self.notice is not None:
            self.notice.destroy()
            self.notice = None

    def show_notice(self, url):
        self.url = url
        if self.notice:
            self.notice.lift()
            return
        win = self.notice = tk.Toplevel(self.root, bg=WHITE)
        win.title("CampusNetKit  ·  登录提醒")
        win.attributes("-topmost", True)
        self.position(win, 446, 193)
        win.resizable(False, False)
        self.place(self.label(win, portal_guard.REMINDER, 18, AMBER, True), 23, 20, 410, 34)
        self.place(self.label(win, "请在默认浏览器中确认学校或热点的登录地址。", 14, MUTED),
                   23, 62, 410, 26)

        def later():
            self.reminder.later()
            self.dismiss()

        self.button(win, 23, 111, 239, 53, "立即打开登录页", self.login, "globe", "main", 16)
        self.button(win, 274, 111, 148, 53, "稍后提醒", later, mode="plain", size=15)
        win.protocol("WM_DELETE_WINDOW", later)
        win.lift()

    def emit(self, event, value):
        self.post(self.on_guard, event, value)

    def on_guard(self, event, value):
        if self.engine or self.guard_paused or not self.guard_on.get():
            return
        if event == "portal":
            self.show_notice(value)
        elif event == "protected":
            messagebox.showinfo("代理保护", value, parent=self.root)
        elif event == "started" and not self.standalone:
            self.guard_label.config(text="●  掉线保护已开启", fg=GREEN)
        elif event == "state" and not self.busy:
            state, url = value
            previous = self.state
            if self.standalone or not self.opening:
                self.show_state(state, url)
                if not self.standalone and state == "online" and previous in ("portal","offline"):
                    self.refresh()

    def start_guard(self):
        self.guard_paused = False
        if self.guard_running:
            return
        cancel = self.guard_cancel = threading.Event()
        self.guard_running = True
        self.external = False

        def finish(value):
            self.guard_running = False
            if self.standalone:
                self.close()
                return
            if self.guard_paused:
                return
            if cancel.is_set() and self.guard_on.get():
                self.start_guard()
                return
            if not cancel.is_set() and (DATA/"keeper.pid").exists():
                self.external = True
                self.guard_label.config(text="●  独立守护正在运行", fg=GREEN)
                self.root.after(1500, self.watch_external)
                return
            self.guard_on.set(False)
            self.guard_label.config(text="保护未开启", fg=MUTED)
            self.dismiss()

        self.async_task(lambda: portal_guard.run(interval=30, notify=self.emit, cancel=cancel,
                                                guard=self.reminder), finish, finish, durable=True)

    def watch_external(self):
        if not self.external:
            return
        if not (DATA/"keeper.pid").exists():
            self.external = False
            self.guard_on.set(False)
            self.guard_label.config(text="保护未开启", fg=MUTED)
        else:
            self.root.after(1500, self.watch_external)

    def switch_guard(self):
        if self.guard_on.get():
            self.guard_label.config(text="正在启动保护", fg=BLUE)
            self.start_guard()
        else:
            self.dismiss()
            self.guard_label.config(text="保护未开启", fg=MUTED)
            if self.external:
                self.external = False
                self.async_task(launcher.stop, lambda _: None, durable=True)
            elif self.guard_cancel:
                self.guard_cancel.set()

    def close(self):
        if self.busy or self.downloading or self.updating:
            self.error("请等待当前操作完成，或先暂停正在进行的下载。")
            return
        if self.engine:
            self.exit_after = True
            self.stop_monitor()
            return
        self.closing = True
        if self.guard_cancel:
            self.guard_cancel.set()
        self.root.destroy()

    def window(self, title, w, h):
        win = tk.Toplevel(self.root, bg=WHITE)
        win.title("CampusNetKit  ·  " + title)
        self.position(win,w,h)
        win.resizable(False,False)
        self.place(self.label(win,title,21,INK,True),24,17,w-48,38)
        return win

    def download_window(self):
        if self.downloader and self.downloader.winfo_exists():
            self.downloader.deiconify()
            self.downloader.lift()
            return
        win = self.downloader = self.window("大文件防断流下载", 580, 402)
        self.place(self.label(win,"文件直链",14,MUTED),25,67,500,24)
        self.place(self.label(win,"保存到",14,MUTED),25,149,500,24)

        def field(x,y,w):
            entry = tk.Entry(win, font=self.font(14), bg=BG, fg=INK, relief="flat", highlightthickness=1,
                             highlightbackground=EDGE, highlightcolor=BLUE)
            return self.place(entry,x,y,w,40)

        address, destination = field(25,96,530), field(25,178,419)
        home = Path.home() / "Downloads"
        destination.insert(0, str(home if home.is_dir() else ROOT))
        address.focus_set()

        def browse():
            path = filedialog.askdirectory(parent=win, mustexist=True)
            if path:
                destination.delete(0,"end")
                destination.insert(0,path)

        choose = self.button(win,451,178,104,40,"选目录",browse)
        bar = self.place(ttk.Progressbar(win, style="Cnk.Horizontal.TProgressbar"),26,248,528,8)
        status = self.place(self.label(win,"支持断点续传的文件，暂停后可用同一链接和目录继续。",13,MUTED,
                                      wraplength=self.p(525),justify="left"),25,268,530,44)
        cancel = threading.Event()

        def progress(have,total,speed):
            if total:
                bar.stop()
                bar.configure(mode="determinate",value=100*have/total)
            desc = ("%.1f%%  ·  " % (100*have/total)) if total else ""
            status.config(text=desc+"已下载 %.2f MB   ·   %.2f MB/s" % (have/1048576, speed/1048576))

        def finish(result):
            self.downloading = False
            bar.stop()
            if isinstance(result,dict):
                bar.configure(mode="determinate", value=100)
                status.config(text="已保存到 " + result["path"], fg=GREEN)
            else:
                status.config(text=result, fg=AMBER)
            start.caption = "开始 / 继续下载"
            start.enabled = choose.enabled = True
            start.draw()
            choose.draw()
            for entry in (address,destination):
                entry.config(state="normal")

        def go():
            if self.downloading:
                cancel.set()
                start.caption, start.enabled = "正在暂停…", False
                start.draw()
                return
            url = address.get().strip()
            parent = Path(destination.get().strip())
            if not url.startswith(("https://","http://")):
                status.config(text="请先粘贴以 http:// 或 https:// 开头的文件直链。",fg=RED)
                return
            cancel.clear()
            self.downloading = True
            start.caption = "暂停下载"
            choose.enabled = False
            start.draw()
            choose.draw()
            for entry in (address,destination):
                entry.config(state="disabled")
            status.config(text="正在连接并检查续传进度…",fg=MUTED)
            bar.configure(mode="indeterminate")
            bar.start(18)

            def job():
                if not parent.is_dir():
                    raise FileNotFoundError()
                return fetcher.fetch(url, parent/fetcher.download_name(url), quiet=True, cancel=cancel,
                                     progress=lambda *args:self.post(progress,*args))

            self.async_task(job,finish,finish,durable=True)

        start = self.button(win,25,327,530,51,"开始 / 继续下载",go,"download","main",16)
        win.protocol("WM_DELETE_WINDOW", lambda: win.withdraw() if self.downloading else win.destroy())

    def tools_window(self):
        if self.tools and self.tools.winfo_exists():
            self.tools.lift()
            return
        win = self.tools = self.window("高级工具", 616, 645)
        self.place(self.label(win,"按需单独使用。游戏模式可能增加弱网丢包和重传。",14,MUTED),25,56,560,28)
        output = self.place(tk.Text(win, font=self.font(14), wrap="word", bg=BG, fg=INK,
                                    relief="flat", padx=self.p(14), pady=self.p(12), spacing3=self.p(6)),
                            25,322,566,140)
        self.place(self.label(win,"历史快照",16,INK,True),25,477,325,32)
        picker = self.place(ttk.Combobox(win, state="readonly", font=self.font(14)),25,518,376,39)
        self.place(self.label(win,"恢复指定快照只涉及该次记录的设置。撤销智能加速请优先使用主界面的恢复按钮。",
                               13,MUTED,wraplength=self.p(550),justify="left"),25,572,563,55)
        actions = []
        records = []

        def write(text):
            output.configure(state="normal")
            output.delete("1.0","end")
            output.insert("1.0",text)
            output.configure(state="disabled")

        def history():
            records[:] = tune_bridge.snapshots()
            values = []
            for name in records:
                t = name.split("-")
                values.append("%s-%s-%s   %s:%s:%s   %s" % (
                    t[0][:4],t[0][4:6],t[0][6:],t[1][:2],t[1][2:4],t[1][4:],HISTORY[t[-1]]))
            picker.configure(values=values or ["还没有历史快照"])
            picker.current(0)
            actions[0].caption = "关闭游戏模式" if smart.GAME.exists() else "开启游戏模式"
            actions[0].draw()
            actions[5].caption = "恢复网卡驱动设置" if smart.DRIVER.exists() else "一次性网卡调优"
            actions[5].draw()
            trial_button.caption = "恢复原接入点" if wifi_trial.SESSION.exists() else "Wi-Fi 试换接入点"
            trial_button.draw()

        def task(job, write_settings=False, refresh_after=True):
            if self.busy:
                return self.error("请先等待当前操作完成。")
            if write_settings and self.engine:
                return self.error("请先停止持续加速，再修改其他设置。")
            if write_settings:
                self.busy = True
                self.sync_primary()
            write("正在处理，请稍候…")
            for btn in actions:
                btn.enabled = False
                btn.draw()

            def done(result):
                if job is wifi_trial.prepare and isinstance(result,dict):
                    if win.winfo_exists() and messagebox.askokcancel(
                            "确认试换这个接入点？",wifi_trial.prompt(result),default="cancel",parent=win):
                        write("正在测量原连接，确有波动才试换并复测。请保持窗口开启。")
                        self.async_task(lambda: wifi_trial.run(result),done,done,durable=True)
                        return
                    result = "已取消，未切换连接。"
                if write_settings:
                    self.busy = False
                    self.sync_primary()
                    if refresh_after:
                        self.refresh()
                if win.winfo_exists():
                    write(result)
                    for btn in actions:
                        btn.enabled = True
                        btn.draw()
                    history()

            self.async_task(job,done,done,durable=write_settings)

        def trial():
            if self.engine or self.opening:
                return write("请先停止监测，等待当前检测完成后再试。")
            if wifi_trial.SESSION.exists():
                if messagebox.askokcancel("恢复原 Wi-Fi 接入点？",
                        "可能短暂断网。原接入点需要仍在覆盖范围内，恢复后会核对实际连接。",
                        parent=win,default="cancel"):
                    task(wifi_trial.restore,True)
            elif messagebox.askokcancel("查找同名接入点？",
                    "主动扫描可能短暂增加延迟。扫描后会列出候选点，须再次确认才会试换。",
                    parent=win):
                task(wifi_trial.prepare,True,refresh_after=False)

        def driver():
            if self.engine:
                return self.error("请先停止监测。")
            restore = smart.DRIVER.exists()
            prompt = ("恢复之前单独调整的网卡驱动参数。" if restore else
                      "按稳定预设单独调整当前实体网卡驱动，可能影响频段偏好、漫游或节能。退出后仍保留，可在此恢复。")
            if messagebox.askokcancel("确认允许重启网卡？", prompt+
                    "\n应用与恢复均可能短暂断网。请先结束通话、游戏及远程连接。",parent=win):
                def change():
                    with launcher.exclusive(continuous.LEASE):
                        return smart.toggle_driver(restore)
                task(change,True)

        def game():
            if smart.GAME.exists() or messagebox.askyesno(
                    "开启游戏低延迟模式？", "此选项尝试减少小包等待，在高丢包网络可能增加重传，"
                    "降低吞吐或增大延迟。只影响部分 TCP 应用。确定开启吗？", parent=win):
                task(smart.toggle_game,True)

        def calm(restore):
            if not restore and not messagebox.askokcancel(
                    "防自动跳网", "仅 Wi-Fi 可用。将当前网卡其他自动连接的网络改为手动。"
                    "离开当前网络后可能需要手动连接。可在此恢复。", parent=win):
                return
            job = wifi_pin.restore_calm if restore else wifi_pin.calm_others
            task(lambda: job()["message"], True)

        def request_scan():
            if self.engine or self.opening:
                return write("主动扫描会干扰测速。请先停止监测并等待检测完成。")
            task(scan, True, refresh_after=False)

        def scan():
            try:
                net = net_env.active()
            except RuntimeError:
                net = {}
            data = wifi_scan.scan(net)
            lines = ["同名热点  " + "、".join("%s × %d" % pair for pair in data.get("multi_ap",{}).items())
                     if data.get("multi_ap") else "未发现多处同名热点"]
            lines.append("信号越接近 0 越强。以下按信号从强到弱排列。")
            for row in data.get("visible", []):
                lines.append("%s    %s    %s dBm" % (row["ssid"] or "隐藏热点",row["channel"],row["dbm"]))
            return data.get("message") or "\n".join(lines)

        def activity():
            data = probe.activity(live=True)
            lines = ["请在资源监视器「网络」页按总字节数排序。连接数不能代表实际网速。",
                     "传递优化服务" + ("正在运行" if data.get("DoSvc")=="Running" else "未运行或无法读取")]
            lines.extend("%s    下载 %g KB/s    上传 %g KB/s" %
                         (x["adapter"],x["downKiBs"],x["upKiBs"]) for x in data["adapters"])
            lines.extend("%s    %s 个连接" % (x["process"] or "未知进程", x["connections"]) for x in data["tcp"])
            return "\n".join(lines)

        def mtu():
            data = probe.pmtu(probe.TARGET, net_env.active())
            return ("实测可通过的最大数据包为 %s 字节。未修改系统设置。" % data["max_confirmed"]
                    if data.get("max_confirmed") else "目标没有完整响应，暂时无法确定路径上限。")

        def shortcut():
            return "已在桌面创建一键网络加速入口。" if launcher.links().get("changed") else "桌面已有同名快捷方式。"

        def restore():
            idx = picker.current()
            if idx < 0 or idx >= len(records):
                return
            name = records[idx]
            if messagebox.askyesno("恢复指定设置？", "将恢复所选操作之前的设置，可能短暂断网。\n"+
                                   picker.get(),parent=win):
                def recover():
                    tune_bridge.rollback(name)
                    return "已恢复所选快照中的设置。"
                task(recover,True)

        for i,(caption,fn) in enumerate((("游戏模式",game),("无线信道与热点",request_scan),
                                         ("后台占网排查",lambda:task(activity)),("路径 MTU 探测",lambda:task(mtu)),
                                         ("创建桌面快捷方式",lambda:task(shortcut,True)),
                                         ("一次性网卡调优",driver))):
            actions.append(self.button(win,24+i%3*192,96+i//3*55,184,45,caption,fn))
        card = self.place(tk.Frame(win, bg=BG), 24, 207, 568, 59)
        self.place(self.label(card, "防自动跳网", 15, INK, True), 12, 3, 168, 28)
        self.place(self.label(card, "仅 Wi-Fi 可开启", 12, MUTED), 12, 30, 168, 23)
        actions.append(self.button(card, 192, 7, 146, 44, "一键开启", lambda: calm(False)))
        actions.append(self.button(card, 346, 7, 214, 44, "恢复其它 Wi-Fi 自动连接", lambda: calm(True)))
        trial_button = self.button(win,24,272,195,41,"Wi-Fi 试换接入点",trial)
        actions.append(trial_button)
        self.place(self.label(win,"仅试换一个可信同名热点，可能短暂断网。",13,MUTED),230,274,360,37)
        win.protocol("WM_DELETE_WINDOW",lambda: self.error("请先等待操作完成。") if self.busy else win.destroy())
        actions.append(self.button(win,414,472,176,36,"刷新历史快照",history,mode="plain"))
        actions.append(self.button(win,412,516,180,43,"恢复所选快照",restore,mode="plain"))
        history()
        write("选择上方工具查看结果。\n\n游戏模式独立保存，需在此单独关闭。路径探测仅测量，不会更改系统设置。")


def fallback(standalone=False):
    if standalone:
        try:
            portal_guard.run()
        except OSError:
            return 1
        return 0
    if sys.stdin is None or sys.stdout is None:
        if runtime_paths.is_frozen():
            ctypes.windll.user32.MessageBoxW(None,"窗口组件加载失败，请重新下载完整程序。","CampusNetKit",16)
            return 1
        subprocess.Popen(runtime_paths.build_self_command("--menu"),
                         cwd=str(ROOT), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return 0
    from campus_netkit import menu
    return menu()


def launch(standalone=False):
    enable_dpi()
    if tk is None:
        return fallback(standalone)
    try:
        root = tk.Tk()
    except tk.TclError:
        return fallback(standalone)
    handoff = not standalone and "--watch" in sys.argv and os.name=="nt"
    if handoff and (len(sys.argv)<3 or account_name()!=sys.argv[2]):
        messagebox.showwarning("CampusNetKit","请使用原 Windows 账户提权，已取消自动操作。")
        root.destroy()
        return 1
    app = Desktop(root, standalone, autostart=not handoff)
    if handoff:
        app.accept_handoff()
    root.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(launch("--guard" in sys.argv))
    except Exception:
        if os.name == "nt" and sys.stderr is None:
            ctypes.windll.user32.MessageBoxW(None, "启动失败，请确认完整解压，并检查 Python 和文件夹权限。",
                                           "CampusNetKit", 0x10)
            sys.exit(1)
        raise
