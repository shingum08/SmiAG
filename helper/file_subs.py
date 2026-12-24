#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""가지고 있는 영상 파일로 자막(.smi)을 만들어 영상 옆에 저장한다."""
import json
import os
import sys
import time
import urllib.error
import urllib.request

import server as S

VIDEO = "*.mp4 *.mkv *.avi *.wmv *.mov *.ts *.m2ts *.webm *.flv *.m4v *.mpg *.mpeg *.mp3 *.m4a *.wav"
STAGE = {"queued": "차례 대기", "download": "1/3 소리 꺼내기", "stt": "2/3 받아쓰기", "translate": "3/3 번역"}


def pick_files():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        got = filedialog.askopenfilenames(title="자막을 만들 영상 고르기",
                                          filetypes=[("영상 파일", VIDEO), ("모든 파일", "*.*")])
        root.destroy()
        return list(got)
    except Exception as e:
        print("파일 고르는 창을 열지 못했습니다. 영상 파일을 이 bat 파일 위로 끌어다 놓아 주세요.", e)
        return []


class Remote:
    """start.bat 이 켜져 있으면 그쪽에 맡긴다 (그래픽카드 메모리를 두 번 쓰지 않게)."""
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, path, body=None):
        req = urllib.request.Request(
            self.base + path, data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"X-SmiAG-Local": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def submit(self, p):
        try:
            return self.call("/files", p)["id"]
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                raise S.JobError("켜져 있는 start.bat 이 예전 버전입니다. 그 창을 닫고 다시 해 주세요.")
            raise

    def view(self, jid):
        return self.call("/jobs/" + jid)


class Local:
    def __init__(self, cfg):
        S.setup_nvidia_dlls()
        self.eng = S.Engine(cfg)
        ok, msg = self.eng.tr.ensure()
        if not ok:
            print("주의:", msg)

    def submit(self, p):
        return self.eng.submit("file", p).id

    def view(self, jid):
        return self.eng.jobs[jid].view()


def main():
    for s in (sys.stdout, sys.stdin):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    S.disable_quick_edit()
    files = [os.path.abspath(f) for f in (sys.argv[1:] or pick_files())]
    for f in files:
        if not os.path.isfile(f):
            print("건너뜀(파일을 찾지 못함):", f)
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        print("만들 영상이 없습니다.")
        return 1
    print(f"영상 {len(files)}개의 자막을 만듭니다.")
    try:
        notes = input("인물 관계나 말투 메모 (없으면 그냥 Enter): ").strip()
    except EOFError:
        notes = ""

    cfg = S.load_config()
    try:
        remote = Remote(int(cfg["port"]))
        remote.call("/health")
        runner = remote
        print("켜져 있는 도우미에 맡깁니다.")
    except Exception:
        runner = Local(cfg)
    bad = 0
    for n, f in enumerate(files, 1):
        name = os.path.basename(f)
        print(f"\n[{n}/{len(files)}] {name}")
        try:
            jid = runner.submit({"path": f, "title": os.path.splitext(name)[0], "lang": cfg["file_lang"],
                                 "tone": cfg["file_tone"], "target": cfg["file_target"], "notes": notes, "skip_interj": True})
            last = ""
            while True:
                v = runner.view(jid)
                if v["state"] in ("done", "error", "cancelled"):
                    break
                line = f"  {STAGE.get(v['state'], '')} {v['pct']:.0f}%  {v['text']}"
                if line != last:
                    print("\r" + line.ljust(70), end="", flush=True)
                    last = line
                time.sleep(1)
            print()
            if v["state"] != "done":
                raise S.JobError(v["text"])
            r = v["result"]
            if not r["cues"]:
                print("  말소리를 찾지 못해 자막을 만들지 않았습니다.")
            for s in r.get("saved", []):
                print("  저장:", s)
            if r.get("warn"):
                bad += 1
                print("  주의:", r["warn"].replace("'번역 다시 하기'를 누르세요", "다시 만들어 주세요"))
        except Exception as e:
            bad += 1
            print("  실패:", e)
    print("\n끝났습니다." + (f" (문제 {bad}건)" if bad else " 플레이어에서 영상을 열면 자막이 붙습니다."))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
