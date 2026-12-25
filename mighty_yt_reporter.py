"""Mighty YT Reporter: a small Windows desktop widget for your own YouTube channel.

Shows live subscribers, today's views split into long videos and Shorts, views on the
latest long video and latest Short, and estimated revenue for each. The numbers come
from YouTube Studio, kept open in a hidden Edge window after a one-time sign in. The
sign in stays in a separate Edge profile on this PC (PROFILE).

The built .exe is also its own installer: run from anywhere outside INSTALL_DIR it
offers to install, and "--uninstall" removes everything again."""
import ctypes, html, http.client, json, msvcrt, os, queue, re, shutil, subprocess, sys, threading, time
import urllib.request, webbrowser, winreg
import ctypes.wintypes
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox

APP = "Mighty YT Reporter"
VERSION = "1.1"
LIVE_AGE = 75             # seconds without new data before the LIVE label goes away
STALE_AGE = 3600          # then go back to the public subscriber count
CONTENT_SECONDS = 60      # how often the long video and Shorts lists take turns reloading
REPORT_SECONDS = 1800     # full reload of the analytics page, which also refreshes revenue
BROWSER_HOURS = 6         # reopen the hidden browser now and then to keep memory down

LOCAL = os.environ["LOCALAPPDATA"]
DATA_DIR = os.path.join(LOCAL, "YTWidget")
PROFILE = os.path.join(DATA_DIR, "studio-profile")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
INSTALL_DIR = os.path.join(LOCAL, "Programs", "MightyYTReporter")
INSTALLED_EXE = os.path.join(INSTALL_DIR, "MightyYTReporter.exe")
FROZEN = getattr(sys, "frozen", False)
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MightyYTReporter"
STUDIO = "https://studio.youtube.com"
INSTAGRAM = "https://www.instagram.com/mighty_noor/"
EDGE = next((p for p in (os.path.join(os.environ.get(v, ""), r"Microsoft\Edge\Application\msedge.exe")
                         for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")) if os.path.exists(p)), None)
NO_WINDOW = 0x08000000
BG, LINE, TEXT, MUTED = "#15161a", "#2a2c33", "#f4f4f5", "#9a9ca5"
RED, GREEN, AMBER = "#ff3b3b", "#4ade80", "#fbbf24"
WEB = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
       "Accept-Language": "en-US,en", "Cookie": "SOCS=CAI"}

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateEventW.restype = k32.CreateMutexW.restype = ctypes.c_void_p
k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
k32.SetEvent.argtypes = k32.ResetEvent.argtypes = [ctypes.c_void_p]


def quit_event():
    """Setup and uninstall set this event to ask a running widget to close."""
    return k32.CreateEventW(None, True, False, "MightyYTReporterQuit")


def fetch_public(channel_id):
    req = urllib.request.Request(f"https://www.youtube.com/channel/{channel_id}/about?hl=en&gl=US", headers=WEB)
    with urllib.request.urlopen(req, timeout=25) as r:
        page = r.read().decode("utf-8", "replace")
    name = re.search(r'<meta property="og:title" content="([^"]+)"', page)
    subs = re.search(r'"subscriberCountText":"([\d.,]+[KMB]?) subscriber', page)
    return {"name": html.unescape(name[1]) if name else "", "subs": subs[1] if subs else "--"}


def fetch_kind(video_id):
    """YouTube serves /shorts/ID for a Short and redirects to /watch for anything else."""
    c = http.client.HTTPSConnection("www.youtube.com", timeout=15)
    try:
        c.request("HEAD", "/shorts/" + video_id, headers=WEB)
        r = c.getresponse()
        if r.status == 200:
            return "short"
        return "long" if "/watch" in (r.getheader("Location") or "") else None
    except OSError:
        return None
    finally:
        c.close()


def profile_busy():
    # Edge holds this file open while it uses the profile, so it cannot be deleted then.
    # One left behind by a crash or power cut can be, and must not block the widget.
    try:
        os.remove(os.path.join(PROFILE, "lockfile"))
    except FileNotFoundError:
        pass
    except OSError:
        return True
    return False


def find_cards(node, out):
    """Collect Studio's realtime cards from a youtubei response, keyed by card name."""
    if isinstance(node, dict):
        key = node.get("configKey")
        if isinstance(key, str) and "suspenseContents" in node:
            out[key] = node["suspenseContents"]
        for v in node.values():
            find_cards(v, out)
    elif isinstance(node, list):
        for v in node:
            find_cards(v, out)
    return out


def find_key(node, key):
    if isinstance(node, dict):
        if key in node:
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            hit = find_key(v, key)
            if hit is not None:
                return hit
    return None


def parse_subs(body):
    for key, card in find_cards(json.loads(body), {}).items():
        if key.startswith("overview_realtime_subs_card"):
            text = ((find_key(card, "simpleMetricViewModel") or {}).get("value") or {}).get("content", "")
            if re.fullmatch(r"[\d,]+", text):
                return int(text.replace(",", ""))
    return None


def share_today(start, now, midnight):
    """How much of the hour beginning at start belongs to today. Studio's hours begin
    at :30 in India, so the hour that crosses midnight is split by time."""
    end = max(start + 1, min(start + 3600, now))
    return max(0.0, min(1.0, (end - max(start, midnight)) / (end - start)))


def parse_report(body, now):
    """Studio's realtime report: today's views in total and per video (its top 30)."""
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    out = {}
    for item in json.loads(body).get("results", []):
        name = item["key"].split("__", 1)[-1]
        if name not in ("HOURLY_PER_VIDEO", "ENTITY_HOURLY_VIEWS", "ENTITY_MINUTELY_VIEWS"):
            continue
        table = item["value"]["resultTable"]
        dims = {d["dimension"]["type"]: d for d in table["dimensionColumns"]}
        counts = [int(v) for v in table["metricColumns"][0].get("counts", {}).get("values", [])]
        if name == "ENTITY_MINUTELY_VIEWS":
            out["hour"] = sum(counts)
            continue
        starts = [int(v) for v in dims["HOUR"]["timestamps"]["values"]]
        starts = [s / 1000 if s > 1e11 else s for s in starts]
        today = [c * share_today(s, now, midnight) for c, s in zip(counts, starts)]
        if name == "ENTITY_HOURLY_VIEWS":
            out["today"] = round(sum(today))
        else:
            per = out["videos"] = {}
            for vid, n in zip(dims["VIDEO"]["strings"]["values"], today):
                per[vid] = per.get(vid, 0) + n
    return out


def parse_list(body):
    """A Studio content list: the newest public video, and which videos are Shorts."""
    latest, kinds = None, {}
    for v in json.loads(body).get("videos", []):
        # Studio also sends partial lists without these fields, which say nothing about the kind.
        kind = {"CREATOR_CONTENT_TYPE_SHORTS": "short", "CREATOR_CONTENT_TYPE_VIDEO_ON_DEMAND": "long"}.get(v.get("contentType"))
        if not kind:
            continue
        kinds[v["videoId"]] = kind
        public = v.get("privacy") == "VIDEO_PRIVACY_PUBLIC" and v.get("timePublishedSeconds", "0") != "0"
        if public and not latest and "externalViewCount" in v.get("publicMetrics", {}):
            latest = kind, {"id": v["videoId"], "title": v.get("title", ""),
                            "views": int(v["publicMetrics"]["externalViewCount"])}
    return latest, kinds


def parse_revenue(text):
    """Estimated revenue as Studio writes it, e.g. $3.13. Empty when not monetized."""
    out = {}
    for key, pattern in (("month_total", r"\(ongoing\)"), ("long", "Watch Page ads"), ("short", "Shorts Feed ads")):
        m = re.search(pattern + r"\s+([^\s\d]{0,4}\s?\d[\d.,]*[KMBL]?)", text)
        if m:
            out[key] = m[1]
    return out


# Opens the detailed realtime report on top of the overview page. The overview keeps
# updating the subscriber count underneath, so one tab gives both.
OPEN_REPORT = """(() => {
  const hits = [...document.querySelectorAll('*')].filter(
    e => /^\\s*48 hour views/.test(e.innerText || '') && e.innerText.length < 90);
  if (hits.length) hits[hits.length - 1].click();
  return hits.length;
})()"""


class StudioBrowser:
    """Hidden Edge showing Studio pages, controlled over a private pipe.
    No network port is opened, so other programs cannot reach the signed in session.
    Edge exits by itself when the pipe closes."""

    def __init__(self):
        child_in, self.w = os.pipe()
        self.r, child_out = os.pipe()
        handles = [msvcrt.get_osfhandle(f) for f in (child_in, child_out)]
        for f in (child_in, child_out):
            os.set_inheritable(f, True)
        try:
            self.proc = subprocess.Popen(
                [EDGE, "--headless=new", "--edge-skip-compat-layer-relaunch", "--user-data-dir=" + PROFILE,
                 "--no-first-run", "--disable-gpu", "--mute-audio", "--window-size=1400,1000",
                 "--disable-features=BackForwardCache", "--disable-extensions", "--disable-background-networking",
                 "--remote-debugging-pipe", f"--remote-debugging-io-pipes={handles[0]},{handles[1]}", "about:blank"],
                startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles}),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        except OSError:
            os.close(self.w)
            os.close(self.r)
            raise
        finally:
            os.close(child_in)
            os.close(child_out)
        self.n = 0
        self.targets = {}
        self.inbox = queue.Queue()
        self.events = []
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        buf = b""
        try:
            while True:
                chunk = os.read(self.r, 1 << 16)
                if not chunk:
                    break
                buf += chunk
                *msgs, buf = buf.split(b"\0")
                for m in msgs:
                    self.inbox.put(json.loads(m))
        except (OSError, ValueError):
            pass
        self.inbox.put(None)

    def next(self, timeout):
        m = self.inbox.get(timeout=timeout)
        if m is None:
            raise ConnectionError("browser closed")
        return m

    def call(self, method, params=None, session=None):
        self.n += 1
        msg = {"id": self.n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        os.write(self.w, json.dumps(msg).encode() + b"\0")
        end = time.time() + 20
        while True:
            m = self.next(max(0.1, end - time.time()))
            if m.get("id") == self.n:
                return m.get("result", {})
            if "method" in m:
                self.events.append(m)

    def open(self, url):
        target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        self.targets[session] = target
        self.call("Network.enable", {"maxTotalBufferSize": 12000000, "maxResourceBufferSize": 4000000}, session)
        self.go(session, url)
        return session

    def close_tab(self, session):
        self.call("Target.closeTarget", {"targetId": self.targets.pop(session)})

    def go(self, session, url):
        self.call("Page.navigate", {"url": url}, session)

    def js(self, session, code):
        out = self.call("Runtime.evaluate", {"expression": code, "returnByValue": True}, session)
        return out.get("result", {}).get("value") or ""

    def close(self):
        try:
            self.call("Browser.close")
        except Exception:
            pass
        try:
            self.proc.wait(8)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        for f in (self.w, self.r):
            try:
                os.close(f)
            except OSError:
                pass


class Widget:
    failed = minimized = paused = need_signin = signing = False
    drawn = 0

    def __init__(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        self.state = self.load()
        self.kinds = dict(self.state.get("kinds", {}))
        self.shown, self.drawn_number, self.jobs = {}, {}, {}
        self.q = queue.Queue()
        self.studio_wake = threading.Event()
        self.quit_event = quit_event()
        k32.ResetEvent(self.quit_event)
        self.root = r = tk.Tk()
        r.withdraw()
        r.title(APP)
        r.overrideredirect(True)
        r.configure(bg=BG)
        self.s = r.winfo_fpixels("1i") / 96
        self.top = tk.BooleanVar(value=self.state.get("topmost", True))
        self.money = tk.BooleanVar(value=self.state.get("show_revenue", True))
        self.startup = tk.BooleanVar(value=os.path.exists(shortcut_path("Startup")))
        self.build()
        self.menu = m = tk.Menu(r, tearoff=0)
        m.add_command(label="Reconnect now", command=self.refresh)
        m.add_command(label="Open YouTube Studio", command=lambda: webbrowser.open(STUDIO))
        m.add_separator()
        m.add_command(label="Sign in to Studio", command=self.sign_in)
        m.add_command(label="Sign out of Studio", command=self.sign_out)
        m.add_separator()
        m.add_checkbutton(label="Show revenue", variable=self.money, command=self.set_money)
        m.add_checkbutton(label="Always on top", variable=self.top, command=self.set_top)
        m.add_checkbutton(label="Start with Windows", variable=self.startup, command=self.set_startup)
        m.add_separator()
        m.add_command(label="Follow @mighty_noor on Instagram", command=lambda: webbrowser.open(INSTAGRAM))
        m.add_command(label="Close", command=self.close)
        r.bind("<Button-3>", lambda e: m.tk_popup(e.x_root, e.y_root))
        r.bind("<ButtonPress-1>", self.grab)
        r.bind("<B1-Motion>", self.drag)
        r.bind("<ButtonRelease-1>", lambda e: self.save())
        self.place()
        r.attributes("-topmost", self.top.get())
        r.iconphoto(True, app_icon(r))
        r.protocol("WM_DELETE_WINDOW", self.close)
        r.bind("<Map>", self.restored)
        r.deiconify()
        self.round_corners()
        self.render()
        threading.Thread(target=self.public_worker, daemon=True).start()
        threading.Thread(target=self.studio_worker, daemon=True).start()
        self.poll()

    def round_corners(self):
        self.root.update_idletasks()
        try:  # Windows 11
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
        except OSError:
            pass

    def minimize(self):
        # Borderless windows cannot be minimized, so give it a frame for the taskbar first.
        self.save()
        self.minimized = True
        self.root.withdraw()
        self.root.overrideredirect(False)
        self.root.iconify()

    def restored(self, e):
        if e.widget is self.root and self.minimized and self.root.state() == "normal":
            self.minimized = False
            self.root.after_idle(self.unminimize)

    def unminimize(self):
        r, (x, y) = self.root, self.state["pos"]
        r.withdraw()
        r.overrideredirect(True)
        r.geometry(f"+{x}+{y}")
        r.deiconify()
        r.attributes("-topmost", self.top.get())
        r.lift()
        self.round_corners()

    def px(self, n):
        return round(n * self.s)

    def label(self, parent, size, color, bold=False, **kw):
        font = ("Segoe UI Semibold" if bold else "Segoe UI", -self.px(size))
        return tk.Label(parent, bg=BG, fg=color, font=font, bd=0, padx=0, pady=0, anchor="w", **kw)

    def build(self):
        p = self.px
        box = tk.Frame(self.root, bg=BG)
        box.pack(padx=p(18), pady=p(14), fill="both", expand=True)
        head = tk.Frame(box, bg=BG)
        head.pack(fill="x")
        self.dot = self.label(head, 12, MUTED, text="\u25cf")
        self.dot.pack(side="left", padx=(0, p(6)))
        self.button(head, "\u2715", self.close, RED)
        self.button(head, "\u2013", self.minimize, TEXT)
        self.status = self.label(head, 11, MUTED)
        self.status.pack(side="right", padx=(p(6), p(4)))
        self.name = self.label(head, 13, TEXT, True)
        self.name.pack(side="left", fill="x", expand=True)
        row = self.columns(box, p(10))
        self.subs = self.number(row, 0, "Subscribers", 30)
        self.views = self.number(row, 1, "Views today", 30)
        self.note = self.label(box, 12, MUTED)
        self.note.pack(fill="x", pady=(p(6), 0))
        self.note.bind("<ButtonRelease-1>", self.note_click)
        self.rule(box)
        row = self.columns(box, 0)
        self.parts = {"long": self.part(row, 0, "Long videos today"), "short": self.part(row, 1, "Shorts today")}
        self.foot = tk.Frame(box, bg=BG)
        self.rule(self.foot)
        line = tk.Frame(self.foot, bg=BG)
        line.pack(fill="x")
        self.rev_caption = self.label(line, 12, MUTED)
        self.rev_caption.pack(side="left")
        self.rev = self.label(line, 15, TEXT, True)
        self.rev.pack(side="right")

    def columns(self, parent, pad):
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(pad, 0))
        row.columnconfigure((0, 1), weight=1, uniform="n")
        return row

    def rule(self, parent):
        tk.Frame(parent, bg=LINE, height=1).pack(fill="x", pady=self.px(10))

    def part(self, row, col, caption):
        """One column: today's views, revenue, then the newest upload of that kind."""
        f = tk.Frame(row, bg=BG)
        f.grid(row=0, column=col, sticky="new", padx=(0, self.px(10)))
        self.label(f, 12, MUTED, text=caption).pack(fill="x")
        out = {"today": self.label(f, 22, TEXT, True, text="--"), "money": self.label(f, 12, TEXT)}
        out["today"].pack(fill="x")
        out["money"].pack(fill="x")
        # width=1 lets the column set the width, so long titles are cut off instead of stretching it
        out["title"] = self.label(f, 11, MUTED, width=1)
        out["title"].pack(fill="x", pady=(self.px(8), 0))
        out["latest"] = self.label(f, 14, TEXT, True, text="--")
        out["latest"].pack(fill="x")
        return out

    def button(self, parent, text, action, hover):
        b = self.label(parent, 12, MUTED, text=text, width=2, cursor="hand2")
        b.config(anchor="center")
        b.pack(side="right")
        b.bind("<Enter>", lambda e: b.config(fg=hover))
        b.bind("<Leave>", lambda e: b.config(fg=MUTED))
        # "break" keeps these clicks from also dragging the widget.
        b.bind("<ButtonPress-1>", lambda e: "break")
        b.bind("<B1-Motion>", lambda e: "break")

        def release(e):
            if 0 <= e.x < b.winfo_width() and 0 <= e.y < b.winfo_height():
                self.root.after_idle(action)
            return "break"
        b.bind("<ButtonRelease-1>", release)

    def number(self, row, col, caption, size):
        f = tk.Frame(row, bg=BG)
        f.grid(row=0, column=col, sticky="w")
        self.label(f, 12, MUTED, text=caption).pack(anchor="w")
        n = self.label(f, size, TEXT, True, text="--")
        n.pack(anchor="w")
        return n

    def place(self):
        w = self.px(310)
        u = ctypes.windll.user32
        # Bottom right of the main screen, above the taskbar.
        home = [u.GetSystemMetrics(0) - w - self.px(24), u.GetSystemMetrics(1) - self.px(370)]
        x, y = self.state.get("pos", home)
        u.MonitorFromPoint.restype = ctypes.c_void_p
        if not u.MonitorFromPoint(ctypes.wintypes.POINT(x + w // 2, y + self.px(20)), 0):
            x, y = home  # the saved monitor is gone
        self.root.geometry(f"{w}x{self.px(270)}+{x}+{y}")

    def fit(self):
        """Match the height to what is shown and keep the bottom edge on screen."""
        if self.minimized:
            return
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        if h == self.root.winfo_height():
            return
        x, y = self.root.winfo_x(), self.root.winfo_y()
        info = (ctypes.c_long * 10)(40)  # MONITORINFO: size, monitor rect, work rect, flags
        u = ctypes.windll.user32
        mon = u.MonitorFromPoint(ctypes.wintypes.POINT(x + 20, y + 10), 2)
        if u.GetMonitorInfoW(ctypes.c_void_p(mon), info) and y + h > info[8]:
            y = info[8] - h - self.px(8)
        self.root.geometry(f"{self.px(310)}x{h}+{x}+{y}")

    def grab(self, e):
        self.off = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag(self, e):
        self.root.geometry(f"+{e.x_root - self.off[0]}+{e.y_root - self.off[1]}")

    def public_worker(self):
        while True:
            cid = self.state.get("channel_id")
            if cid:
                try:
                    self.q.put(("public", {**fetch_public(cid), "id": cid}))
                except Exception:
                    self.q.put(("offline", True))
            for _ in range(60):
                time.sleep(10)
                if self.state.get("channel_id") != cid:
                    break

    def studio_worker(self):
        while True:
            self.studio_wake.clear()
            if EDGE and not self.paused and os.path.isdir(PROFILE) and not profile_busy():
                try:
                    self.watch_studio()
                except Exception:
                    pass  # the last numbers stay on screen without the LIVE label
            self.studio_wake.wait(5)

    def stopping(self):
        return self.paused or self.studio_wake.is_set()

    def find_channel(self, b, tab):
        """Studio's front page moves to the signed in channel's own address."""
        google = 0
        for _ in range(45):
            if self.stopping():
                return None
            url = b.js(tab, "location.href")
            m = re.match(STUDIO + r"/channel/(UC[\w-]{22})", url)
            if m:
                return m[1]
            google = google + 1 if "//accounts.google." in url else 0
            if google >= 8:
                self.q.put(("signin", True))
                return None
            time.sleep(1)
        return None

    def split(self, videos):
        """Add up today's views for long videos and Shorts."""
        new = [v for v, n in videos.items() if n and v not in self.kinds]
        if new:
            with ThreadPoolExecutor(6) as pool:
                self.kinds.update({v: k for v, k in zip(new, pool.map(fetch_kind, new)) if k})
            self.q.put(("kinds", dict(self.kinds)))
        out = {"long": 0.0, "short": 0.0}
        for v, n in videos.items():
            if n and v in self.kinds:
                out[self.kinds[v]] += n
        return {"today_" + k: round(n) for k, n in out.items()}

    def watch_studio(self):
        b = StudioBrowser()
        try:
            report = b.open(STUDIO + "/?hl=en")
            cid = self.find_channel(b, report)
            if not cid:
                if self.need_signin or not self.stopping():
                    b.close()
                    self.studio_wake.wait(120)
                return
            self.q.put(("channel", cid))
            base = f"{STUDIO}/channel/{cid}"
            overview_url = f"{base}/analytics/tab-overview/period-default?hl=en"
            report_url = (f"{base}/analytics/tab-overview/period-default/explore?hl=en&entity_type=CHANNEL&entity_id={cid}"
                          "&time_period=4_weeks&explore_type=LATEST_ACTIVITY")
            lists = [f"{base}/videos/upload?hl=en", f"{base}/videos/short?hl=en"]
            b.go(report, overview_url)
            content = b.open(lists[0])
            started = last = loaded = turned = time.time()
            revenue_read, pending, report_seen, own_tab = False, {}, False, False
            while not self.stopping() and time.time() - started < BROWSER_HOURS * 3600:
                if b.events:
                    m = b.events.pop(0)
                else:
                    try:
                        m = b.next(1)
                    except queue.Empty:
                        m = {}
                now = time.time()
                name, p = m.get("method"), m.get("params", {})
                if name == "Network.responseReceived":
                    url = p["response"]["url"].split("?")[0]
                    if url.endswith(("/v1/browse", "/yta_web/join", "/creator/list_creator_videos")):
                        pending[p["requestId"]] = url
                elif name == "Network.loadingFinished" and p["requestId"] in pending:
                    url = pending.pop(p["requestId"])
                    body = b.call("Network.getResponseBody", {"requestId": p["requestId"]}, m["sessionId"]).get("body")
                    if not body:
                        continue
                    if url.endswith("list_creator_videos"):
                        latest, kinds = parse_list(body)
                        self.kinds.update(kinds)
                        if latest:
                            self.q.put(latest)
                        if latest and m["sessionId"] == content:
                            b.close_tab(content)  # these pages are heavy, so free the memory
                            content = None
                    elif url.endswith("join"):
                        found = parse_report(body, now)
                        if "today" in found:
                            report_seen = True
                            last = now
                            found.update(self.split(found.pop("videos", {})))
                            self.q.put(("live", {**found, "time": now}))
                    else:
                        subs = parse_subs(body)
                        if subs is not None:
                            self.q.put(("live", {"subs": subs}))
                if not revenue_read and now - loaded > 9:
                    revenue_read = True
                    found = parse_revenue(b.js(report, "document.body.innerText"))
                    if found:
                        self.q.put(("revenue", {**found, "month": time.strftime("%Y-%m")}))
                    if not own_tab:
                        b.js(report, OPEN_REPORT)
                if not report_seen and not own_tab and now - loaded > 30:
                    own_tab = True  # the click did not work, so give the report its own tab
                    b.open(report_url)
                # The second list follows the first quickly, then they take turns.
                if now - turned > (CONTENT_SECONDS if len(self.state.keys() & {"long", "short"}) == 2 else 15):
                    turned = now
                    lists.reverse()
                    if content:
                        b.close_tab(content)
                    content = b.open(lists[0])
                if now - loaded > REPORT_SECONDS:
                    loaded, revenue_read, report_seen = now, False, own_tab
                    b.go(report, overview_url)
                if now - last > 60:
                    return  # stuck or signed out: start over with a fresh page
        finally:
            b.close()

    def sign_in(self):
        if not EDGE:
            messagebox.showinfo(APP, "This needs Microsoft Edge, which was not found on this PC.")
            return
        self.signing = True
        self.render()
        os.makedirs(PROFILE, exist_ok=True)
        self.when_free(lambda: subprocess.Popen([EDGE, "--user-data-dir=" + PROFILE, "--no-first-run",
                                                 "--disable-background-mode", "--new-window", STUDIO + "/?hl=en"]), hold=6000)

    def note_click(self, e):
        if self.needs_login() and not self.signing:
            self.sign_in()

    def needs_login(self):
        return self.need_signin or not os.path.isdir(PROFILE)

    def when_free(self, action, hold=0, tries=60):
        """Stop the hidden browser, run action once the profile is free, then allow it again."""
        self.paused = True
        self.studio_wake.set()

        def check(left):
            if profile_busy() and left:
                self.root.after(500, check, left - 1)
                return
            if profile_busy():
                messagebox.showinfo(APP, "Studio is already open in another window. Close that window and try again.")
            else:
                action()
            self.root.after(hold, lambda: setattr(self, "paused", False))
        check(tries)

    def sign_out(self):
        def wipe():
            shutil.rmtree(PROFILE, ignore_errors=True)
            self.forget_channel()
            self.signing = False
            self.save()
            self.render()
            if os.path.isdir(PROFILE):
                messagebox.showinfo(APP, "Some sign in files could not be deleted. Try again in a minute.")
        self.when_free(wipe)

    def forget_channel(self):
        for key in ("channel_id", "public", "live", "long", "short", "revenue"):
            self.state.pop(key, None)

    def refresh(self):
        self.status.config(text="Connecting", fg=MUTED)
        self.studio_wake.set()

    def poll(self):
        if k32.WaitForSingleObject(self.quit_event, 0) == 0:
            self.close()
            return
        changed = False
        while True:
            try:
                kind, data = self.q.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == "offline":
                self.failed = True
            elif kind == "signin":
                self.need_signin, self.signing = True, False
            elif kind == "channel":
                self.need_signin = self.signing = False
                if self.state.get("channel_id") != data:
                    self.forget_channel()
                    self.state["channel_id"] = data
            elif kind == "public":
                self.failed = False
                if data["id"] == self.state.get("channel_id"):
                    self.state["public"] = data
            elif kind == "live":
                self.state["live"] = {**self.state.get("live", {}), **data}
            else:
                self.state[kind] = data
        if changed:
            self.save()
        if changed or time.time() - self.drawn > 10:
            self.render()
        self.root.after(400, self.poll)

    def count(self, label, value, suffix=""):
        """Roll a number up to its new value and flash it green while it grows."""
        old = self.shown.get(label)
        if label in (self.subs, self.views):  # seven digits and up need smaller type
            label.config(font=("Segoe UI Semibold", -self.px(30 if value < 1000000 else 22)))
        if old == value:
            return
        self.shown[label] = value
        job = self.jobs.pop(label, None)
        if job:
            self.root.after_cancel(job)
        start = self.drawn_number.get(label, value)
        steps = min(abs(value - start), 24)
        if not isinstance(old, int) or steps == 0:
            self.drawn_number[label] = value
            label.config(text=f"{value:,}{suffix}", fg=TEXT)
            return

        def step(i):
            n = start + round((value - start) * i / steps)
            self.drawn_number[label] = n
            label.config(text=f"{n:,}{suffix}", fg=GREEN if value > start else TEXT)
            if i < steps:
                self.jobs[label] = self.root.after(9000 // steps, step, i + 1)
            else:
                self.jobs[label] = self.root.after(1500, lambda: label.config(fg=TEXT))
        step(1)

    def plain(self, label, text):
        job = self.jobs.pop(label, None)
        if job:
            self.root.after_cancel(job)
        self.shown[label] = text
        self.drawn_number.pop(label, None)
        label.config(text=text, fg=TEXT)

    def render(self):
        self.drawn = now = time.time()
        st = self.state
        live, public, rev = st.get("live", {}), st.get("public", {}), st.get("revenue", {})
        age = now - live.get("time", 0)
        self.name.config(text=public.get("name") or APP)
        if age < STALE_AGE and "subs" in live:
            self.count(self.subs, live["subs"])
        else:
            self.plain(self.subs, public.get("subs", "--"))
        same_day = time.localtime(live.get("time", 0))[:3] == time.localtime(now)[:3]
        cells = [(self.views, "today")] + [(part["today"], "today_" + kind) for kind, part in self.parts.items()]
        for label, key in cells:
            if same_day and key in live:
                self.count(label, live[key])
            else:
                self.plain(label, "--")
        if self.signing:
            self.note.config(text="Sign in, then close that Edge window", fg=AMBER, cursor="")
        elif self.needs_login():
            self.note.config(text="Click here to sign in to YouTube Studio", fg=AMBER, cursor="hand2")
        elif age < STALE_AGE and "hour" in live:
            self.note.config(text=f"{live['hour']:,} views in the last 60 minutes", fg=MUTED, cursor="")
        else:
            self.note.config(text="Connecting to Studio", fg=MUTED, cursor="")
        money = self.money.get()
        for kind, part in self.parts.items():
            if kind in st:
                if self.shown.get(part["title"]) != st[kind]["id"]:  # a new upload starts from its own number
                    self.plain(part["latest"], "--")
                    self.shown[part["title"]] = st[kind]["id"]
                part["title"].config(text="Latest: " + st[kind]["title"])
                self.count(part["latest"], st[kind]["views"], " views")
            else:
                self.plain(part["latest"], "")
                part["title"].config(text="")
            part["money"].config(text=f"{rev[kind]} in 28 days" if money and kind in rev else "")
        if money and "month_total" in rev and rev.get("month") == time.strftime("%Y-%m"):
            self.rev_caption.config(text=f"Earned in {time.strftime('%B')} (estimated)")
            self.rev.config(text=rev["month_total"])
            self.foot.pack(fill="x")
        else:
            self.foot.pack_forget()
        if age < LIVE_AGE:
            self.status.config(text="LIVE", fg=RED)
        elif "time" in live:
            self.status.config(text="Last " + time.strftime("%I:%M %p", time.localtime(live["time"])).lstrip("0"), fg=MUTED)
        else:
            self.status.config(text="Offline" if self.failed else "Not live", fg=MUTED)
        self.dot.config(fg=RED if age < LIVE_AGE else AMBER)
        self.fit()

    def set_money(self):
        self.save()
        self.render()

    def set_top(self):
        self.root.attributes("-topmost", self.top.get())
        self.save()

    def set_startup(self):
        if self.startup.get():
            make_shortcut("Startup")
        else:
            remove_file(shortcut_path("Startup"))
        self.startup.set(os.path.exists(shortcut_path("Startup")))

    def load(self):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save(self):
        if not self.minimized:  # a minimized window reports a fake position
            self.state["pos"] = [self.root.winfo_x(), self.root.winfo_y()]
        self.state["topmost"] = self.top.get()
        self.state["show_revenue"] = self.money.get()
        with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)

    def close(self):
        self.save()
        self.paused = True  # the hidden browser also ends by itself when its pipe closes
        self.root.destroy()


def app_icon(root):
    """Three rising bars, the same drawing as icon.ico."""
    icon = tk.PhotoImage(master=root, width=32, height=32)
    icon.put(BG, to=(0, 0, 32, 32))
    for x, top, color in ((5, 19, TEXT), (13, 12, AMBER), (21, 5, GREEN)):
        icon.put(color, to=(x, top, x + 6, 27))
    return icon


# Install and uninstall

def shortcut_path(folder):
    """Desktop can be redirected (OneDrive), so ask Windows where each folder is."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
        return os.path.join(os.path.expandvars(winreg.QueryValueEx(k, folder)[0]), APP + ".lnk")


def make_shortcut(folder):
    quote = lambda s: "'" + s.replace("'", "''") + "'"
    if FROZEN:
        target, args = INSTALLED_EXE, ""
    else:
        target, args = os.path.join(os.path.dirname(sys.executable), "pythonw.exe"), f'"{os.path.abspath(__file__)}"'
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({quote(shortcut_path(folder))});"
          f"$s.TargetPath={quote(target)};$s.Arguments={quote(args)};$s.WorkingDirectory={quote(os.path.dirname(target))};$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=NO_WINDOW, check=False,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def stop_running():
    """Ask a running widget to close, and wait until its program file is free."""
    k32.SetEvent(quit_event())
    for _ in range(60):
        try:
            if not os.path.exists(INSTALLED_EXE):
                return True
            with open(INSTALLED_EXE, "ab"):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def install(desktop, startup):
    if not stop_running():
        raise OSError("The widget is still running. Close it and try again.")
    os.makedirs(INSTALL_DIR, exist_ok=True)
    shutil.copyfile(sys.executable, INSTALLED_EXE)
    make_shortcut("Programs")
    for folder, wanted in (("Desktop", desktop), ("Startup", startup)):
        if wanted:
            make_shortcut(folder)
        else:
            remove_file(shortcut_path(folder))
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, value in (("DisplayName", APP), ("DisplayVersion", VERSION), ("DisplayIcon", INSTALLED_EXE),
                            ("InstallLocation", INSTALL_DIR), ("UninstallString", f'"{INSTALLED_EXE}" --uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1)


def start_installed():
    subprocess.Popen([INSTALLED_EXE], cwd=INSTALL_DIR, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


def setup_window():
    r = tk.Tk()
    r.title(APP + " setup")
    r.configure(bg=BG)
    r.resizable(False, False)
    r.iconphoto(True, app_icon(r))
    s = r.winfo_fpixels("1i") / 96
    px = lambda n: round(n * s)
    box = tk.Frame(r, bg=BG)
    box.pack(padx=px(28), pady=px(24))

    def text(t, size, color, pad):
        tk.Label(box, text=t, bg=BG, fg=color, justify="left", anchor="w", wraplength=px(360),
                 font=("Segoe UI", -px(size))).pack(fill="x", pady=(0, px(pad)))
    text(APP, 22, TEXT, 8)
    text("Your YouTube subscribers, today's views and revenue on your desktop, with long videos and Shorts counted separately.",
         13, MUTED, 14)
    text("After installing, click the yellow line in the widget and sign in to YouTube Studio. When your dashboard opens, "
         "close that Edge window. Your sign in stays on this PC.", 13, MUTED, 14)
    desktop, startup = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
    for label, var in (("Desktop shortcut", desktop), ("Start with Windows", startup)):
        tk.Checkbutton(box, text=label, variable=var, bg=BG, fg=TEXT, selectcolor=BG, activebackground=BG, activeforeground=TEXT,
                       font=("Segoe UI", -px(13)), anchor="w", bd=0, highlightthickness=0).pack(fill="x", pady=px(2))

    def go():
        button.config(text="Installing", state="disabled")
        r.update()
        try:
            install(desktop.get(), startup.get())
            start_installed()
        except OSError as ex:
            messagebox.showerror(APP, f"Could not install.\n\n{ex}")
            button.config(text="Install", state="normal")
            return
        r.destroy()
    button = tk.Button(box, text="Install", command=go, bg=RED, fg="#ffffff", activebackground="#d92f2f", activeforeground="#ffffff",
                       disabledforeground="#ffffff", font=("Segoe UI Semibold", -px(14)), bd=0, padx=px(26), pady=px(8), cursor="hand2")
    button.pack(side="right", pady=(px(16), 0))
    link = tk.Label(box, text="Made by @mighty_noor", bg=BG, fg=MUTED, font=("Segoe UI", -px(12)), cursor="hand2")
    link.pack(side="left", pady=(px(16), 0))
    link.bind("<ButtonRelease-1>", lambda e: webbrowser.open(INSTAGRAM))
    r.update_idletasks()
    r.geometry(f"+{(r.winfo_screenwidth() - r.winfo_reqwidth()) // 2}+{(r.winfo_screenheight() - r.winfo_reqheight()) // 3}")
    return r


def uninstall(ask=True):
    if ask:
        r = tk.Tk()
        r.withdraw()
        if not messagebox.askyesno(APP, "Remove the widget, its settings and its saved Studio sign in from this PC?"):
            return
    k32.SetEvent(quit_event())
    time.sleep(2)
    for _ in range(40):
        if not profile_busy():
            break
        time.sleep(0.5)
    time.sleep(1)
    for folder in ("Desktop", "Startup", "Programs"):
        remove_file(shortcut_path(folder))
    shutil.rmtree(DATA_DIR, ignore_errors=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    if FROZEN and os.path.normcase(os.path.dirname(sys.executable)) == os.path.normcase(INSTALL_DIR):
        # A running program cannot delete itself, so a short command does it after this one exits.
        subprocess.Popen(f'cmd /c ping -n 6 127.0.0.1 >nul & rmdir /s /q "{INSTALL_DIR}"', creationflags=NO_WINDOW, cwd=LOCAL)


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except OSError:
        pass
    if "--uninstall" in sys.argv:
        uninstall("--quiet" not in sys.argv)
        return
    if FROZEN and os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(INSTALLED_EXE):
        if "--install-quiet" in sys.argv:
            install(True, True)
            start_installed()
        else:
            setup_window().mainloop()
        return
    mutex = k32.CreateMutexW(None, False, "MightyYTReporterRunning")
    if ctypes.get_last_error() == 183:  # already running
        return
    Widget().root.mainloop()


if __name__ == "__main__":
    main()
