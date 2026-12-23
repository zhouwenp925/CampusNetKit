"""Local timeline, saved sessions and diagnostic report, opened lazily from Tk."""
import os
import tkinter as tk
from tkinter import ttk, filedialog
from . import telemetry as log

INK, MUTED, WHITE, BLUE, BG = "#142b4f","#596f8d","#ffffff","#215dec","#f1f5fb"


class LogViewer:
    def __init__(self, app):
        self.app = app
        self.win = w = tk.Toplevel(app.root,bg=WHITE)
        w.title("CampusNetKit  ·  日志与历史对比")
        app.position(w,940,666)
        w.minsize(app.p(680),app.p(460))
        self.session = self.job = None
        self.report = ""
        self.page = 0
        self.rows,self.saved = {},[]
        self.paused,self.debug = False,False
        self.serial = self.report_serial = 0
        self.group,self.keyword = tk.StringVar(w,"全部"),tk.StringVar(w)
        style = ttk.Style(w)
        style.configure("Logs.TNotebook",background=WHITE,borderwidth=0)
        style.map("Logs.TNotebook.Tab",background=[("selected","#eaf1ff"),("!selected",WHITE)],
                  foreground=[("selected",BLUE),("!selected",MUTED)])
        style.configure("Logs.TNotebook.Tab",font=app.font(14,True),padding=(app.p(15),app.p(10)))
        self.book = ttk.Notebook(w,style="Logs.TNotebook")
        self.book.pack(fill="both",expand=True,padx=app.p(14),pady=app.p(14))
        live,history,diag = (tk.Frame(self.book,bg=WHITE) for _ in range(3))
        for tab,title in zip((live,history,diag),("实时在线预览","历史加速对比","调试诊断报告")):
            self.book.add(tab,text=title)
        bar = self.bar(live)
        self.mode = self.button(bar,"切换到开发者 JSON",self.toggle)
        self.combo = ttk.Combobox(bar,textvariable=self.group,state="readonly",width=12,font=app.font(13),
                                  values=("全部","优化与自愈","警告异常","采样明细"))
        self.combo.pack(side="left",padx=app.p(6))
        app.label(bar,"关键词",13,MUTED).pack(side="left",padx=app.p(5))
        ttk.Entry(bar,font=app.font(13),textvariable=self.keyword,width=17).pack(side="left",padx=app.p(5))
        self.pause = self.button(bar,"暂停自动滚动",self.pause_scroll)
        self.live = self.text(live)
        for v in self.keyword,self.group:
            v.trace_add("write",self.search)
        left = tk.Frame(history,bg=WHITE,width=app.p(318))
        left.pack(side="left",fill="y",padx=app.p(8),pady=app.p(9))
        left.pack_propagate(False)
        self.button(self.bar(left),"刷新历史",self.refresh)
        style.configure("Saved.Treeview",font=app.font(12),rowheight=app.p(83),background=WHITE,
                        foreground=INK,fieldbackground=WHITE)
        style.map("Saved.Treeview",background=[("selected","#eaf1ff")],foreground=[("selected",BLUE)])
        scroll = ttk.Scrollbar(left,orient="vertical")
        scroll.pack(side="right",fill="y")
        self.tree = ttk.Treeview(left,show="tree",style="Saved.Treeview",selectmode="browse",
                                 yscrollcommand=scroll.set)
        self.tree.column("#0",width=app.p(275),minwidth=app.p(180))
        self.tree.pack(fill="both",expand=True)
        scroll.config(command=self.tree.yview)
        self.tree.bind("<<TreeviewSelect>>",self.select)
        right = tk.Frame(history,bg=WHITE)
        right.pack(fill="both",expand=True)
        self.card = app.label(right,"选择左侧记录查看详情",14,INK,True,justify="left",wraplength=app.p(490))
        self.card.configure(bg=BG,padx=app.p(12),pady=app.p(10))
        self.card.pack(fill="x",padx=app.p(10),pady=app.p(10))
        bar = self.bar(right)
        self.button(bar,"上一页",lambda:self.turn(-1))
        self.pages = app.label(bar,"",12,MUTED)
        self.pages.pack(side="left")
        self.button(bar,"下一页",lambda:self.turn(1))
        self.button(bar,"查看诊断",lambda:self.book.select(2))
        self.history = self.text(right)
        self.heading = app.label(diag,"最近会话",14,INK,True)
        self.heading.pack(fill="x",padx=app.p(14),pady=app.p(7))
        bar = self.bar(diag,"bottom")
        self.button(bar,"一键复制给 AI / 开发者",self.copy)
        self.button(bar,"另存为文件",self.save)
        self.button(bar,"打开日志目录",self.open_dir)
        self.button(bar,"刷新报告",self.render)
        self.diag = self.text(diag)
        self.diag.tag_configure("title",font=app.font(20,True),foreground=BLUE)
        self.diag.tag_configure("sub",font=app.font(16,True),foreground=INK)
        self.book.bind("<<NotebookTabChanged>>",self.tab)
        self.reset()

    def button(self, parent, caption, fn):
        btn = tk.Button(parent,text=caption,command=fn,relief="flat",bd=0,font=self.app.font(13,True),
                        bg="#eaf1ff",activebackground="#dae7ff",fg=BLUE,padx=self.app.p(12),
                        pady=self.app.p(7),cursor="hand2")
        btn.pack(side="left",padx=self.app.p(4))
        return btn

    def bar(self,parent,side="top"):
        row = tk.Frame(parent,bg=WHITE)
        row.pack(side=side,fill="x",padx=self.app.p(7),pady=self.app.p(10))
        return row

    def text(self,parent):
        frame = tk.Frame(parent,bg=WHITE)
        frame.pack(fill="both",expand=True,padx=self.app.p(10),pady=self.app.p(8))
        s = ttk.Scrollbar(frame)
        s.pack(side="right",fill="y")
        w = tk.Text(frame,wrap="char",relief="flat",fg=INK,bg="#f6f9fe",state="disabled",
                    font=self.app.font(14),yscrollcommand=s.set,padx=self.app.p(12),pady=self.app.p(9),
                    spacing3=self.app.p(5),width=1,height=1)
        w.pack(fill="both",expand=True)
        s.config(command=w.yview)
        w.tag_configure("warning",foreground="#ad5707")
        w.tag_configure("error",foreground="#bd3540")
        w.tag_configure("self_heal",foreground="#087e60")
        return w

    def tab(self,_=None):
        selected = self.book.index("current")
        if selected==1:
            self.refresh()
        elif selected==2:
            self.render()

    def search(self,*_):
        if self.job:
            self.win.after_cancel(self.job)
        self.job = self.win.after(130,self.reset)

    def reset(self):
        self.job = None
        self.live.configure(state="normal")
        self.live.delete("1.0","end")
        self.live.configure(state="disabled")
        if not self.app.stream:
            self.replace(self.live,"开启持续加速后，将在此实时显示检测和调整记录。")
        self.placeholder = not self.app.stream
        lines = [(log.line(e,self.debug)+"\n",self.tag(e)) for e in self.app.stream
                 if log.matches(e,self.group.get(),self.keyword.get())]
        if lines:
            self.live.configure(state="normal")
            self.live.insert("end",*(v for pair in lines for v in pair))
            self.live.configure(state="disabled")
            if not self.paused:
                self.live.see("end")

    @staticmethod
    def tag(e):
        if e["category"] in ("self_heal","auto_optimize"):
            return "self_heal" if e["data"].get("protected") else e["level"]
        return e["level"] if e["level"]!="info" else e["category"]

    def replace(self,w,text):
        w.configure(state="normal")
        w.delete("1.0","end")
        w.insert("1.0",text)
        w.configure(state="disabled")

    def append(self,e):
        if self.placeholder:
            self.replace(self.live,"")
            self.placeholder = False
        if not log.matches(e,self.group.get(),self.keyword.get()):
            return
        w = self.live
        w.configure(state="normal")
        w.insert("end",log.line(e,self.debug)+"\n",self.tag(e))
        if int(w.index("end-1c").split(".")[0])>18000:
            w.delete("1.0","1201.0")
        if not self.paused:
            w.see("end")
        w.configure(state="disabled")

    def toggle(self):
        self.debug = not self.debug
        self.mode.configure(text="切换到大白话动态" if self.debug else "切换到开发者 JSON")
        self.reset()

    def pause_scroll(self):
        self.paused = not self.paused
        self.pause.configure(text="继续自动滚动" if self.paused else "暂停自动滚动")
        if not self.paused:
            self.live.see("end")

    def refresh(self):
        def done(rows):
            if not self.win.winfo_exists():
                return
            self.rows = {r["session_id"]:r for r in rows}
            self.tree.delete(*self.tree.get_children())
            for sid,r in self.rows.items():
                before,after = r["before"],r["average"] or r["post"]
                caption = "%s  %s 秒\n%s\n本段 %s → %s ms   丢包 %s → %s\n%s" % (
                    r["time"].replace("T"," "),r["duration"],r["network"][:24],
                    log.fmt(before.get("ms")),log.fmt(after.get("ms")),log.fmt(before.get("loss"),"%"),
                    log.fmt(after.get("loss"),"%"),r["verdict"].split(" · ")[0][:20])
                self.tree.insert("","end",iid=sid,text=caption)
            if rows:
                sid = self.session if self.session in self.rows else rows[0]["session_id"]
                self.tree.selection_set(sid)
                self.tree.see(sid)
            else:
                self.session = None
                self.card.configure(text="暂无历史会话。")
                self.replace(self.history,"")
        self.app.async_task(log.history,done)

    def select(self,_=None):
        if not self.tree.selection():
            return
        sid = self.session = self.tree.selection()[0]
        row = self.rows[sid]
        self.card.config(text="%s   ·   %s\n%s\n%s" % (
            row["network"],log.protection_text(row),log.comparison_text(row),row["verdict"]))
        self.serial += 1
        tag = self.serial
        self.saved = []
        self.replace(self.history,"正在读取会话…")
        def done(items):
            if not self.win.winfo_exists() or tag!=self.serial:
                return
            self.saved = items
            self.page = 0
            self.turn(0)
        self.app.async_task(lambda:[log.line(e)+"\n"+log.line(e,True) for e in log.events(sid)],done)

    def turn(self,direction):
        pages = max(1,(len(self.saved)+39)//40)
        self.page = min(pages-1,max(0,self.page+direction))
        start = self.page*40
        self.pages.config(text="%s / %s" % (self.page+1,pages))
        self.replace(self.history,"\n\n".join(self.saved[start:start+40]) or "暂无记录。")

    def render(self):
        sid = self.session
        self.report_serial += 1
        tag = self.report_serial
        self.report = ""
        self.heading.config(text="诊断预览   /   "+(sid or "最近会话"))
        self.replace(self.diag,"正在生成报告…")
        def done(report):
            if not self.win.winfo_exists() or tag!=self.report_serial:
                return
            self.report = report
            w = self.diag
            w.configure(state="normal")
            w.delete("1.0","end")
            for line in report.splitlines():
                style = "title" if line.startswith("# ") else "sub" if line.startswith("## ") else "body"
                w.insert("end",line.lstrip("# ")+"\n" if style!="body" else line+"\n",style)
            w.configure(state="disabled")
        self.app.async_task(lambda:log.build_debug_report(sid),done)

    def copy(self):
        if self.report:
            self.win.clipboard_clear()
            self.win.clipboard_append(self.report)
            self.heading.configure(text="已复制脱敏 Markdown。分享前请核对网络名和 DNS 地址。")

    def save(self):
        if not self.report:
            return
        path = filedialog.asksaveasfilename(parent=self.win,initialfile="CampusNetKit.md",defaultextension=".md")
        if path:
            report = self.report
            def write():
                with open(path,"w",encoding="utf-8") as f:
                    f.write(report)
            self.app.async_task(write,lambda _:None)

    def open_dir(self):
        def launch():
            log.ROOT.mkdir(parents=True,exist_ok=True)
            os.startfile(str(log.ROOT))
        self.app.async_task(launch,lambda _:None)
