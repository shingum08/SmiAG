// 확장 프로그램 여러 곳에서 같이 쓰는 것들
var LS = (() => {
  const HELPER = 'http://127.0.0.1:8765';

  const DEFAULTS = {
    enabled: true,       // 자막 보이기
    size: 'm',           // s m l xl
    pos: 8,              // 영상 아래에서 몇 % 위
    showSrc: false,      // 원문 함께 표시
    lang: 'auto',        // 기본 원어
    tone: 'auto',        // auto | banmal | jondaet
    skipInterj: true,    // 감탄사만 있는 줄 숨기기
  };

  const LANGS = [
    ['auto', '자동 감지'], ['ja', '일본어'], ['en', '영어'], ['es', '스페인어'], ['zh', '중국어'],
    ['fr', '프랑스어'], ['de', '독일어'], ['pt', '포르투갈어'], ['it', '이탈리아어'], ['ru', '러시아어'],
  ];

  const TONES = [['auto', '원문 말투를 따라감'], ['banmal', '반말 위주'], ['jondaet', '존댓말 위주']];

  // 같은 영상 페이지인지 가리는 열쇠: 주소에서 # 뒤만 뺀 것
  function keyOf(url) {
    try { const u = new URL(url); return u.origin + u.pathname + u.search; } catch (e) { return String(url || ''); }
  }

  async function getSettings() {
    const r = await chrome.storage.local.get('settings');
    return Object.assign({}, DEFAULTS, r.settings || {});
  }

  async function setSettings(patch) {
    const s = Object.assign(await getSettings(), patch);
    await chrome.storage.local.set({ settings: s });
    return s;
  }

  function clock(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
    return (h ? h + ':' + String(m).padStart(2, '0') : String(m)) + ':' + String(s).padStart(2, '0');
  }

  const esc = (t) => String(t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const textOf = (c) => c.ko || c.src || '';

  // 곰플레이어 등에서 쓰는 .smi
  function toSmi(rec) {
    const off = rec.offset || 0;
    const out = ['<SAMI>', '<HEAD>', '<TITLE>' + esc(rec.title) + '</TITLE>', '<STYLE TYPE="text/css">', '<!--',
      "P { margin-left:8pt; margin-right:8pt; margin-bottom:2pt; margin-top:2pt; text-align:center; font-size:20pt; font-family:'Malgun Gothic', sans-serif; font-weight:bold; color:white; }",
      '.KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }', '-->', '</STYLE>', '</HEAD>', '<BODY>'];
    for (const c of rec.cues) {
      const s = Math.max(0, Math.round((c.s + off) * 1000)), e = Math.max(0, Math.round((c.e + off) * 1000));
      out.push('<SYNC Start=' + s + '><P Class=KRCC>' + esc(textOf(c)));
      out.push('<SYNC Start=' + e + '><P Class=KRCC>&nbsp;');
    }
    out.push('</BODY>', '</SAMI>');
    return out.join('\r\n');
  }

  function toSrt(rec) {
    const off = rec.offset || 0;
    const ts = (x) => {
      const ms = Math.max(0, Math.round(x * 1000));
      const p = (n, w) => String(n).padStart(w, '0');
      return p(Math.floor(ms / 3600000), 2) + ':' + p(Math.floor(ms / 60000) % 60, 2) + ':' + p(Math.floor(ms / 1000) % 60, 2) + ',' + p(ms % 1000, 3);
    };
    const out = [];
    rec.cues.forEach((c, i) => out.push(String(i + 1), ts(c.s + off) + ' --> ' + ts(c.e + off), textOf(c), ''));
    return out.join('\r\n');
  }

  function fileName(title) {
    return (String(title || '').replace(/[\\/:*?"<>|\x00-\x1f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 80).replace(/[ .]+$/, '')) || 'subtitle';
  }

  return { HELPER, DEFAULTS, LANGS, TONES, keyOf, getSettings, setSettings, clock, toSmi, toSrt, fileName };
})();
