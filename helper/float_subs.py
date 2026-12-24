#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
별도 자막 창: 어떤 화면 위에든 자막을 띄운다. 끌어서 옮기고, 휠로 크기를 바꾼다.
  - 크롬에서 열면 그 탭의 영상 시간에 저절로 맞춘다 (빨리 감기, 되감기 포함)
  - 영상 시간을 알 수 없는 곳에서는 시작 버튼을 눌러 손으로 맞춘다
파이썬 기본 부품만 쓴다.
"""
import bisect
import html
import json
import os
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
from pathlib import Path
from tkinter import filedialog, messagebox

HERE = Path(__file__).resolve().parent
STATE = HERE / "float.json"
KEY = "#010203"                      # 윈도우에서 이 색은 투명해진다
MODES = {"ko": "번역만", "src": "원문만", "both": "원문+번역"}
SAMPLE = "자막 자리입니다. 끌어서 옮기고, 휠로 크기를 바꾸세요"


def clock_text(sec):
    sec = max(0, int(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def parse_time(text):
    """'1:02:03', '62:03', '90' → 초. 못 읽으면 None"""
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        return None
    out = 0.0
    for p in parts:
        out = out * 60 + float(p)
    return out


def read_subs(path):
    path = Path(path)
    if path.suffix.lower() == ".json":
        return [c for c in json.loads(path.read_text(encoding="utf-8"))["cues"] if c.get("ko") or c.get("src")]
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    cues = []
    if str(path).lower().endswith(".srt"):
        t = r"(\d+):(\d+):(\d+)[,.](\d+)"
        for m in re.finditer(t + r"\s*-->\s*" + t + r"[^\n]*\n(.*?)(?=\n\s*\n|\Z)", text.replace("\r", ""), re.S):
            g = [int(x) for x in m.groups()[:8]]
            body = re.sub(r"<[^>]+>", "", m.group(9)).strip()
            if body:
                cues.append({"s": g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000,
                             "e": g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000, "ko": body})
    else:
        syncs = [(int(m.group(1)) / 1000, m.end()) for m in re.finditer(r"<SYNC\s+Start\s*=\s*\"?(\d+)[^>]*>", text, re.I)]
        starts = [m.start() for m in re.finditer(r"<SYNC\s", text, re.I)] + [len(text)]
        for i, (s, pos) in enumerate(syncs):
            body = re.sub(r"<br\s*/?>", "\n", text[pos:starts[i + 1]], flags=re.I)
            body = html.unescape(re.sub(r"<[^>]+>", "", body)).replace("\xa0", " ").strip()
            if body:
                cues.append({"s": s, "e": syncs[i + 1][0] if i + 1 < len(syncs) else s + 5, "ko": body})
    cues.sort(key=lambda c: c["s"])
    return cues


class Keys:
    """윈도우 전체에서 ← → 스페이스가 눌렸는지 본다 (다른 창이 앞에 있어도). 이 세 키 말고는 보지 않는다."""
    CODES = {0x25: "left", 0x27: "right", 0x20: "space"}

    def __init__(self):
        self.read, self.down = None, {}
        if os.name == "nt":
            try:
                import ctypes
                fn = ctypes.windll.user32.GetAsyncKeyState
                fn.argtypes, fn.restype = [ctypes.c_int], ctypes.c_short
                self.read = fn
            except Exception:
                pass

    def pressed(self):
        out = []
        for code, name in self.CODES.items():
            state = self.read(code) if self.read else 0
            now = bool(state & 0x8000)
            # 짧게 눌렀다 뗀 것도 놓치지 않게, 마지막 확인 뒤 눌린 적이 있는지(맨 아래 비트)도 본다
            if (now or state & 1) and not self.down.get(code):
                out.append(name)
            self.down[code] = now
        return out


class Clock:
    """영상 시간. 크롬이 알려 주면 그걸 따르고, 아니면 스스로 흐른다."""
    def __init__(self, port):
        self.port = port
        self.t, self.at, self.rate, self.playing = 0.0, time.monotonic(), 1.0, False
        self.auto, self.linked = True, False
        if port:
            threading.Thread(target=self._poll, daemon=True).start()

    def now(self):
        return self.t + ((time.monotonic() - self.at) * self.rate if self.playing else 0.0)

    def set(self, t=None, playing=None, rate=None):
        self.t = max(0.0, self.now() if t is None else t)
        self.at = time.monotonic()
        if playing is not None:
            self.playing = playing
        if rate is not None:
            self.rate = rate

    def _poll(self):
        url = f"http://127.0.0.1:{self.port}/float/clock"
        while True:
            linked = False
            try:
                req = urllib.request.Request(url, headers={"X-SmiAG-Local": "1"})
                with urllib.request.urlopen(req, timeout=2) as r:
                    c = json.loads(r.read().decode("utf-8"))
                linked = bool(c.get("fresh"))
                if linked and self.auto:
                    # 잔떨림으로 자막이 깜박이지 않게, 많이 어긋났을 때만 옮긴다
                    if c["playing"] != self.playing or c["rate"] != self.rate or abs(c["t"] - self.now()) > 0.15:
                        self.set(c["t"], c["playing"], c["rate"])
                elif self.linked and self.auto:
                    self.set(playing=False)          # 탭이 닫혔거나 영상이 사라짐
            except Exception:
                pass
            self.linked = linked
            time.sleep(0.2)


class App:
    def __init__(self, title, cues, offset=0.0, dur=0.0, port=None, show=""):
        self.cues, self.offset = cues, offset
        self.starts = [c["s"] for c in cues]
        self.dur = max(dur, cues[-1]["e"] if cues else 0)
        self.clock = Clock(port)
        self.shown = None
        self.drag = None

        self.root = tk.Tk()
        self.root.title("자막 창 - " + (title or ""))
        self.sw, self.sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        st = {"cx": self.sw // 2, "bottom": int(self.sh * 0.88), "size": max(18, self.sh // 32),
              "width": int(self.sw * 0.6), "shade": 45, "show": "ko", "cover": False, "rows": 2, "keys": True, "step": 10}
        try:
            saved = json.loads(STATE.read_text(encoding="utf-8"))
            st.update({k: saved[k] for k in st if k in saved})
        except Exception:
            pass
        if show in MODES:
            st["show"] = show
        if st["show"] not in MODES or not any(c.get("src") for c in cues):
            st["show"] = "ko"
        # 모니터 구성이 바뀌어도 화면 밖으로 사라지지 않게
        if os.name != "nt":
            st["cx"] = min(max(st["cx"], 50), self.sw - 50)
            st["bottom"] = min(max(st["bottom"], 60), self.sh)
        self.st = st
        fams = set(tkfont.families())
        fam = next((f for f in ("Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "NanumGothic") if f in fams), "TkDefaultFont")
        self.font = tkfont.Font(family=fam, size=-st["size"], weight="bold")

        self._panel(title)
        # 창 두 장을 겹친다: 뒤는 반투명한 검은 배경, 앞은 글자만. 그래서 배경을 옅게 해도 글자는 또렷하다
        self.back = tk.Toplevel(self.root, bg="#000000", cursor="fleur")
        self.win = tk.Toplevel(self.root)
        for w in (self.back, self.win):
            w.overrideredirect(True)
            w.attributes("-topmost", True)
        self.set_shade(st["shade"])
        self.cv = tk.Canvas(self.win, bg=KEY, highlightthickness=0, cursor="fleur")
        self.cv.pack(fill="both", expand=True)
        if os.name == "nt":
            self.win.attributes("-transparentcolor", KEY)
        for w in (self.back, self.cv):
            w.bind("<MouseWheel>", lambda e: self.resize(2 if e.delta > 0 else -2))
            w.bind("<Button-4>", lambda e: self.resize(2))
            w.bind("<Button-5>", lambda e: self.resize(-2))
            w.bind("<ButtonPress-1>", self.grab)
            w.bind("<B1-Motion>", self.move)
            w.bind("<ButtonRelease-1>", lambda e: self.save())
        if self.keys.read:                           # 스페이스가 초점 있는 단추를 한 번 더 누르지 않게
            for cls in ("Button", "Checkbutton"):
                self.root.bind_class(cls, "<Key-space>", lambda e: "break")
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.tick()
        self.lift()

    # ── 조작 창 ──
    def _panel(self, title):
        r = self.root
        r.resizable(False, False)
        r.attributes("-topmost", True)
        pad = {"padx": 3, "pady": 3}
        self.hand = []
        tk.Label(r, text=(title or "자막")[:48], anchor="w").grid(row=0, column=0, columnspan=6, sticky="we", padx=8, pady=(8, 0))
        self.status = tk.Label(r, anchor="w", fg="#2f5fd0")
        self.status.grid(row=1, column=0, columnspan=6, sticky="we", padx=8)
        self.bar = tk.Scale(r, from_=0, to=max(1, int(self.dur)), orient="horizontal", showvalue=False, length=390)
        self.bar.grid(row=2, column=0, columnspan=6, sticky="we", padx=8)
        self.bar.bind("<ButtonPress-1>", lambda e: setattr(self, "sliding", True))
        self.bar.bind("<ButtonRelease-1>", self.slid)
        self.sliding = False

        f = tk.Frame(r)
        f.grid(row=3, column=0, columnspan=6, sticky="we", padx=5)
        self.btn_play = tk.Button(f, width=8, command=self.toggle)
        self.btn_play.pack(side="left", **pad)
        for d in (-10, -1, 1, 10):
            b = tk.Button(f, text=f"{d:+d}초", command=lambda d=d: self.manual(self.clock.now() + d))
            b.pack(side="left", **pad)
            self.hand.append(b)
        self.entry = tk.Entry(f, width=8, justify="center")
        self.entry.pack(side="left", **pad)
        self.entry.bind("<Return>", lambda e: self.goto())
        tk.Button(f, text="이동", command=self.goto).pack(side="left", **pad)

        f = tk.Frame(r)
        f.grid(row=4, column=0, columnspan=6, sticky="we", padx=5)
        tk.Label(f, text="싱크").pack(side="left", **pad)
        for d in (-0.5, -0.1):
            tk.Button(f, text=f"{d:+.1f}", command=lambda d=d: self.shift(d)).pack(side="left", **pad)
        self.lab_off = tk.Label(f, width=7)
        self.lab_off.pack(side="left")
        for d in (0.1, 0.5):
            tk.Button(f, text=f"{d:+.1f}", command=lambda d=d: self.shift(d)).pack(side="left", **pad)
        tk.Label(f, text="배속").pack(side="left", padx=(12, 3))
        self.rate = tk.StringVar(value="1.0")
        tk.OptionMenu(f, self.rate, "0.5", "0.75", "1.0", "1.25", "1.5", "2.0", command=self.set_rate).pack(side="left")

        f = tk.Frame(r)
        f.grid(row=5, column=0, columnspan=6, sticky="we", padx=5, pady=(0, 8))
        tk.Label(f, text="글자").pack(side="left", **pad)
        tk.Button(f, text="작게", command=lambda: self.resize(-3)).pack(side="left", **pad)
        tk.Button(f, text="크게", command=lambda: self.resize(3)).pack(side="left", **pad)
        tk.Label(f, text="폭").pack(side="left", padx=(10, 3))
        tk.Button(f, text="좁게", command=lambda: self.widen(-80)).pack(side="left", **pad)
        tk.Button(f, text="넓게", command=lambda: self.widen(80)).pack(side="left", **pad)
        self.btn_auto = tk.Button(f, text="영상에 맞추기", command=self.go_auto)
        self.btn_auto.pack(side="left", **pad)

        f = tk.Frame(r)
        f.grid(row=6, column=0, columnspan=6, sticky="we", padx=5, pady=(0, 8))
        tk.Label(f, text="검은 배경  투명").pack(side="left", **pad)
        self.shade = tk.Scale(f, from_=0, to=100, orient="horizontal", showvalue=False, length=230,
                              command=lambda v: self.set_shade(int(float(v))))
        self.shade.set(self.st["shade"])
        self.shade.bind("<ButtonRelease-1>", lambda e: self.save())
        self.shade.pack(side="left", **pad)
        tk.Label(f, text="진하게").pack(side="left", **pad)

        f = tk.Frame(r)
        f.grid(row=7, column=0, columnspan=6, sticky="we", padx=5, pady=(0, 8))
        self.mode = tk.StringVar(value=MODES[self.st["show"]])
        m = tk.OptionMenu(f, self.mode, *MODES.values(), command=self.set_mode)
        m.pack(side="left", **pad)
        if not any(c.get("src") for c in self.cues):
            m.config(state="disabled")
        self.cover = tk.BooleanVar(value=self.st["cover"])
        tk.Checkbutton(f, text="영상 속 자막 가리기", variable=self.cover, command=self.set_cover).pack(side="left", **pad)
        tk.Label(f, text="높이").pack(side="left")
        tk.Button(f, text="−", command=lambda: self.set_rows(-0.25)).pack(side="left", **pad)
        tk.Button(f, text="+", command=lambda: self.set_rows(0.25)).pack(side="left", **pad)

        f = tk.Frame(r)
        f.grid(row=8, column=0, columnspan=6, sticky="we", padx=5, pady=(0, 8))
        self.keys = Keys()
        self.use_keys = tk.BooleanVar(value=self.st["keys"])
        self.chk_keys = tk.Checkbutton(f, text="키보드 ← → 로 함께 이동 (스페이스: 멈춤)", variable=self.use_keys, command=self.set_keys)
        self.chk_keys.pack(side="left", **pad)
        self.step = tk.StringVar(value=f"{self.st['step']}초")
        tk.OptionMenu(f, self.step, "5초", "10초", "15초", "30초", command=self.set_keys).pack(side="left")
        # 영상을 따라가는 동안에는 쓸 일이 없는 단추들
        self.hand = [self.btn_play, self.bar, self.entry] + self.hand

    def following(self):
        return self.clock.auto and self.clock.linked

    def manual(self, t=None, playing=None):
        """손으로 옮기기. 영상을 따라가는 중에는 쓰지 않는다. 나중에 영상이 잡히면 저절로 다시 따라간다."""
        if not self.following():
            self.clock.set(t, playing)

    def set_keys(self, *_):
        self.st["keys"], self.st["step"] = self.use_keys.get(), int(self.step.get()[:-1])
        self.save()

    def on_keys(self):
        names = self.keys.pressed()                  # 늘 읽어서 밀린 눌림을 비운다
        if not self.st["keys"] or self.following() or self.root.focus_get() is self.entry:
            return
        for n in names:
            if n == "space":
                self.manual(playing=not self.clock.playing)
            else:
                self.manual(self.clock.now() + (self.st["step"] if n == "right" else -self.st["step"]))

    def toggle(self):
        self.manual(playing=not self.clock.playing)

    def goto(self):
        t = parse_time(self.entry.get())
        if t is not None:
            self.manual(t)
        self.root.focus_set()

    def slid(self, _):
        self.sliding = False
        self.manual(float(self.bar.get()))

    def shift(self, d):
        self.offset = round(self.offset + d, 1)

    def set_rate(self, v):
        if not self.following():
            self.clock.set(rate=float(v))

    def go_auto(self):
        self.clock.auto = not self.clock.auto

    def set_mode(self, label):
        self.st["show"] = next(k for k, v in MODES.items() if v == label)
        self.shown = None
        self.save()

    def set_cover(self):
        """가리기: 크기가 늘 같은 상자를 대사가 없을 때도 띄워 둔다. 켜면 배경도 완전히 검게 한다."""
        self.st["cover"] = self.cover.get()
        self.shade.set(100 if self.st["cover"] else 45)
        self.redraw()

    def set_rows(self, d):
        self.st["rows"] = max(1, min(6, self.st["rows"] + d))
        self.redraw()

    def set_shade(self, v):
        self.st["shade"] = v
        if hasattr(self, "back"):
            # 완전히 0 이면 마우스로 잡을 수 없어서, 눈에 안 보일 만큼만 남긴다
            self.back.attributes("-alpha", max(0.01, v / 100))

    def resize(self, d):
        self.st["size"] = max(12, min(160, self.st["size"] + d))
        self.font.configure(size=-self.st["size"])
        self.redraw()

    def widen(self, d):
        self.st["width"] = max(200, min(self.sw, self.st["width"] + d))
        self.redraw()

    # ── 자막 창 ──
    def grab(self, e):
        self.drag = (e.x_root - self.st["cx"], e.y_root - self.st["bottom"])

    def move(self, e):
        if self.drag:
            self.st["cx"], self.st["bottom"] = e.x_root - self.drag[0], e.y_root - self.drag[1]
            self.position()

    def position(self):
        w, h = self.wh
        x, y = int(self.st["cx"] - w / 2), int(self.st["bottom"] - h)
        for win in (self.back, self.win):
            win.geometry(f"{w}x{h}+{x}+{y}")

    def redraw(self):
        self.draw(self.shown or "")
        self.save()

    def draw(self, text):
        cv, size = self.cv, self.st["size"]
        cv.delete("all")
        if not text and not self.st["cover"]:
            self.win.withdraw()
            self.back.withdraw()
            return
        pad, edge = max(6, size // 3), max(1, size // 16)
        opt = {"text": text, "font": self.font, "width": self.st["width"], "justify": "center", "anchor": "nw"}
        probe = cv.create_text(0, 0, **opt)
        x0, y0, x1, y1 = cv.bbox(probe) or (0, 0, 0, 0)
        cv.delete(probe)
        tw, th = x1 - x0, y1 - y0
        self.wh = (tw + pad * 2, th + pad)
        if self.st["cover"]:
            self.wh = (self.st["width"] + pad * 2, max(th, int(self.font.metrics("linespace") * self.st["rows"])) + pad)
        ox, oy = (self.wh[0] - tw) // 2 - x0, (self.wh[1] - th) // 2 - y0
        for dx in (-edge, 0, edge):
            for dy in (-edge, 0, edge):
                if dx or dy:
                    cv.create_text(ox + dx, oy + dy, fill="#000000", **opt)
        cv.create_text(ox, oy, fill="#ffffff", **opt)
        self.position()
        if self.win.state() != "normal":
            self.back.deiconify()
            self.win.deiconify()
            self.stack()

    def cue_at(self, t):
        i = bisect.bisect_right(self.starts, t) - 1
        if i < 0 or t >= self.cues[i]["e"]:
            return ""
        ko, src = self.cues[i].get("ko") or "", self.cues[i].get("src") or ""
        if self.st["show"] == "src":
            return src or ko
        if self.st["show"] == "both" and src and ko and src != ko:
            return src + "\n" + ko
        return ko or src

    def tick(self):
        self.on_keys()
        c = self.clock
        t = c.now()
        text = self.cue_at(t - self.offset)
        if not text and not c.playing:
            text = SAMPLE
        if text != self.shown:
            self.shown = text
            self.draw(text)
        if not self.sliding:
            self.bar.set(int(t))
        self.btn_play.config(text="멈춤" if c.playing else "시작")
        self.lab_off.config(text=f"{self.offset:+.1f}초")
        if c.auto and c.linked:
            s = "영상에 저절로 맞추는 중"
        elif c.auto:
            s = "영상을 못 찾음. 영상과 동시에 '시작'을 누르세요" if self.clock.port else "영상과 동시에 '시작'을 누르세요"
        else:
            s = "손으로 맞추는 중"
        self.status.config(text=f"{clock_text(t)} / {clock_text(self.dur)} · {s}")
        self.btn_auto.config(state="normal" if c.linked else "disabled", text="손으로 맞추기" if c.auto and c.linked else "영상에 맞추기")
        for w in self.hand:
            w.config(state="disabled" if self.following() else "normal")
        self.root.after(50, self.tick)

    def lift(self):
        if self.win.state() == "normal":
            self.stack()                             # 전체화면 영상 뒤로 밀리지 않게
        self.root.after(1500, self.lift)

    def stack(self):
        for w in (self.back, self.win):              # 글자 창이 늘 배경 위에 오게
            w.attributes("-topmost", True)
            w.lift()

    def save(self):
        try:
            STATE.write_text(json.dumps(self.st), encoding="utf-8")
        except OSError:
            pass

    def quit(self):
        self.save()
        self.root.destroy()


def main():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    args = sys.argv[1:]
    if args[:1] == ["--json"]:
        p = Path(args[1])
        d = json.loads(p.read_text(encoding="utf-8"))
        try:
            p.unlink()
        except OSError:
            pass
        app = App(d.get("title"), d["cues"], float(d.get("offset") or 0), float(d.get("dur") or 0), int(d["port"]), d.get("show") or "")
    else:
        path = args[0] if args else None
        root = tk.Tk()
        root.withdraw()
        if not path:
            subs = HERE / "subs"
            path = filedialog.askopenfilename(title="띄울 자막 고르기", initialdir=str(subs if subs.is_dir() else Path.home()),
                                              filetypes=[("자막 파일", "*.json *.smi *.srt"), ("모든 파일", "*.*")])
        if not path:
            return
        # 우리가 만든 자막이면 원문까지 든 파일을 대신 쓴다
        both = HERE / "subs" / (Path(path).stem + ".json")
        if both.exists() and Path(path).suffix.lower() == ".smi" and b"[SmiAG]" in Path(path).read_bytes()[:4000]:
            path = both
        try:
            cues = read_subs(path)
        except (OSError, ValueError, KeyError, TypeError):
            cues = []
        if not cues:
            messagebox.showerror("자막 창", "이 파일에서 자막을 읽지 못했습니다.")
            return
        root.destroy()
        app = App(Path(path).stem, cues)
    app.root.mainloop()


if __name__ == "__main__":
    main()
