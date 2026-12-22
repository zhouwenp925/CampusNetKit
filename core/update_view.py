"""Tk controls for user-initiated checks and verified, optional upgrades."""
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from . import updater, runtime_paths, version

BLUE, INK, MUTED, WHITE = "#215dec","#142b4f","#596f8d","#ffffff"


class UpdateWindow:
    def __init__(self,app):
        self.app = app
        self.frozen = runtime_paths.is_frozen()
        w = self.win = app.window("检查更新",604,456)
        w.transient(app.root)
        w.protocol("WM_DELETE_WINDOW",self.dismiss)
        self.cancel = threading.Event()
        self.downloading = self.installing = False
        self.release = None
        self.url = "https://github.com"
        app.place(app.label(w,"v"+version.APP_VERSION,15,MUTED,anchor="e"),358,19,219,31)
        self.title = app.place(app.label(w,"",18,BLUE,True),24,58,555,38)
        self.meta = app.place(app.label(w,"",13,MUTED),24,98,556,28)
        panel = app.place(tk.Frame(w,bg="#f5f8fd"),24,135,554,181)
        scroll = ttk.Scrollbar(panel)
        scroll.pack(side="right",fill="y")
        self.notes = tk.Text(panel,bg=panel["bg"],fg=INK,font=app.font(14),wrap="char",relief="flat",
                             padx=app.p(12),pady=app.p(9),yscrollcommand=scroll.set)
        self.notes.pack(fill="both",expand=True)
        scroll.config(command=self.notes.yview)
        self.bar = app.place(ttk.Progressbar(w,style="Cnk.Horizontal.TProgressbar"),24,331,554,6)
        self.status = app.place(app.label(w,"",13,MUTED),24,344,554,29)
        self.primary = app.button(w,22,389,209,46,"检查更新",self.action,mode="main")
        self.browser = app.button(w,239,389,210,46,"打开 GitHub 发布页",self.browse,"globe","lite",13)
        self.later = app.button(w,457,389,124,46,"暂不更新",self.dismiss,mode="plain")
        self.check()

    def buttons(self,text,enabled=True):
        self.primary.caption = text
        self.primary.enabled = enabled
        self.later.caption = "取消" if self.downloading and not self.installing else "暂不更新"
        self.later.enabled = self.browser.enabled = not self.installing
        for b in self.primary,self.browser,self.later:
            b.draw()

    def body(self,text):
        self.notes.configure(state="normal")
        self.notes.delete("1.0","end")
        self.notes.insert("1.0",text)
        self.notes.configure(state="disabled")

    def run(self, job, done):
        def work():
            try:
                return job()
            except InterruptedError:
                return "已取消下载，原程序和数据均已保留。"
            except (ValueError,updater.UpdateError) as exc:
                return str(exc)
            except Exception:
                return "操作失败，请检查网络、文件夹写入权限及其他运行中的实例。"
        def finish(value):
            if not self.win.winfo_exists():
                return
            self.bar.stop()
            self.bar.configure(mode="determinate",value=0)
            if isinstance(value,str):
                self.fail(value)
            else:
                done(value)
        self.app.async_task(work,finish,durable=self.downloading)

    def fail(self,text):
        self.win.grab_release()
        if self.installing and getattr(self,"resume_guard",False):
            self.app.guard_on.set(True)
            self.app.start_guard()
        self.installing = self.downloading = False
        self.app.updating = False
        self.release = None
        self.title.configure(text="本次未更新")
        self.body(text+"\n\n可以重试，或用浏览器打开 GitHub 手动下载。")
        self.status.configure(text="请只使用可信仓库的发布文件。")
        self.buttons("重试")

    def check(self):
        try:
            self.url = updater.releases_url()
            self.meta.configure(text=version.repository())
        except ValueError as exc:
            self.fail(str(exc))
            return
        self.title.configure(text="正在检查 GitHub 最新版本…")
        self.body("仅读取发布信息，确认更新后才下载文件。")
        self.status.configure(text="")
        self.buttons("正在检查…",False)
        self.bar.configure(mode="indeterminate")
        self.bar.start(12)
        self.run(updater.check_for_update,self.show)

    def show(self,r):
        if not r["ok"]:
            self.fail(r["message"]+"。请先在 data/update_config.json 配置 github_repo。")
            return
        self.url = r["html_url"]
        new = r["available"]
        local = "v"+version.APP_VERSION
        self.title.configure(text=(local+"   →   "+r["tag_name"] if new else "当前已是最新版本 ("+local+")"))
        source = "发布清单" if r.get("source")=="manifest" else "GitHub API"
        self.meta.configure(text=r["repo"]+"    ·    "+source+"    ·    "+r["published_at"].replace("T"," ").replace("Z"," UTC"))
        self.body(r["name"]+"\n\n"+r["body"])
        if new and r["asset"] and r["checksum"]:
            self.release = r
            self.status.configure(text="只替换程序，保留数据和网络设置。完成后将重启。" if self.frozen else
                                  "当前为源码开发版，可另存 EXE。更新源码可执行 git pull。")
            self.buttons("立即下载并更新" if self.frozen else "下载新版 EXE…")
        else:
            self.status.configure(text="发布文件或校验清单缺失，请在 GitHub 核对。" if new else "无需更新。")
            self.buttons("重新检查")

    def browse(self):
        url = self.url
        self.app.async_task(lambda:webbrowser.open(url),lambda ok:None if ok else self.app.error("请检查默认浏览器。"))

    def dismiss(self):
        if self.installing:
            return
        if self.downloading:
            self.cancel.set()
            self.status.configure(text="正在取消，请稍候…")
        else:
            self.win.destroy()

    def action(self):
        if not self.release:
            self.check()
            return
        app,r = self.app,self.release
        if app.busy or app.downloading:
            return app.error("请先等待当前操作完成或暂停下载。")
        dest = None
        if not self.frozen:
            directory = filedialog.askdirectory(parent=self.win,title="另存新版 EXE 到空目录")
            if not directory:
                return
            dest = Path(directory)/r["asset"]["name"]
            if dest.exists() or dest.parent.resolve()==updater.updates_dir().resolve():
                return app.error("目标已有同名文件或为更新暂存目录，请另选目录。")
        elif app.external:
            return app.error("请先停止独立后台守护，再更新程序。")
        prompt = ("将停止本窗口的采样，保留所有网络设置与恢复备份，替换程序并重启。" if self.frozen else
                  "只保存验证通过的新版 EXE，不修改源码。")
        if not messagebox.askokcancel("确认更新来源",f"{r['repo']}   ·   {r['tag_name']}\n\n{prompt}\n请确认信任该仓库。",
                                      parent=self.win):
            return
        self.downloading = app.updating = True
        self.cancel.clear()
        self.buttons("正在下载…",False)
        self.status.configure(text="正在读取同一版本的 SHA256SUMS.txt…")
        self.win.grab_set()

        def download():
            expected = updater.expected_hash(r,self.cancel)
            last = 0
            def progress(have,total,speed):
                nonlocal last
                if time.monotonic()-last>.12 or have==total:
                    last = time.monotonic()
                    app.post(self.progress,have,total,speed)
            file = updater.download_update(r["asset"],expected,progress,self.cancel)
            if dest:
                with dest.open("xb") as out:
                    try:
                        with file.open("rb") as src:
                            shutil.copyfileobj(src,out)
                        out.flush()
                        if updater.digest(dest)!=expected or self.cancel.is_set():
                            raise InterruptedError()
                    except Exception:
                        out.close()
                        dest.unlink(missing_ok=True)
                        raise
                file.unlink(missing_ok=True)
            return file,expected
        self.run(download,self.downloaded)

    def progress(self,have,total,speed):
        if self.win.winfo_exists() and not self.cancel.is_set():
            self.bar["value"] = 100*have/max(1,total) if total else 0
            self.status.config(text="%.2f / %s MiB     %.1f KiB/s" % (
                have/1048576,("%.2f"%(total/1048576)) if total else "—",speed/1024))

    def downloaded(self,result):
        app = self.app
        if not self.frozen:
            self.downloading = app.updating = False
            self.win.grab_release()
            self.title.config(text="新版 EXE 已保存，SHA-256 校验通过")
            self.status.config(text="源码和原有数据均已保留。")
            self.buttons("已下载",False)
            return
        if self.cancel.is_set():
            self.fail("已取消更新。")
            return
        self.installing = True
        self.resume_guard = app.guard_running and app.guard_on.get()
        self.buttons("准备重启…",False)
        self.status.config(text="校验通过，正在停止采样，保留原有设置并重启新版…")
        if app.guard_cancel:
            app.guard_on.set(False)
            app.guard_cancel.set()
        if app.engine:
            app.engine.stop(restore=False)
        def wait():
            if app.engine or app.guard_running:
                self.win.after(150,wait)
                return
            file,sha = result
            self.run(lambda:updater.apply_exe_update(file,sys.executable,os.getpid(),sha),self.exit)
        wait()

    def exit(self,_):
        self.app.updating = False
        self.app.close()
