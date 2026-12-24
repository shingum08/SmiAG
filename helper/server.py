#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
자막 도우미 (PC 안에서만 동작)

크롬 확장 프로그램이 영상 링크를 보내면
  1) 링크에서 소리만 받아 오고 (yt-dlp)
  2) 받아 적고 (faster-whisper)
  3) 대본 전체를 보고 한국어로 번역해서 (Ollama 로컬 모델)
시간이 붙은 자막을 돌려준다. 127.0.0.1 에서만 듣고, 확장 프로그램 요청만 받는다.
"""
import gc
import glob
import hashlib
import json
import os
import queue
import re
import shutil
import site
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

VERSION = "0.7.0"
SR = 16000
HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "port": 8765,
    # 받아쓰기
    "whisper_model": "large-v3-turbo",   # 더 정확하게: "large-v3" (느림) / 가볍게: "medium", "small"
    "whisper_device": "cuda",            # 그래픽카드가 안 잡히면 자동으로 cpu 로 내려감
    "whisper_compute": "int8",           # GTX 16xx 계열은 float16 이 불안정해서 int8
    "whisper_cpu_model": "small",
    "beam_size": 5,
    "catch_whispers": True,              # 귓속말·흘리는 말까지 (작은 소리를 키우고, 놓친 곳을 한 번 더 듣는다)
    # 번역
    "ollama_url": "http://127.0.0.1:11434",
    "translate_model": "hf.co/TrevorJS/gemma-4-E4B-it-uncensored-GGUF:Q4_K_M",
    "translate_num_ctx": 4096,
    "context_lines": 12,
    "unload_between_stages": True,       # 6GB 카드: 받아쓰기와 번역이 메모리를 번갈아 쓴다
    # 기타
    "max_hours": 4,
    "save_files": True,                  # helper/subs 폴더에 .smi / .srt 도 같이 저장
    # 가진 영상 파일로 만들 때
    "file_lang": "auto",                 # ja / en / es ... 로 정해 두면 더 정확
    "file_target": "ko",                 # 번역할 언어 ko / en / ja / es ...
    "file_tone": "auto",                 # auto / banmal / jondaet
    "cache_transcripts": True,           # 받아쓴 글을 helper/cache 에 두고, 다시 만들 때 번역만 한다
    "file_srt": False,                   # .smi 와 함께 .srt 도 만들지
    "keep_media": False,                 # 받아 온 소리 파일을 끝나고 남길지
}

LANG_NAMES = {
    "ja": "일본어", "en": "영어", "es": "스페인어", "zh": "중국어", "fr": "프랑스어",
    "de": "독일어", "pt": "포르투갈어", "it": "이탈리아어", "ru": "러시아어", "ko": "한국어",
}


def fmt_clock(sec):
    sec = int(sec)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    p = Path(os.environ.get("LIVESUB_CONFIG") or HERE / "config.json")
    if p.exists():
        try:
            user = json.loads(p.read_text(encoding="utf-8"))
            cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
        except Exception as e:
            log("config.json 을 읽지 못해 기본값으로 갑니다:", e)
    return cfg


def setup_nvidia_dlls():
    """윈도우: pip 로 깐 cuBLAS / cuDNN DLL 을 찾을 수 있게 경로에 넣는다."""
    if os.name != "nt":
        return
    roots = set()
    try:
        roots.update(site.getsitepackages())
    except Exception:
        pass
    try:
        roots.add(site.getusersitepackages())
    except Exception:
        pass
    for sp in roots:
        for sub in ("bin", "lib"):
            for d in glob.glob(os.path.join(sp, "nvidia", "*", sub)):
                if os.path.isdir(d):
                    os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                    try:
                        os.add_dll_directory(d)
                    except Exception:
                        pass


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


# ───────────────────────── 받아쓰기 ─────────────────────────

HALLUCINATIONS = [
    "ご視聴ありがとうございました", "ご視聴ありがとうございます", "チャンネル登録", "最後までご視聴",
    "字幕は", "字幕 by", "thanks for watching", "thank you for watching", "please subscribe",
    "subtitles by", "amara.org", "gracias por ver", "suscríbete", "subtítulos realizados",
]

_JA_NOISE = re.compile(r"[ーｰ〜~…・、。，,．.！？!?\s　♡♥「」『』（）()]+")
_JA_INTERJ = re.compile(
    r"(?:[あぁアァ]+|[んンっッ]+|[はハ][あぁアァっッ]+|[うウ][っッぅゥ]+|[ふフ][ぅうっッ]+"
    r"|[おオぉォ]{2,}|[ひヒ][ぃいっッ]+|[えエぇェ]{3,}っ*)+"
)
_LATIN_INTERJ = re.compile(
    r"(?:\W|\b(?:a+h+|o+h+|u+h+|u+m+|m+h*m+|h+m+|ha+h*|o+o+h+|u+g+h+|a+y+|e+h+|a+a+)\b)+", re.I
)


def is_interjection(text, lang):
    t = (text or "").strip()
    if not t:
        return True
    if lang in ("ja", "zh", "ko"):
        core = _JA_NOISE.sub("", t)
        return (not core) or _JA_INTERJ.fullmatch(core) is not None
    return _LATIN_INTERJ.fullmatch(t) is not None


def looks_hallucinated(text):
    t = (text or "").strip().lower()
    if not t:
        return True
    if any(h in t for h in HALLUCINATIONS):
        return True
    return False


def collapse_repeats(text):
    """같은 말이 끝없이 되풀이되면 세 번으로 줄인다 (받아쓰기가 헛도는 경우)."""
    return re.sub(r"(.{1,10}?)\1{4,}", r"\1\1\1", text)


_JA_BREAK = re.compile(r"(けど|から|ので|のに|たら|れば|って|ては|では|には|とは|です|ます|ました|よね|[はがをにでねよなわ])$")


def split_bonus(a, b, lang):
    """a 와 b 사이가 끊어도 되는 자리인가 (점수). 단어 한가운데는 크게 깎는다."""
    if a[-1:] in "。？！?!.":
        return 4.0
    if a[-1:] in "、,，;:":
        return 2.5
    if lang not in ("ja", "zh"):
        return 0.0
    if _HAN.match(b[:1] or " ") and _JA_BREAK.search(a[-3:]):
        return 1.0
    return -3.0


def split_words(words, lang, max_dur=8.0):
    """긴 대사를 자막 한 줄 길이로 나눈다. words: [(start, end, text)]"""
    max_chars = 48 if lang in ("ja", "zh", "ko") else 90
    text = "".join(w[2] for w in words).strip()
    dur = words[-1][1] - words[0][0]
    if len(words) < 2 or (dur <= max_dur and len(text) <= max_chars):
        return [words]
    mid = (words[0][0] + words[-1][1]) / 2
    best, best_score = None, None
    for i in range(len(words) - 1):
        gap = words[i + 1][0] - words[i][1]
        left = "".join(w[2] for w in words[max(0, i - 3): i + 1]).rstrip()
        bonus = split_bonus(left, words[i + 1][2].lstrip(), lang)
        if gap >= 0.3:
            bonus = max(bonus, 2.0)
        score = bonus + min(gap, 1.0) * 2 - abs(words[i][1] - mid) / max(dur, 0.1) * 2
        if best_score is None or score > best_score:
            best, best_score = i, score
    if best_score < -2 and dur <= max_dur * 1.6 and len(text) <= max_chars * 1.6:
        return [words]                   # 마땅히 끊을 자리가 없으면 조금 길어도 그대로 둔다
    return split_words(words[: best + 1], lang, max_dur) + split_words(words[best + 1:], lang, max_dur)


# 소리만 있는 곳에서 모델이 버릇처럼 지어내는 말. 2차 확인에서만 버린다
STOCK_PHRASES = re.compile(
    r"(ありがとうございま(す|した)|ありがとう|さよう?なら|おやすみなさい|お疲れ様でした|お?はい|どうも|はい|ええ|うん|"
    r"いい(です)?(ね|よ)?|よいしょ|バイバイ|thank you|thanks|bye|okay|ok|yes|you|so|gracias|adiós|sí|bueno)", re.I)


def is_stock(text):
    return STOCK_PHRASES.fullmatch(re.sub(r"[\s、。，．,.！!？?…ー〜~]+", "", text)) is not None or \
        STOCK_PHRASES.fullmatch(text.strip(" .!?")) is not None


def level_audio(audio):
    """작은 소리(귓속말)를 키워 말소리 크기를 고르게 한다. 실패하면 원래 소리를 쓴다."""
    ff = ffmpeg_exe()
    if not ff or len(audio) < SR:
        return audio
    r = subprocess.run([ff, "-nostdin", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
                        "-af", "highpass=f=80,dynaudnorm=f=300:g=9:m=30:p=0.7:t=0.001",
                        "-f", "f32le", "-ar", str(SR), "-ac", "1", "pipe:1"],
                       input=audio.astype(np.float32).tobytes(), capture_output=True)
    out = np.frombuffer(r.stdout, dtype=np.float32)
    if r.returncode != 0 or abs(len(out) - len(audio)) > SR // 10:
        log("소리 고르기 실패(원래 소리로 진행)")
        return audio
    return out


def missed_spans(audio, spans):
    """글이 안 나온 곳 가운데 소리가 있는 구간 [(시작 초, 끝 초)]. spans: 이미 글이 나온 구간"""
    h = SR // 10
    n = len(audio) // h
    if n < 10:
        return []
    db = 20 * np.log10(np.sqrt(np.mean(np.square(audio[: n * h].reshape(n, h)), axis=1)) + 1e-6)
    on = db > max(float(np.percentile(db, 10)) + 6, -58)
    for s, e in spans:
        on[max(0, int(s * 10) - 3): int(e * 10) + 3] = False
    out, i = [], 0
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = last = i
        while j < n and j - last <= 7 and j - i < 250:
            if on[j]:
                last = j
            j += 1
        if last - i >= 12:                       # 1.2초가 안 되는 조각은 지어내기 쉬워 뺀다
            out.append((max(0.0, i / 10 - 0.2), min(n / 10, last / 10 + 0.3)))
        i = j
    return out


class Stt:
    def __init__(self, cfg):
        self.cfg = cfg
        self.model = None
        self.device = None
        self.name = None

    def load(self):
        if self.model is not None:
            try:
                if not self.model.model.model_is_loaded:
                    self.model.model.load_model()
            except Exception:
                pass
            return
        from faster_whisper import WhisperModel
        c = self.cfg
        name, dev, ct = c["whisper_model"], c["whisper_device"], c["whisper_compute"]
        log(f"받아쓰기 모델 준비: {name} ({dev}, {ct}) — 처음에는 내려받느라 몇 분 걸립니다")
        try:
            m = WhisperModel(name, device=dev, compute_type=ct)
            # 그래픽카드 라이브러리가 없으면 여기서 드러난다
            list(m.transcribe(np.zeros(SR, dtype=np.float32), language="en")[0])
            self.model, self.device, self.name = m, dev, name
        except Exception as e:
            if dev == "cpu":
                raise
            log("그래픽카드로 받아쓰기를 못 켰습니다 →", str(e).splitlines()[0][:200])
            log(f"CPU 로 내려갑니다 ({c['whisper_cpu_model']}). 느리고 덜 정확합니다. README 의 '그래픽카드가 안 잡힐 때' 참고.")
            m = WhisperModel(c["whisper_cpu_model"], device="cpu", compute_type="int8")
            self.model, self.device, self.name = m, "cpu", c["whisper_cpu_model"]
        log(f"받아쓰기 준비 완료: {self.name} / {self.device}")

    def unload(self):
        if self.model is None or self.device != "cuda":
            return
        try:
            self.model.model.unload_model()
        except Exception as e:
            log("받아쓰기 모델 내리기 실패(무시):", e)
        gc.collect()

    def speech_gaps(self, audio):
        """말소리 사이 빈 구간 [(start, end)] (샘플 단위)."""
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        ts = get_speech_timestamps(
            audio, VadOptions(min_silence_duration_ms=250, speech_pad_ms=60))
        gaps, prev = [], 0
        for t in ts:
            if t["start"] > prev:
                gaps.append((prev, t["start"]))
            prev = t["end"]
        if prev < len(audio):
            gaps.append((prev, len(audio)))
        return gaps

    def transcribe(self, audio, lang, should_stop=lambda: False, on_time=lambda s: None):
        """audio: float32 16k. 돌려줌: ([(start_s, end_s, text)], 언어, 확률)"""
        boost = bool(self.cfg.get("catch_whispers", True))
        loud = level_audio(audio) if boost else audio
        vad = dict(threshold=0.15, min_silence_duration_ms=400, speech_pad_ms=300) if boost else \
            dict(min_silence_duration_ms=400, speech_pad_ms=200)
        segs, info = self.model.transcribe(
            loud,
            language=lang,
            beam_size=int(self.cfg["beam_size"]),
            condition_on_previous_text=False,   # 소리만 나는 구간에서 같은 말을 되풀이하는 것을 막는다
            vad_filter=True,
            vad_parameters=vad,
            word_timestamps=True,
            hallucination_silence_threshold=2.0,
            language_detection_segments=3,
        )
        use_lang = lang or info.language
        out = self._collect(segs, use_lang, should_stop, on_time)
        if boost and not should_stop():
            found = 0
            for a, b in missed_spans(audio, [(s, e) for s, e, _ in out]):
                if should_stop():
                    break
                part, _ = self.model.transcribe(
                    loud[int(a * SR): int(b * SR)], language=use_lang, beam_size=int(self.cfg["beam_size"]),
                    condition_on_previous_text=False, vad_filter=False, word_timestamps=True)
                for s, e, t in self._collect(part, use_lang, should_stop, lambda x: None, strict=True):
                    out.append((a + s, a + e, t))
                    found += 1
            out.sort(key=lambda c: c[0])
            if found:
                log(f"  놓친 곳에서 {found}줄 더 찾음")
        return out, info.language, info.language_probability

    @staticmethod
    def _collect(segs, use_lang, should_stop, on_time, strict=False):
        out = []
        for s in segs:
            if should_stop():
                break
            on_time(s.end)
            text = (s.text or "").strip()
            if not text or looks_hallucinated(text):
                continue
            if s.no_speech_prob > 0.7 and s.avg_logprob < -0.5:
                continue
            if s.avg_logprob < (-0.65 if strict else -1.3):
                continue
            if strict and (is_stock(text) or s.compression_ratio > 2.2):
                continue
            words = [(w.start, w.end, w.word) for w in (s.words or [])]
            if not words:
                out.append((s.start, s.end, collapse_repeats(text)))
                continue
            for part in split_words(words, use_lang):
                t = collapse_repeats("".join(w[2] for w in part).strip())
                if t:
                    out.append((part[0][0], part[-1][1], t))
        return out


# ───────────────────────── 번역 ─────────────────────────

class OllamaError(Exception):
    pass


class Translator:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = cfg["ollama_url"].rstrip("/")
        self.model = cfg["translate_model"]

    def _post(self, path, body, timeout=180):
        req = urllib.request.Request(
            self.url + path, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 404:
                raise OllamaError(f"번역 모델 '{self.model}' 이 없습니다. 명령 창에서: ollama pull {self.model}")
            raise OllamaError(f"번역 프로그램 오류 {e.code}: {detail}")
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise OllamaError("번역 프로그램(Ollama)에 연결하지 못했습니다. Ollama 가 켜져 있는지 확인하세요.")

    def check(self):
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=4) as r:
                tags = json.loads(r.read().decode("utf-8"))
        except Exception:
            return False, "Ollama 가 꺼져 있습니다"
        names = [m.get("name", "") for m in tags.get("models", [])]
        want = self.model if ":" in self.model else self.model + ":latest"
        if want in names or self.model in names:
            return True, "준비됨"
        return False, f"모델이 없습니다 → ollama pull {self.model}"

    def chat(self, messages, num_predict=140, temperature=0.2):
        body = {
            "model": self.model, "messages": messages, "stream": False, "keep_alive": "10m", "think": False,
            "options": {"temperature": temperature, "top_p": 0.9, "num_predict": num_predict,
                        "num_ctx": int(self.cfg["translate_num_ctx"])},
        }
        try:
            r = self._post("/api/chat", body, timeout=600)
        except OllamaError as e:
            if "think" not in str(e):
                raise
            body.pop("think")                 # '생각' 설정을 모르는 모델
            r = self._post("/api/chat", body, timeout=600)
        return (r.get("message") or {}).get("content", "")

    def ensure(self):
        """번역 모델이 없으면 받아 온다. 돌려줌: (준비됨, 안내)"""
        ok, msg = self.check()
        if ok or "ollama pull" not in msg:
            return ok, msg
        log(f"번역 모델을 처음 받습니다(약 5GB): {self.model}")
        try:
            req = urllib.request.Request(self.url + "/api/pull", data=json.dumps({"model": self.model}).encode(),
                                         headers={"Content-Type": "application/json"})
            shown = -1
            with urllib.request.urlopen(req, timeout=600) as r:
                for line in r:
                    d = json.loads(line or b"{}")
                    if d.get("error"):
                        return False, "모델을 받지 못했습니다: " + d["error"]
                    if (d.get("total") or 0) > 1e8:
                        pct = int(d.get("completed", 0) * 100 / d["total"])
                        if pct // 5 != shown // 5:
                            shown = pct
                            log(f"  받는 중 {pct}%")
        except Exception as e:
            return False, f"모델을 받지 못했습니다: {e}"
        return self.check()

    def unload(self):
        try:
            self._post("/api/generate", {"model": self.model, "keep_alive": 0}, timeout=20)
        except Exception:
            pass


TONE_RULES = {
    "auto": "원문이 정중한 말이면 존댓말(~요), 보통 말이면 반말로 옮긴다. 구분이 없는 언어면 인물 관계에 맞추고, "
            "같은 사람의 말투를 이유 없이 바꾸지 않는다.",
    "banmal": "반말로 통일한다. 원문이 분명히 정중한 말일 때만 존댓말(~요)을 쓴다.",
    "jondaet": "모든 줄을 존댓말(~요)로 통일한다.",
}
BATCH = 12
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_HANGUL = re.compile(r"[가-힣]")
_JA_POLITE = re.compile(r"(です|ます|ました|ません|ましょう|でしょう|ください|下さい|なさい(?!よ)|ございます|すみません|どうぞ)")


def tone_tag(src, lang, tone):
    """일본어는 말끝으로 존대/반말을 확실히 알 수 있으니 줄마다 표시해 준다."""
    if lang != "ja" or tone != "auto":
        return ""
    return "(존댓말) " if _JA_POLITE.search(src) else "(반말) "


_KO_POLITE = re.compile(r"(요|죠|니다|니까|시오)[\s.?!~…,]*$")


def fix_tone(tr, src_name, src, ko, tag):
    """원문은 존댓말인데 반말로 나왔거나 그 반대면, 말투만 한 번 고쳐 본다."""
    want = tag.startswith("(존댓말)")
    if not tag or bool(_KO_POLITE.search(ko)) == want or len(ko) < 4:
        return ko
    how = "존댓말(~요)" if want else "반말"
    out = tr.chat([{"role": "user", "content":
                    f"아래 한국어 자막을 뜻은 그대로 두고 말투만 {how}로 바꿔라. 바꾼 문장 한 줄만 출력한다.\n\n{ko}"}], 100)
    new = clean_line((out.strip().splitlines() or [""])[0])
    return new if good_ko(new, src) and bool(_KO_POLITE.search(new)) == want else ko


def clean_line(out):
    t = (out or "").replace("**", "").replace("*", "").strip()
    t = re.sub(r"^\((존댓말|반말)\)\s*", "", t)
    t = re.sub(r"^(번역|한국어|자막|대사)\s*[:：]\s*", "", t)
    return t.strip().strip("\"'“”‘’「」『』").strip()


def good_out(text, src, target):
    """good_ko 의 다른 언어판. 글자 종류만 봐도 엉뚱한 언어로 나온 것은 대부분 걸러진다."""
    if target == "ko":
        return good_ko(text, src)
    if not text or _HANGUL.search(text) or len(text) > max(80, len(src) * 6):
        return False
    if target == "ja":
        return bool(_KANA.search(text) or _HAN.search(text)) or not re.search(r"[^\W\d_]", text)
    if _KANA.search(text) or (target != "zh" and _HAN.search(text)):
        return False
    return target != "zh" or bool(_HAN.search(text)) or not re.search(r"[^\W\d_]", text)


def good_ko(ko, src):
    """번역다운가: 한글이 있고, 원문 글자가 남지 않았고, 터무니없이 길지 않다."""
    if not ko or _KANA.search(ko) or _HAN.search(ko):
        return False
    if not _HANGUL.search(ko) and re.search(r"[^\W\d_]", ko):
        return False
    return len(ko) <= max(40, len(src) * 3)


def parse_numbered(out, n):
    got = {}
    for ln in (out or "").splitlines():
        m = re.match(r"^[\s*]*(\d+)\s*[.)．:：]\s*(.+)$", ln)
        if m and 1 <= int(m.group(1)) <= n:
            got.setdefault(int(m.group(1)) - 1, clean_line(m.group(2)))
    return got


def make_batches(cues):
    """대사를 묶는다. 묶음이 차면, 되도록 말이 오래 끊긴 곳(장면이 바뀌는 곳)에서 나눈다."""
    out, i = [], 0
    while i < len(cues):
        end = min(len(cues), i + BATCH)
        if end < len(cues):
            gaps = [(cues[j]["s"] - cues[j - 1]["e"], j) for j in range(i + BATCH // 2, end + 1)]
            end = max(gaps)[1]
        out.append((i, end))
        i = end
    return out


def batch_prompt(src_name, lang, tone, scene, notes, prev, lines, nxt=(), target="ko"):
    out_name = LANG_NAMES.get(target, "한국어")
    p = [f"너는 영화 자막 번역가다. 아래 {src_name} 대사를 자연스러운 {out_name} 구어체 자막으로 번역해라."]
    if target == "ko":
        p.append("- 말투: " + TONE_RULES.get(tone, TONE_RULES["auto"]))
    else:
        tone = "none"                            # 반말·존댓말 표시는 한국어로 옮길 때만 쓴다
        p.append(f"- 원문의 격식과 분위기를 {out_name}에 맞게 살린다. 출력에 한국어를 쓰지 않는다.")
    if any(tone_tag(x, lang, tone) for x in lines):
        p.append("- 줄 앞의 (존댓말), (반말)은 원문의 말투다. 그대로 따르고, 표시는 출력하지 않는다.")
    p += ["- 먼저 앞뒤 대사를 이어서 읽고 누가 누구에게 무슨 말을 하는지 파악한 뒤 옮긴다. 묻는 말과 대답이 서로 맞아야 한다.",
          "- 한 문장이 여러 줄로 나뉘어 있으면 이어지는 문장으로 옮긴다.",
          "- 소리를 받아 적은 글이라 소리가 비슷한 다른 말로 잘못 적힌 곳이 있다. 흐름에 안 맞으면 원래 했을 말로 고쳐 옮긴다.",
          "- 뜻을 빼거나 순화하지 않는다.",
          f"- 번호마다 한 줄씩, 같은 번호를 붙여 {out_name} 번역만 출력한다. 원문이나 설명은 쓰지 않는다."]
    if notes:
        p += ["", "[인물과 말투 메모 — 가장 우선]", notes]
    if scene:
        p += ["", "[장면]", scene]
    if prev:
        p += ["", "[앞 대사와 번역 — 참고만]"] + [f"{a} → {b}" for a, b in prev]
    p += ["", "[번역할 대사]"] + [f"{i + 1}. {tone_tag(x, lang, tone)}{x}" for i, x in enumerate(lines)]
    if nxt:
        p += ["", "[다음 대사 — 참고만, 번역하지 않음]"] + list(nxt)
    return [{"role": "user", "content": "\n".join(p)}]


def make_scene_note(tr, src_name, lines):
    if len(lines) < 12:
        return ""
    # 대본 처음부터 끝까지 고르게 뽑는다 (글자 수 2400 안쪽)
    chars = sum(len(ln) + 1 for ln in lines)
    sample = lines[::max(1, -(-chars // 2400))]
    out = tr.chat([{"role": "user", "content":
                    f"아래는 영상에서 받아 적은 {src_name} 대사의 일부다.\n\n" + "\n".join(sample)
                    + "\n\n어떤 상황이고 등장인물이 서로 어떤 관계인지 한국어 두 문장으로만 써라. 모르면 '불명'이라고만 써라."}],
                  num_predict=160)
    note = re.sub(r"\s+", " ", out.replace("*", "").replace("#", "")).strip()[:300]
    if "불명" in note or not _HANGUL.search(note) or _KANA.search(note):
        return ""
    return note


def translate_cues(tr, cues, opts, progress, should_stop):
    """cues: [{s,e,src,lang}] → ko 를 채운다. 돌려줌: (장면 메모, 경고)"""
    todo = [c for c in cues if c.get("src")]
    if not todo:
        return "", ""
    langs = [c.get("lang") or "" for c in todo]
    lang = max(set(langs), key=langs.count)
    src_name = LANG_NAMES.get(lang, "외국어")
    target = opts.get("target") if opts.get("target") in LANG_NAMES else "ko"
    if lang == target:
        for c in todo:
            c["ko"] = c["src"]
        return "", ""
    tone, notes = opts.get("tone", "auto"), (opts.get("notes") or "").strip()[:800]
    progress(0, len(todo), "장면 파악 중")
    scene = make_scene_note(tr, src_name, [c["src"] for c in todo])
    k = max(2, min(12, int(tr.cfg["context_lines"])))
    prev, failed = [], 0
    for i, end in make_batches(todo):
        if should_stop():
            break
        part = todo[i: end]
        lines = [c["src"] for c in part]
        got = parse_numbered(tr.chat(batch_prompt(src_name, lang, tone, scene, notes, prev[-k:], lines,
                                                  [c["src"] for c in todo[end: end + 3]], target),
                                     num_predict=80 * len(lines)), len(lines))
        for j, c in enumerate(part):
            ko = got.get(j, "")
            for temp in (0.2, 0.7):               # 이상한 줄만 따로 다시 시킨다
                if good_out(ko, c["src"], target) or should_stop():
                    break
                one = tr.chat(batch_prompt(src_name, lang, tone, "", notes, [], [c["src"]], (), target), 100, temp)
                ko = parse_numbered(one, 1).get(0) or clean_line((one.strip().splitlines() or [""])[0])
            if good_out(ko, c["src"], target):
                if target == "ko" and not notes:                     # 메모가 있으면 메모의 말투가 우선
                    ko = fix_tone(tr, src_name, c["src"], ko, tone_tag(c["src"], lang, tone))
                c["ko"] = ko
                prev.append((c["src"], ko))       # 제대로 된 번역만 다음 줄의 참고로 쓴다
            else:
                c["ko"] = ""
                failed += 1
        progress(end, len(todo), "번역 중")
    warn = ""
    if failed:
        log(f"  번역하지 못한 줄 {failed}/{len(todo)}")
        if failed > len(todo) * 0.1:
            warn = f"{len(todo)}줄 가운데 {failed}줄은 번역하지 못해 원문으로 남겼습니다."
    return scene, warn


# ───────────────────────── 소리 받아 오기 ─────────────────────────

SMI_MARK = " [SmiAG]"


class JobError(Exception):
    pass


def probe_media(path):
    """(소리가 있는가, 길이 초 또는 None)"""
    ff = ffmpeg_exe()
    if not ff:
        return True, None
    r = subprocess.run([ff, "-nostdin", "-hide_banner", "-i", path], capture_output=True)
    t = r.stderr.decode("utf-8", "replace")
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", t)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    return re.search(r"Stream #.*Audio:", t) is not None, dur


def disable_quick_edit():
    """윈도우: 검은 창을 클릭해도 프로그램이 멈추지 않게 한다."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetStdHandle.restype = wintypes.HANDLE
        k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        h, mode = k.GetStdHandle(-10 & 0xFFFFFFFF), wintypes.DWORD()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)
    except Exception:
        pass


def download_audio(cands, referer, workdir, on_pct, should_stop, expect=0):
    """후보 링크를 차례로 시도해서 소리가 들어 있는 파일 하나를 받는다."""
    import yt_dlp

    def hook(d):
        if should_stop():
            raise yt_dlp.utils.DownloadCancelled("cancelled")
        if d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate")
            if tot:
                on_pct(min(99, d.get("downloaded_bytes", 0) * 100 / tot))
            elif d.get("fragment_count"):
                on_pct(min(99, d.get("fragment_index", 0) * 100 / d["fragment_count"]))

    last = None
    for i, url in enumerate(cands):
        out = os.path.join(workdir, f"m{i}")
        os.makedirs(out, exist_ok=True)
        opts = {
            "format": "bestaudio/worst*[acodec!=none]/worst/best",
            "outtmpl": os.path.join(out, "media.%(ext)s"),
            "noplaylist": True, "quiet": True, "no_warnings": True, "noprogress": True,
            "retries": 3, "fragment_retries": 5, "concurrent_fragment_downloads": 4,
            "progress_hooks": [hook], "overwrites": True,
        }
        ff = ffmpeg_exe()
        if ff:
            opts["ffmpeg_location"] = ff
        if referer and url != referer:
            opts["http_headers"] = {"Referer": referer}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            files = [f for f in glob.glob(os.path.join(out, "media.*")) if not f.endswith(".part")]
            if not files:
                last = "파일이 만들어지지 않았습니다"
            else:
                f = max(files, key=os.path.getsize)
                has_audio, dur = probe_media(f)
                if not has_audio:
                    last = "받은 파일에 소리가 없습니다 (미리보기 영상일 수 있음)"
                elif expect and dur and dur < expect * 0.8:
                    last = f"받은 파일이 본 영상보다 짧습니다 ({fmt_clock(dur)} / {fmt_clock(expect)})"
                else:
                    return f, (info or {}).get("title") or ""
                shutil.rmtree(out, ignore_errors=True)
            log(f"  넘어감({i + 1}/{len(cands)}): {last}")
        except yt_dlp.utils.DownloadCancelled:
            raise JobError("취소됨")
        except Exception as e:
            last = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")[:200]
            log(f"  받기 실패({i + 1}/{len(cands)}): {last}")
    raise JobError("이 링크에서는 소리를 받아 오지 못했습니다. (" + (last or "알 수 없음") + ")")


def decode_to_pcm(path, workdir, max_hours):
    ff = ffmpeg_exe()
    if not ff:
        raise JobError("ffmpeg 을 찾지 못했습니다. install.bat 을 다시 실행해 주세요.")
    raw = os.path.join(workdir, "audio.raw")
    cmd = [ff, "-nostdin", "-loglevel", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", str(SR),
           "-t", str(int(max_hours * 3600)), "-f", "s16le", raw]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not os.path.exists(raw) or os.path.getsize(raw) < SR:
        raise JobError("받은 파일에서 소리를 꺼내지 못했습니다. " + r.stderr.decode("utf-8", "replace")[-200:])
    return np.memmap(raw, dtype=np.int16, mode="r")


# ───────────────────────── 자막 다듬기 · 파일 ─────────────────────────

def tidy_cues(cues):
    cues = sorted(cues, key=lambda c: c["s"])
    for i, c in enumerate(cues):
        nxt = cues[i + 1]["s"] if i + 1 < len(cues) else c["e"] + 10
        c["e"] = max(c["e"], min(c["s"] + 1.2, nxt - 0.05))   # 너무 빨리 사라지지 않게
        if c["e"] > nxt - 0.02 and nxt - 0.02 > c["s"] + 0.3:
            c["e"] = nxt - 0.02                              # 다음 대사와 겹치지 않게
        c["s"], c["e"] = round(c["s"], 2), round(c["e"], 2)
    return cues


def to_smi(cues, title=""):
    esc = lambda t: (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = ["<SAMI>", "<HEAD>", f"<TITLE>{esc(title)}</TITLE>", '<STYLE TYPE="text/css">', "<!--",
           "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt; text-align:center; "
           "font-size:20pt; font-family:'Malgun Gothic', sans-serif; font-weight:bold; color:white; }",
           ".KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }", "-->", "</STYLE>", "</HEAD>", "<BODY>"]
    for c in cues:
        out.append(f"<SYNC Start={int(c['s'] * 1000)}><P Class=KRCC>{esc(c.get('ko') or c.get('src'))}")
        out.append(f"<SYNC Start={int(c['e'] * 1000)}><P Class=KRCC>&nbsp;")
    out += ["</BODY>", "</SAMI>"]
    return "\r\n".join(out)


def to_srt(cues):
    def ts(x):
        ms = int(round(x * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    out = []
    for i, c in enumerate(cues, 1):
        out += [str(i), f"{ts(c['s'])} --> {ts(c['e'])}", c.get("ko") or c.get("src") or "", ""]
    return "\r\n".join(out)


def safe_name(title):
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title or "").strip()
    t = re.sub(r"\s+", " ", t)[:80].strip(" .")
    return t or "subtitle"


# ───────────────────────── 작업 ─────────────────────────

class Job:
    def __init__(self, kind, payload):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind                 # "link" | "retranslate"
        self.p = payload
        self.state = "queued"            # queued download stt translate done error cancelled
        self.pct = 0.0
        self.text = "차례를 기다리는 중"
        self.result = None
        self.cancel = False
        self.created = time.time()

    def set(self, state=None, pct=None, text=None):
        if state:
            self.state = state
        if pct is not None:
            self.pct = round(float(pct), 1)
        if text is not None:
            self.text = text

    def view(self, with_result=True):
        d = {"id": self.id, "kind": self.kind, "state": self.state, "pct": self.pct, "text": self.text,
             "url": self.p.get("url", ""), "title": self.p.get("title", "")}
        if with_result and self.state == "done":
            d["result"] = self.result
        return d


class Recording:
    """재생하면서 받는 소리. 블록마다 그때의 영상 시간을 함께 적어 둔다."""
    BLOCK = 4096

    def __init__(self, payload):
        self.id = uuid.uuid4().hex[:12]
        self.p = payload
        self.dir = tempfile.mkdtemp(prefix="livesub_")
        self.path = os.path.join(self.dir, "rec.raw")
        self.f = open(self.path, "wb")
        self.times = []                  # (영상 시간, 재생 속도)
        self.last = time.time()
        self.lock = threading.Lock()

    def add(self, times, pcm):
        with self.lock:
            if self.f.closed or len(pcm) != len(times) * self.BLOCK * 2:
                return False
            self.f.write(pcm)
            self.times += times
            self.last = time.time()
            return True

    def close(self):
        with self.lock:
            self.f.close()

    def runs(self):
        """이어서 재생된 구간들 [(첫 블록, 끝 블록)]. 건너뛰거나 속도를 바꾸면 끊는다."""
        out, a = [], 0
        for i in range(1, len(self.times) + 1):
            if i < len(self.times):
                (t0, r0), (t1, r1) = self.times[i - 1], self.times[i]
                if r0 == r1 and abs(t1 - t0 - self.BLOCK / SR * r1) < 0.7:
                    continue
            if i - a >= 4:               # 1초도 안 되는 조각은 버린다
                out.append((a, i))
            a = i
        return out


class FloatWindow:
    """별도 자막 창(float_subs.py)을 띄우고, 크롬이 알려 주는 영상 시간을 전해 준다."""
    def __init__(self, port):
        self.port, self.proc, self.clock = port, None, None

    def is_open(self):
        return self.proc is not None and self.proc.poll() is None

    def open(self, body):
        cues = [{"s": float(c["s"]), "e": float(c["e"]), "ko": str(c.get("ko") or ""), "src": str(c.get("src") or "")}
                for c in body.get("cues") or []]
        if not cues:
            raise JobError("띄울 자막이 없습니다")
        self.close()
        self.clock = None
        fd, path = tempfile.mkstemp(prefix="smiag_float_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"title": str(body.get("title") or ""), "dur": body.get("dur") or 0,
                       "offset": body.get("offset") or 0, "port": self.port, "show": body.get("show") or "", "cues": cues}, f, ensure_ascii=False)
        self.proc = subprocess.Popen([sys.executable, str(HERE / "float_subs.py"), "--json", path],
                                     creationflags=0x08000000 if os.name == "nt" else 0)
        time.sleep(1.0)
        if not self.is_open():
            raise JobError("자막 창을 열지 못했습니다. start.bat 창에 나온 글을 확인해 주세요.")

    def close(self):
        if self.is_open():
            self.proc.terminate()

    def view(self):
        c = self.clock
        if not c or time.time() - c["wall"] > 3:
            return {"fresh": False}
        run = (time.time() - c["wall"]) * c["rate"] if c["playing"] else 0
        return {"fresh": True, "t": c["t"] + run, "rate": c["rate"], "playing": c["playing"]}


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.stt = Stt(cfg)
        self.tr = Translator(cfg)
        self.jobs = {}
        self.recs = {}
        self.float = FloatWindow(int(cfg["port"]))
        self.q = queue.Queue()
        self.lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True).start()

    def submit(self, kind, payload):
        job = Job(kind, payload)
        with self.lock:
            # 끝난 지 오래된 작업 정리
            for k in [k for k, j in self.jobs.items()
                      if j.state in ("done", "error", "cancelled") and time.time() - j.created > 6 * 3600]:
                del self.jobs[k]
            self.jobs[job.id] = job
        self.q.put(job)
        return job

    def _worker(self):
        while True:
            job = self.q.get()
            if job.cancel:
                job.set("cancelled", text="취소됨")
                continue
            log(f"작업 시작 [{job.kind}] {job.p.get('title') or job.p.get('url', '')}")
            t0 = time.time()
            try:
                if job.kind == "link":
                    self._run_link(job)
                elif job.kind == "rec":
                    self._run_rec(job)
                elif job.kind == "file":
                    self._run_file(job)
                else:
                    self._run_retranslate(job)
                if job.cancel:
                    job.set("cancelled", text="취소됨")
                else:
                    n = len(job.result["cues"])
                    job.set("done", 100, f"완료 — 자막 {n}줄")
                    log(f"작업 완료: {n}줄, {time.time() - t0:.0f}초")
            except JobError as e:
                job.set("error", text=str(e))
                log("작업 실패:", e)
            except Exception as e:
                traceback.print_exc()
                job.set("error", text="오류: " + str(e)[:200])

    # 받아쓰기: 긴 소리를 10분쯤씩, 말이 끊기는 곳에서 잘라 넣는다
    def _stt_all(self, job, pcm, lang, p0=0.0, share=1.0):
        total = len(pcm)
        block, search = 600 * SR, 20 * SR
        pos, cues = 0, []
        fixed = None if lang in (None, "", "auto") else lang
        while pos < total and not job.cancel:
            end = min(total, pos + block)
            if end < total:
                win = np.asarray(pcm[end - search:end], dtype=np.float32) / 32768.0
                gaps = self.stt.speech_gaps(win)
                if gaps:
                    g = max(gaps, key=lambda g: g[1] - g[0])
                    end = end - search + (g[0] + g[1]) // 2
            audio = np.asarray(pcm[pos:end], dtype=np.float32) / 32768.0
            base = pos / SR

            def on_time(s, base=base):
                job.set(pct=min(99.0, (p0 + share * (base + s) * SR / total) * 100),
                        text=f"받아쓰는 중 — {fmt_clock(base + s)} / {fmt_clock(total / SR)}")
            segs, dl, dp = self.stt.transcribe(audio, fixed, lambda: job.cancel, on_time)
            if fixed is None and segs and dp >= 0.5:
                fixed = dl                      # 한 번 정해지면 끝까지 같은 언어로
                log(f"  언어 감지: {dl} ({dp:.2f})")
            use = fixed or dl
            for s, e, t in segs:
                cues.append({"s": base + s, "e": base + e, "src": t, "lang": use})
            del audio
            pos = end
        return cues

    def _translate(self, job, cues, opts):
        keep = []
        for c in cues:
            if opts.get("skip_interj", True) and is_interjection(c["src"], c.get("lang")):
                continue
            keep.append(c)
        warn = ""
        try:
            def prog(done, tot, text):
                job.set("translate", done * 100 / max(tot, 1), f"{text} — {done}/{tot}")
            scene, warn = translate_cues(self.tr, keep, opts, prog, lambda: job.cancel)
        except OllamaError as e:
            scene, warn = "", str(e) + " 원문만 저장했습니다. 고친 뒤 '번역 다시 하기'를 누르세요."
            log("번역 실패:", e)
            for c in keep:
                c.setdefault("ko", "")
        for c in keep:
            c.setdefault("ko", "")
        return tidy_cues(keep), scene, warn

    def _finish(self, job, cues, scene, warn, dur):
        title = job.p.get("title") or ""
        job.result = {"cues": cues, "note": scene, "warn": warn, "dur": round(dur, 2), "title": title,
                      "translator": self.tr.model, "stt": self.stt.name or ""}
        if job.p.get("path"):
            if cues and not job.cancel:
                job.result["saved"] = self._save_beside(Path(job.p["path"]), cues, title)
                self._save_compare(title, cues)
        if self.cfg.get("save_files") and cues and not job.cancel:
            self._save_both(title, cues, dur)
        if job.p.get("path"):
            return
        if self.cfg.get("save_files") and cues and not job.cancel:
            try:
                d = HERE / "subs"
                d.mkdir(exist_ok=True)
                name = safe_name(title)
                (d / (name + ".smi")).write_bytes(to_smi(cues, title).encode("utf-8-sig"))
                (d / (name + ".srt")).write_bytes(to_srt(cues).encode("utf-8-sig"))
            except Exception as e:
                log("파일 저장 실패(무시):", e)

    def _save_both(self, title, cues, dur):
        """원문과 번역이 함께 든 파일. 별도 자막 창에서 원문/번역을 골라 볼 때 쓴다."""
        try:
            d = HERE / "subs"
            d.mkdir(exist_ok=True)
            keep = [{k: c.get(k, "") for k in ("s", "e", "src", "ko", "lang")} for c in cues]
            (d / (safe_name(title) + ".json")).write_text(
                json.dumps({"smiag": 1, "title": title, "dur": round(dur, 2), "cues": keep}, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            log("파일 저장 실패(무시):", e)

    def _save_beside(self, video, cues, title):
        """영상 옆에 같은 이름으로 저장. 원래 있던 남의 자막은 덮어쓰지 않는다."""
        saved = []
        kinds = [(".smi", to_smi(cues, title + SMI_MARK))]
        if self.cfg.get("file_srt"):
            kinds.append((".srt", to_srt(cues)))
        for ext, text in kinds:
            out = video.with_name(video.stem + ext)
            if out.exists() and not (ext == ".smi" and SMI_MARK.encode() in out.read_bytes()[:4000]):
                out = video.with_name(video.stem + ".SmiAG" + ext)
            try:
                out.write_bytes(text.encode("utf-8-sig"))
            except OSError as e:
                raise JobError(f"자막을 저장하지 못했습니다: {out} ({e.strerror})")
            saved.append(str(out))
        return saved

    def _save_compare(self, title, cues):
        """원문과 번역을 나란히 적어 둔다. 어디서 틀렸는지(받아쓰기/번역) 볼 때 쓴다."""
        if not self.cfg.get("cache_transcripts", True):
            return
        try:
            d = HERE / "cache"
            d.mkdir(exist_ok=True)
            text = "\r\n".join(f"{fmt_clock(c['s'])}\t{c.get('src', '')}\t{c.get('ko', '')}" for c in cues)
            (d / (safe_name(title) + ".대조.txt")).write_bytes(text.encode("utf-8-sig"))
        except OSError as e:
            log("대조표 저장 실패(무시):", e)

    def _run_rec(self, job):
        rec, p = job.p["_rec"], job.p
        rec.close()
        try:
            runs = rec.runs()
            if not runs:
                raise JobError("녹음된 소리가 없습니다. 영상을 재생한 채로 다시 해 주세요.")
            raw = np.memmap(rec.path, dtype=np.int16, mode="r")
            total = sum(b - a for a, b in runs)
            log(f"  녹음 {total * rec.BLOCK / SR / 60:.1f}분, {len(runs)}구간")
            job.set("stt", 0, "받아쓰기 준비 중")
            if self.cfg["unload_between_stages"]:
                self.tr.unload()
            self.stt.load()
            cues, done, lang = [], 0, p.get("lang")
            for a, b in runs:
                if job.cancel:
                    return
                pcm = raw[a * rec.BLOCK: b * rec.BLOCK]
                part = self._stt_all(job, pcm, lang, done / total, (b - a) / total)
                if part and lang in (None, "", "auto"):
                    lang = part[0]["lang"]
                # 소리 안의 위치 → 영상 시간. 재생 시각 보고의 잔떨림은 직선으로 맞춰 없앤다
                rate = rec.times[a][1]
                off = float(np.median([rec.times[a + i][0] - i * rec.BLOCK / SR * rate for i in range(b - a)]))
                lo, hi = off, off + (b - a) * rec.BLOCK / SR * rate
                # 같은 곳을 두 번 재생했으면 나중 것을 쓴다
                cues = [c for c in cues if not lo <= (c["s"] + c["e"]) / 2 <= hi]
                for c in part:
                    c["s"], c["e"] = max(0.0, off + c["s"] * rate), max(0.1, off + c["e"] * rate)
                cues += part
                done += b - a
            cues.sort(key=lambda c: c["s"])
            raw = pcm = None
            log(f"  받아쓰기 {len(cues)}줄")
            if self.cfg["unload_between_stages"]:
                self.stt.unload()
            job.set("translate", 0, "번역 준비 중")
            cues, scene, warn = self._translate(job, cues, p)
            self._finish(job, cues, scene, warn, float(p.get("dur") or 0))
        finally:
            raw = pcm = None
            self._cleanup(rec.dir)

    def drop_rec(self, rid):
        rec = self.recs.pop(rid, None)
        if rec:
            rec.close()
            shutil.rmtree(rec.dir, ignore_errors=True)

    def _run_file(self, job):
        path = Path(job.p["path"])
        if not path.is_file():
            raise JobError(f"파일을 찾지 못했습니다: {path}")
        if not probe_media(str(path))[0]:
            raise JobError("이 파일에는 소리가 없습니다.")
        work = tempfile.mkdtemp(prefix="livesub_")
        try:
            self._process(job, str(path), work)
        finally:
            self._cleanup(work)

    def _run_link(self, job):
        p = job.p
        cands = []
        for u in [p.get("url")] + list(p.get("candidates") or []):
            if isinstance(u, str) and re.match(r"^https?://", u) and u not in cands:
                cands.append(u)
        if not cands:
            raise JobError("링크가 없습니다.")
        work = tempfile.mkdtemp(prefix="livesub_")
        try:
            job.set("download", 0, "소리 받아 오는 중")
            path, dl_title = download_audio(cands[:6], p.get("url"), work,
                                            lambda x: job.set(pct=x), lambda: job.cancel,
                                            float(p.get("expect") or 0))
            if not p.get("title"):
                p["title"] = dl_title
            self._process(job, path, work)
        finally:
            self._cleanup(work)

    def _cleanup(self, work):
        if self.cfg["unload_between_stages"]:
            self.tr.unload()
        gc.collect()                     # 윈도우: 파일을 놓아야 지울 수 있다
        if not self.cfg.get("keep_media"):
            shutil.rmtree(work, ignore_errors=True)

    def _cache_path(self, p):
        """영상 파일은 받아쓴 글을 저장해 두고, 다시 만들 때는 번역만 한다."""
        if not p.get("path") or not self.cfg.get("cache_transcripts", True):
            return None
        st = os.stat(p["path"])
        key = "|".join(map(str, (os.path.basename(p["path"]), st.st_size, int(st.st_mtime),
                                 self.cfg["whisper_model"], p.get("lang"),
                                 "w2" if self.cfg.get("catch_whispers", True) else "w0")))
        return HERE / "cache" / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")

    def _cache_read(self, cache):
        try:
            return json.loads(cache.read_text(encoding="utf-8")) if cache and cache.exists() else None
        except Exception:
            return None

    def _process(self, job, path, work):
        """소리 꺼내기 → 받아쓰기 → 번역 → 저장"""
        p, pcm = job.p, None
        try:
            job.set("download", 100, "소리 꺼내는 중")
            pcm = decode_to_pcm(path, work, float(self.cfg["max_hours"]))
            dur = len(pcm) / SR
            log(f"  길이 {dur / 60:.1f}분")
            if job.cancel:
                return
            cache = self._cache_path(p)
            cues = self._cache_read(cache)
            if cues:
                log("  지난번에 받아쓴 글을 그대로 씁니다 (번역만 다시)")
            else:
                job.set("stt", 0, "받아쓰기 준비 중")
                if self.cfg["unload_between_stages"]:
                    self.tr.unload()
                self.stt.load()
                cues = self._stt_all(job, pcm, p.get("lang"))
                if cache and cues and not job.cancel:
                    cache.parent.mkdir(exist_ok=True)
                    cache.write_text(json.dumps(cues, ensure_ascii=False), encoding="utf-8")
            pcm = None
            if job.cancel:
                return
            log(f"  받아쓰기 {len(cues)}줄")
            if self.cfg["unload_between_stages"]:
                self.stt.unload()
            job.set("translate", 0, "번역 준비 중")
            cues, scene, warn = self._translate(job, cues, p)
            self._finish(job, cues, scene, warn, dur)
        finally:
            pcm = None

    def _run_retranslate(self, job):
        p = job.p
        cues = []
        for c in p.get("cues") or []:
            try:
                cues.append({"s": float(c["s"]), "e": float(c["e"]), "src": str(c["src"]),
                             "lang": str(c.get("lang") or p.get("lang") or "")})
            except Exception:
                continue
        if not cues:
            raise JobError("다시 번역할 원문이 없습니다.")
        if self.cfg["unload_between_stages"]:
            self.stt.unload()
        job.set("translate", 0, "번역 준비 중")
        try:
            out, scene, warn = self._translate(job, cues, p)
        finally:
            if self.cfg["unload_between_stages"]:
                self.tr.unload()
        self._finish(job, out, scene, warn, float(p.get("dur") or 0))


# ───────────────────────── HTTP ─────────────────────────

ENGINE = None


class Handler(BaseHTTPRequestHandler):
    server_version = "LiveSub/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionError):
            pass

    def _allowed(self):
        # 이 PC 의 확장 프로그램만 받는다 (웹 페이지가 몰래 부르는 것을 막는다)
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin") or ""
        # 영상 파일 도구(file_subs.py). 웹 페이지는 Origin 이 붙고 이 머리말을 보낼 수 없다
        if self.headers.get("X-SmiAG-Local") == "1" and origin == "":
            return True
        if self.command == "GET":
            return origin == "" or origin.startswith("chrome-extension://")
        return origin.startswith("chrome-extension://")

    def do_GET(self):
        if not self._allowed():
            return self._send(403, {"error": "forbidden"})
        if self.path == "/health":
            ok, msg = ENGINE.tr.check()
            return self._send(200, {
                "ok": True, "version": VERSION,
                "stt": {"model": ENGINE.stt.name or ENGINE.cfg["whisper_model"],
                        "device": ENGINE.stt.device or "", "ready": ENGINE.stt.model is not None},
                "translator": {"model": ENGINE.tr.model, "ok": ok, "msg": msg},
                "jobs": [j.view(False) for j in ENGINE.jobs.values()
                         if j.state not in ("done", "error", "cancelled")],
            })
        if self.path == "/float/clock":
            return self._send(200, ENGINE.float.view())
        m = re.fullmatch(r"/jobs/([0-9a-f]{12})", self.path)
        if m:
            job = ENGINE.jobs.get(m.group(1))
            if not job:
                return self._send(404, {"error": "작업을 찾지 못했습니다 (도우미를 다시 켰나요?)"})
            return self._send(200, job.view())
        self._send(404, {"error": "not found"})

    def _rec_chunk(self, rec):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 4 * 1024 * 1024:
                return self._send(413, {"error": "too large"})
            pcm = self.rfile.read(n)
            times = [tuple(float(x) for x in t.split("@")) for t in (self.headers.get("X-Times") or "").split(",") if t]
            ok = rec is not None and all(len(t) == 2 for t in times) and rec.add(times, pcm)
        except ValueError:
            ok = False
        self._send(200 if ok else 404, {"ok": ok} if ok else {"error": "녹음을 찾지 못했습니다"})

    def do_POST(self):
        if not self._allowed():
            return self._send(403, {"error": "forbidden"})
        m = re.fullmatch(r"/rec/([0-9a-f]{12})/chunk", self.path)
        if m:
            return self._rec_chunk(ENGINE.recs.get(m.group(1)))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 32 * 1024 * 1024:
                return self._send(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        if self.path == "/jobs":
            if not re.match(r"^https?://", str(body.get("url") or "")):
                return self._send(400, {"error": "링크가 올바르지 않습니다"})
            return self._send(200, ENGINE.submit("link", body).view())
        if self.path == "/float":
            try:
                ENGINE.float.open(body)
            except (JobError, OSError, KeyError, TypeError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True})
        if self.path == "/float/clock":
            try:
                ENGINE.float.clock = {"t": float(body["vt"]), "wall": min(time.time(), float(body["wall"]) / 1000),
                                      "rate": float(body.get("rate") or 1), "playing": bool(body.get("playing"))}
            except (KeyError, TypeError, ValueError):
                return self._send(400, {"error": "bad clock"})
            return self._send(200, {"open": ENGINE.float.is_open()})
        if self.path == "/rec":
            for k in [k for k, r in ENGINE.recs.items() if time.time() - r.last > 6 * 3600]:
                ENGINE.drop_rec(k)
            rec = Recording(body)
            ENGINE.recs[rec.id] = rec
            log("녹음 시작", body.get("title") or "")
            return self._send(200, {"id": rec.id})
        m = re.fullmatch(r"/rec/([0-9a-f]{12})/(finish|cancel)", self.path)
        if m:
            if m.group(1) not in ENGINE.recs:
                return self._send(404, {"error": "녹음을 찾지 못했습니다 (도우미를 다시 켰나요?)"})
            if m.group(2) == "cancel":
                ENGINE.drop_rec(m.group(1))
                return self._send(200, {"ok": True})
            rec = ENGINE.recs.pop(m.group(1))
            return self._send(200, ENGINE.submit("rec", dict(rec.p, dur=body.get("dur") or 0, _rec=rec)).view())
        if self.path == "/files":
            if self.headers.get("X-SmiAG-Local") != "1" or not os.path.isfile(str(body.get("path") or "")):
                return self._send(400, {"error": "파일을 찾지 못했습니다"})
            return self._send(200, ENGINE.submit("file", body).view())
        if self.path == "/retranslate":
            return self._send(200, ENGINE.submit("retranslate", body).view())
        m = re.fullmatch(r"/jobs/([0-9a-f]{12})/cancel", self.path)
        if m:
            job = ENGINE.jobs.get(m.group(1))
            if job:
                job.cancel = True
                if job.state == "queued":
                    job.set("cancelled", text="취소됨")
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})


def main():
    global ENGINE
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    disable_quick_edit()
    cfg = load_config()
    setup_nvidia_dlls()
    ENGINE = Engine(cfg)
    print("=" * 56)
    print(f" 자막 도우미 {VERSION}")
    print("=" * 56)
    if "--no-preload" not in sys.argv:
        try:
            ENGINE.stt.load()
            if cfg["unload_between_stages"]:
                ENGINE.stt.unload()
        except Exception as e:
            log("받아쓰기 모델을 켜지 못했습니다:", e)
    ok, msg = ENGINE.tr.ensure()
    log(f"번역 모델 {cfg['translate_model']}: {msg}")
    if not ffmpeg_exe():
        log("ffmpeg 을 찾지 못했습니다 — install.bat 을 다시 실행해 주세요")
    srv = ThreadingHTTPServer(("127.0.0.1", int(cfg["port"])), Handler)
    srv.daemon_threads = True
    log(f"준비 완료. 이 창을 켜 둔 채로 크롬에서 사용하세요. (http://127.0.0.1:{cfg['port']})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n끝냅니다.")
    finally:
        ENGINE.float.close()


if __name__ == "__main__":
    main()
