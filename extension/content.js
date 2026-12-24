// 영상이 있는 프레임에서: 저장된 자막을 재생 위치에 맞춰 보여 준다
(() => {
  // 확장 프로그램을 새로고침하면 예전 것은 멈춘다. 그때는 새 것이 이어받는다
  if (window.__liveSubAlive && window.__liveSubAlive()) return;
  window.__liveSubAlive = () => alive();
  document.getElementById('__livesub_overlay')?.remove();

  const SIZE = { s: 0.026, m: 0.034, l: 0.042, xl: 0.052 };
  let settings = Object.assign({}, LS.DEFAULTS);
  let video = null;        // 지금 보고 있는 영상
  let rec = null;          // 이 페이지에 저장된 자막
  let matched = false;     // 자막과 이 영상의 길이가 맞는가
  let lastSig = '';        // 영상이 바뀌었는지 보는 표식
  let lastIdx = -2;
  let host = null, koEl = null, srcEl = null;
  let track = null, trackSig = '';
  let fastTimer = null;
  let dead = false;
  let floatDur = null;     // 별도 자막 창이 이 탭을 따라가는 중이면 그 자막의 영상 길이

  const alive = () => { try { return !dead && !!chrome.runtime.id; } catch (e) { return false; } };
  function stopAll() { dead = true; clearInterval(slowTimer); clearInterval(fastTimer); if (host) host.remove(); }
  async function send(msg) {
    if (!alive()) { stopAll(); return null; }
    try { return await chrome.runtime.sendMessage(msg); } catch (e) { return null; }
  }

  // ── 영상 찾기 ──
  function pickVideo() {
    let best = null, bestArea = 0;
    for (const v of document.querySelectorAll('video')) {
      const r = v.getBoundingClientRect();
      const area = r.width * r.height;
      if (r.width < 200 || r.height < 110) continue;
      if (area > bestArea) { best = v; bestArea = area; }
    }
    return best;
  }

  // 페이지가 불러오는 영상 목록(.m3u8) 주소를 모아 둔다. 재생을 눌러야 불러오는 곳도 있다
  const playlists = new Set();
  try {
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) if (/\.m3u8(\?|$)/i.test(e.name)) playlists.add(e.name);
    }).observe({ type: 'resource', buffered: true });
  } catch (e) { /* 무시 */ }

  function mediaInfo(v) {
    const m3u8 = [...playlists].slice(0, 3);   // 먼저 불러온 것이 보통 전체 목록(마스터)
    const src = v.currentSrc && /^https?:/.test(v.currentSrc) ? v.currentSrc : '';
    return { frameUrl: location.href, src, m3u8, dur: isFinite(v.duration) ? v.duration : 0 };
  }

  function durOk(v, r) {
    if (!r || !r.dur || !isFinite(v.duration) || !v.duration) return true;   // 길이를 모르면 일단 보여 준다
    return Math.abs(v.duration - r.dur) <= Math.max(8, r.dur * 0.03);       // 광고 등 다른 영상은 거른다
  }

  // ── 자막 상자 ──
  function ensureOverlay() {
    if (host) return;
    host = document.createElement('div');
    host.id = '__livesub_overlay';
    host.style.cssText = 'all:initial;position:fixed;z-index:2147483647;pointer-events:none;display:none;';
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        .box { display:flex; flex-direction:column; align-items:center; gap:.15em; text-align:center;
               font-family:'Malgun Gothic','Apple SD Gothic Neo','Noto Sans KR',sans-serif; font-weight:700; line-height:1.3; }
        .ko, .src { display:inline-block; padding:.12em .5em; border-radius:.25em; background:rgba(0,0,0,var(--shade,.55)); color:#fff;
               text-shadow:0 0 3px #000, 0 0 3px #000, 1px 1px 2px #000; white-space:pre-wrap; word-break:keep-all; overflow-wrap:anywhere; }
        .src { font-size:.62em; font-weight:500; color:#e6e6e6; }
        .ko:empty, .src:empty { display:none; }
      </style>
      <div class="box"><span class="ko"></span><span class="src"></span></div>`;
    koEl = root.querySelector('.ko');
    srcEl = root.querySelector('.src');
  }

  function place() {
    if (!host || !video) return;
    const fs = document.fullscreenElement;
    const parent = (fs && fs !== video && fs.contains(video)) ? fs : document.documentElement;
    if (host.parentNode !== parent) parent.appendChild(host);
    const r = video.getBoundingClientRect();
    const visible = r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight;
    const nativeFs = fs === video;                 // 영상 자체가 전체화면이면 상자를 못 얹는다 → 내장 자막으로
    host.style.display = (visible && !nativeFs && matched && settings.enabled && floatDur === null) ? 'block' : 'none';
    if (!visible) return;
    const fontPx = Math.max(13, Math.min(64, r.width * (SIZE[settings.size] || SIZE.m)));
    host.style.left = (r.left + r.width / 2) + 'px';
    host.style.top = (r.bottom - r.height * (settings.pos / 100)) + 'px';
    host.style.transform = 'translate(-50%,-100%)';
    host.style.width = (r.width * 0.92) + 'px';
    host.style.fontSize = fontPx + 'px';
    host.style.setProperty('--shade', settings.shade / 100);
    syncNativeTrack(nativeFs);
  }

  // 영상 자체가 전체화면일 때 쓰는 브라우저 내장 자막
  function syncNativeTrack(on) {
    const want = on && matched && settings.enabled && rec && floatDur === null;
    if (!want) { if (track) track.mode = 'disabled'; return; }
    const sig = rec.created + ':' + (rec.offset || 0) + ':' + settings.show;
    if (!track || track.__video !== video) {
      track = video.addTextTrack('subtitles', '한국어 (자막 도우미)', 'ko');
      track.__video = video; trackSig = '';
    }
    if (trackSig !== sig) {
      while (track.cues && track.cues.length) track.removeCue(track.cues[0]);
      const off = rec.offset || 0;
      for (const c of rec.cues) {
        const s = Math.max(0, c.s + off), e = Math.max(s + 0.1, c.e + off);
        try { track.addCue(new VTTCue(s, e, LS.linesOf(c, settings.show).filter(Boolean).join('\n'))); } catch (err) { /* 무시 */ }
      }
      trackSig = sig;
    }
    track.mode = 'showing';
  }

  // ── 재생 위치에 맞는 줄 찾기 ──
  function findCue(t) {
    const cues = rec.cues;
    let lo = 0, hi = cues.length - 1, ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (cues[mid].s <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return (ans >= 0 && t < cues[ans].e) ? ans : -1;
  }

  function render() {
    if (!video || !rec || !matched || !host) return;
    const idx = findCue(video.currentTime - (rec.offset || 0));
    if (idx === lastIdx) return;
    lastIdx = idx;
    const c = idx >= 0 ? rec.cues[idx] : null;
    [koEl.textContent, srcEl.textContent] = LS.linesOf(c, settings.show);
  }

  function setFast(on) {
    clearInterval(fastTimer); fastTimer = null;
    if (on) fastTimer = setInterval(render, 80);
  }

  const onPlay = () => { setFast(true); render(); };
  const onPause = () => { setFast(false); render(); };
  const EVENTS = { play: onPlay, playing: onPlay, pause: onPause, ended: onPause, seeking: render, seeked: render, timeupdate: render };

  function attach(v) {
    if (video === v) return;
    if (video) for (const [k, f] of Object.entries(EVENTS)) video.removeEventListener(k, f);
    video = v;
    lastIdx = -2;
    setFast(false);
    if (video) {
      for (const [k, f] of Object.entries(EVENTS)) video.addEventListener(k, f);
      if (!video.paused) setFast(true);
    }
  }

  async function loadSubs() {
    if (!video) return;
    const r = await send({ t: 'getSubs' });
    rec = r && r.rec && r.rec.cues && r.rec.cues.length ? r.rec : null;
    refreshMatch();
  }

  function refreshMatch() {
    matched = !!(rec && video && durOk(video, rec));
    lastIdx = -2;
    if (matched) { ensureOverlay(); render(); }
    else if (koEl) { koEl.textContent = ''; srcEl.textContent = ''; }
    place();
  }

  // ── 재생하면서 받아 적기: 지금 영상 시간을 녹음 쪽에 알린다 ──
  let recId = null, recTimer = null;
  function reportTime(ended) {
    if (!recId || !video) return;
    const playing = !video.paused && !video.seeking && video.readyState >= 3 && !video.ended;
    send({ t: 'recTime', id: recId, wall: Date.now(), vt: video.currentTime, rate: video.playbackRate,
      playing, dur: isFinite(video.duration) ? video.duration : 0, ended: !!ended,
      mute: video.muted || video.volume === 0 });
  }
  const REC_EVENTS = ['play', 'playing', 'pause', 'waiting', 'seeking', 'seeked', 'ratechange', 'volumechange', 'timeupdate'];
  const onRecEvent = (e) => { reportTime(false); if (e && e.type === 'pause') resumeSoon(); };
  // 다른 창을 눌러서 저절로 멈춘 것이면 다시 재생한다. 사용자가 직접 멈춘 것은 그대로 둔다
  let resumes = [];
  function resumeSoon() {
    const v = recVideo;
    setTimeout(() => {
      if (!recId || v !== recVideo || !v.paused || v.ended || v.seeking || document.hasFocus()) return;
      const now = Date.now();
      resumes = resumes.filter((t) => now - t < 30000);
      if (resumes.length >= 8) return;            // 계속 멈추면 억지로 되풀이하지 않는다
      resumes.push(now);
      v.play().catch(() => {});
    }, 400);
  }
  const onRecEnded = () => reportTime(true);
  let recVideo = null;
  function setRecording(id) {
    clearInterval(recTimer); recTimer = null;
    if (recVideo) { REC_EVENTS.forEach((k) => recVideo.removeEventListener(k, onRecEvent)); recVideo.removeEventListener('ended', onRecEnded); recVideo = null; }
    recId = id;
    if (!id || !video) return;
    recVideo = video;
    REC_EVENTS.forEach((k) => recVideo.addEventListener(k, onRecEvent));
    recVideo.addEventListener('ended', onRecEnded);
    recTimer = setInterval(() => reportTime(false), 500);
    reportTime(false);
  }

  // ── 별도 자막 창에 지금 영상 시간을 알린다 ──
  let floatTimer = null, floatVideo = null;
  async function reportFloat() {
    const v = floatVideo;
    if (floatDur === null || !v || !durOk(v, { dur: floatDur })) return;   // 광고 영상은 따라가지 않는다
    const r = await send({ t: 'floatTime', wall: Date.now(), vt: v.currentTime, rate: v.playbackRate,
      playing: !v.paused && !v.seeking && !v.ended && v.readyState >= 3 });
    if (r && r.open === false) setFloat(null);
  }
  const FLOAT_EVENTS = ['play', 'playing', 'pause', 'waiting', 'seeking', 'seeked', 'ratechange', 'ended'];
  function setFloat(dur) {
    clearInterval(floatTimer); floatTimer = null;
    if (floatVideo) FLOAT_EVENTS.forEach((k) => floatVideo.removeEventListener(k, reportFloat));
    floatDur = dur; floatVideo = dur === null ? null : video;
    if (floatVideo) {
      FLOAT_EVENTS.forEach((k) => floatVideo.addEventListener(k, reportFloat));
      floatTimer = setInterval(reportFloat, 500);
      reportFloat();
    }
    place();
  }

  // ── 느린 점검: 영상이 생겼는지, 바뀌었는지 ──
  async function tick() {
    if (!alive()) return stopAll();
    const v = pickVideo();
    if (!v) { if (video) { attach(null); matched = false; place(); if (host) host.style.display = 'none'; } lastSig = ''; return; }
    const changed = v !== video;
    attach(v);
    if (changed) {
      const on = (await send({ t: 'recFor' })) || {};
      setRecording(recId || on.id || null);
      setFloat(typeof on.float === 'number' ? on.float : null);
    }
    const sig = location.href + '|' + (v.currentSrc || '') + '|' + Math.round(isFinite(v.duration) ? v.duration : 0) + '|' + Math.min(3, playlists.size);
    if (sig !== lastSig) {
      lastSig = sig;
      send({ t: 'media', info: mediaInfo(v) });
      await loadSubs();
    }
    place();
  }
  const slowTimer = setInterval(tick, 1000);
  tick();

  addEventListener('resize', place, { passive: true });
  addEventListener('scroll', place, { passive: true, capture: true });
  document.addEventListener('fullscreenchange', () => { place(); render(); });

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.t === 'subsUpdated') loadSubs();
    if (msg && msg.t === 'recStart' && video) setRecording(msg.id);
    if (msg && msg.t === 'recStop') setRecording(null);
    if (msg && msg.t === 'floatStart' && video) setFloat(msg.dur);
    if (msg && msg.t === 'floatStop') setFloat(null);
  });

  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === 'local' && ch.settings) {
      settings = Object.assign({}, LS.DEFAULTS, ch.settings.newValue || {});
      lastIdx = -2; trackSig = '';
      render(); place();
    }
  });
  LS.getSettings().then((s) => { settings = s; place(); }).catch(() => {});
})();
