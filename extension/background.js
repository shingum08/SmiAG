// 도우미 프로그램과 이야기하고, 자막을 저장하고, 영상 페이지에 내어 준다
importScripts('common.js');

const ACTIVE = ['queued', 'download', 'stt', 'translate'];

async function helper(path, body) {
  const opt = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  const r = await fetch(LS.HELPER + path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(j.error || ('HTTP ' + r.status)); e.status = r.status; throw e; }
  return j;
}

const getJobs = async () => (await chrome.storage.local.get('jobs')).jobs || {};
const setJobs = (jobs) => chrome.storage.local.set({ jobs });

async function refreshBadge(jobs, justDone) {
  const n = Object.values(jobs).filter((j) => ACTIVE.includes(j.state)).length;
  if (n) {
    await chrome.action.setBadgeBackgroundColor({ color: '#3b6fd4' });
    await chrome.action.setBadgeText({ text: String(n) });
    chrome.alarms.create('poll', { periodInMinutes: 0.5 });
  } else {
    chrome.alarms.clear('poll');
    if (justDone) {
      await chrome.action.setBadgeBackgroundColor({ color: '#2e9e5b' });
      await chrome.action.setBadgeText({ text: '✓' });
    }
  }
}

async function notifyTabs(key) {
  const tabs = await chrome.tabs.query({});
  for (const t of tabs) {
    if (t.url && LS.keyOf(t.url) === key) chrome.tabs.sendMessage(t.id, { t: 'subsUpdated' }).catch(() => {});
  }
}

async function saveResult(job, result) {
  const k = 'sub:' + job.key;
  const old = (await chrome.storage.local.get(k))[k];
  const rec = {
    key: job.key, url: job.url,
    title: job.title || result.title || (old && old.title) || job.url,
    dur: result.dur || (old && old.dur) || 0,
    created: Date.now(),
    offset: old ? (old.offset || 0) : 0,
    note: result.note || '', warn: result.warn || '',
    translator: result.translator || '',
    cues: result.cues || [],
  };
  const idx = (await chrome.storage.local.get('idx')).idx || {};
  idx[job.key] = { url: rec.url, title: rec.title, dur: rec.dur, n: rec.cues.length, created: rec.created };
  await chrome.storage.local.set({ [k]: rec, idx });
  notifyTabs(job.key);
}

let polling = null;
function pollJobs() {
  if (!polling) polling = doPoll().finally(() => { polling = null; });
  return polling;
}

async function doPoll() {
  const jobs = await getJobs();
  let changed = false, done = false;
  for (const [id, j] of Object.entries(jobs)) {
    if (!ACTIVE.includes(j.state)) {
      if (Date.now() - (j.ended || j.started) > 12 * 3600 * 1000) { delete jobs[id]; changed = true; }
      continue;
    }
    try {
      const s = await helper('/jobs/' + id);
      j.state = s.state; j.pct = s.pct; j.text = s.text; j.offline = false;
      if (s.state === 'done') {
        await saveResult(j, s.result || {});
        j.ended = Date.now(); done = true;
        if (s.result && s.result.warn) j.text = s.result.warn;
      } else if (!ACTIVE.includes(s.state)) {
        j.ended = Date.now();
      }
      changed = true;
    } catch (e) {
      if (e.status === 404) {
        j.state = 'error'; j.text = '도우미를 다시 켜면서 작업이 사라졌습니다. 다시 만들어 주세요.'; j.ended = Date.now();
      } else {
        j.offline = true;
      }
      changed = true;
    }
  }
  if (changed) await setJobs(jobs);
  await refreshBadge(jobs, done);
  return jobs;
}

chrome.alarms.onAlarm.addListener((a) => { if (a.name === 'poll') pollJobs(); });
chrome.runtime.onStartup.addListener(() => pollJobs());
chrome.runtime.onInstalled.addListener(async () => {
  pollJobs();
  for (const t of await chrome.tabs.query({ url: ['http://*/*', 'https://*/*'] })) await wake(t.id);
});

// 이미 열려 있던 탭에는 영상 따라가기가 안 들어가 있으므로 넣어 준다 (들어 있으면 아무 일도 없다)
async function wake(tabId) {
  try {
    await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, files: ['common.js', 'content.js'] });
  } catch (e) { /* 크롬 설정 화면처럼 넣을 수 없는 탭 */ }
}

// 탭이 닫히면 그 탭에서 본 영상 주소 메모를 지운다
chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove('media:' + tabId));

async function mediaFor(tabId, pageUrl) {
  const k = 'media:' + tabId;
  const frames = ((await chrome.storage.session.get(k))[k]) || {};
  const out = [];
  const add = (u) => { if (u && /^https?:\/\//.test(u) && u !== pageUrl && !out.includes(u)) out.push(u); };
  // 같은 탭에서 먼저 봤던 다른 페이지의 주소는 뺀다
  const list = Object.values(frames).filter((f) => f.page === LS.keyOf(pageUrl)).sort((a, b) => (b.dur || 0) - (a.dur || 0));
  for (const f of list) add(f.src);
  for (const f of list) (f.m3u8 || []).forEach(add);
  for (const f of list) if (!f.top) add(f.frameUrl);
  return { candidates: out.slice(0, 5), expect: list.length ? (list[0].dur || 0) : 0 };
}

// ── 재생하면서 받아 적기 ──
const getRec = async () => (await chrome.storage.session.get('rec')).rec || null;
const setRec = (rec) => (rec ? chrome.storage.session.set({ rec }) : chrome.storage.session.remove('rec'));

async function endRec(make) {
  const rec = await getRec();
  if (!rec) return { ok: true };
  await setRec(null);
  chrome.tabs.sendMessage(rec.tabId, { t: 'recStop' }).catch(() => {});
  const r = (await chrome.runtime.sendMessage({ t: 'offStop' }).catch(() => null)) || {};
  chrome.offscreen.closeDocument().catch(() => {});
  if (!make) { await helper('/rec/' + rec.id + '/cancel', {}).catch(() => {}); return { ok: true }; }
  const j = await helper('/rec/' + rec.id + '/finish', { dur: r.dur || rec.dur || 0 });
  const jobs = await getJobs();
  jobs[j.id] = { key: rec.key, url: rec.url, title: rec.title, kind: 'rec', started: Date.now(), state: j.state, pct: 0, text: j.text };
  await setJobs(jobs);
  await refreshBadge(jobs, false);
  return { ok: true, id: j.id };
}

// ── 별도 자막 창 ──
const getFloat = async () => (await chrome.storage.session.get('float')).float || null;

const handlers = {
  // 저장된 자막을 다른 페이지의 같은 영상에 붙인다
  async attachSub(msg) {
    if (msg.tabId) await wake(msg.tabId);
    const from = (await chrome.storage.local.get('sub:' + msg.from))['sub:' + msg.from];
    if (!from) throw new Error('저장된 자막이 없습니다');
    const key = LS.keyOf(msg.url);
    const rec = Object.assign({}, from, { key, url: msg.url, created: Date.now() });
    const idx = (await chrome.storage.local.get('idx')).idx || {};
    idx[key] = { url: rec.url, title: rec.title, dur: rec.dur, n: rec.cues.length, created: rec.created };
    await chrome.storage.local.set({ ['sub:' + key]: rec, idx });
    notifyTabs(key);
    return { ok: true };
  },
  // 자막 파일을 읽어 이 페이지에 붙인다. 길이를 모르면(dur 0) 어떤 영상에든 붙는다
  async importSub(msg) {
    const key = LS.keyOf(msg.url);
    const rec = { key, url: msg.url, title: msg.title, dur: msg.dur || 0, created: Date.now(), offset: 0, note: '', warn: '', translator: '', cues: msg.cues };
    const idx = (await chrome.storage.local.get('idx')).idx || {};
    idx[key] = { url: rec.url, title: rec.title, dur: rec.dur, n: rec.cues.length, created: rec.created };
    await chrome.storage.local.set({ ['sub:' + key]: rec, idx });
    notifyTabs(key);
    return { ok: true };
  },
  async floatOpen(msg) {
    const rec = (await chrome.storage.local.get('sub:' + msg.key))['sub:' + msg.key];
    if (!rec) throw new Error('저장된 자막이 없습니다');
    const old = await getFloat();
    if (old && old.tabId) chrome.tabs.sendMessage(old.tabId, { t: 'floatStop' }).catch(() => {});
    await helper('/float', { title: rec.title, dur: rec.dur, offset: rec.offset || 0, cues: rec.cues.map((c) => ({ s: c.s, e: c.e, ko: c.ko, src: c.src })), show: (await LS.getSettings()).show });
    const float = { tabId: msg.tabId || 0, dur: rec.dur || 0 };
    await chrome.storage.session.set({ float });
    if (float.tabId) await wake(float.tabId);
    if (float.tabId) chrome.tabs.sendMessage(float.tabId, { t: 'floatStart', dur: float.dur }).catch(() => {});
    return { ok: true };
  },
  async floatTime(msg, sender) {
    const f = await getFloat();
    if (!f || !sender.tab || sender.tab.id !== f.tabId) return { open: false };
    const r = await helper('/float/clock', { vt: msg.vt, wall: msg.wall, rate: msg.rate, playing: msg.playing });
    if (!r.open) await chrome.storage.session.remove('float');
    return r;
  },
  // 저장된 자막 목록. 지금 영상과 길이가 비슷한 것부터
  async listSubs(msg) {
    const idx = (await chrome.storage.local.get('idx')).idx || {};
    const dur = msg.url ? (await mediaFor(msg.tabId, msg.url)).expect : 0;
    const near = (it) => !!(dur && it.dur && Math.abs(it.dur - dur) <= 3);
    const items = Object.entries(idx).map(([key, it]) => ({ key, title: it.title, dur: it.dur, created: it.created, near: near(it) }));
    items.sort((a, b) => (b.near - a.near) || (b.created - a.created));
    return { items, dur };
  },

  async recStart(msg) {
    if (await getRec()) throw new Error('이미 다른 영상을 받아 적는 중입니다. 먼저 끝내 주세요.');
    const s = await LS.getSettings();
    const r = await helper('/rec', { url: msg.url, title: msg.title || '', lang: msg.lang || s.lang, tone: msg.tone || s.tone, target: msg.target || s.target, notes: msg.notes || '', skip_interj: s.skipInterj });
    try {
      if (!(await chrome.offscreen.hasDocument())) {
        await chrome.offscreen.createDocument({ url: 'offscreen.html', reasons: ['USER_MEDIA'], justification: '탭 소리를 받아 자막을 만듭니다' });
      }
      const o = await chrome.runtime.sendMessage({ t: 'offStart', id: r.id, streamId: msg.streamId, listen: msg.listen });
      if (!o || o.error) throw new Error((o && o.error) || '소리를 받지 못했습니다');
    } catch (e) { await helper('/rec/' + r.id + '/cancel', {}).catch(() => {}); chrome.offscreen.closeDocument().catch(() => {}); throw e; }
    await setRec({ id: r.id, tabId: msg.tabId, key: LS.keyOf(msg.url), url: msg.url, title: msg.title || '', listen: !!msg.listen, started: Date.now() });
    chrome.tabs.sendMessage(msg.tabId, { t: 'recStart', id: r.id }).catch(() => {});
    chrome.action.setBadgeBackgroundColor({ color: '#c0392b' }); chrome.action.setBadgeText({ text: 'REC' });
    return { ok: true, id: r.id };
  },
  async recState(msg) {
    const rec = await getRec();
    if (!rec || rec.id !== msg.id) return;
    if (msg.ended) return endRec(true);
    delete msg.t;
    await setRec(Object.assign(rec, msg));
  },
  async recFor(msg, sender) {
    const rec = await getRec();
    const f = await getFloat();
    return { id: rec && sender.tab && sender.tab.id === rec.tabId ? rec.id : null,
      float: f && sender.tab && sender.tab.id === f.tabId ? f.dur : null };
  },
  async recEnd(msg) { const r = await endRec(msg.make); if (!msg.make) chrome.action.setBadgeText({ text: '' }); return r; },
  async recListen(msg) { const rec = await getRec(); if (rec) await setRec(Object.assign(rec, { listen: msg.on })); await chrome.runtime.sendMessage({ t: 'offListen', on: msg.on }).catch(() => {}); return { ok: true }; },

  // 영상이 있는 프레임이 알려 주는 정보
  async media(msg, sender) {
    if (!sender.tab) return;
    const k = 'media:' + sender.tab.id;
    const frames = ((await chrome.storage.session.get(k))[k]) || {};
    frames[sender.frameId] = Object.assign({ top: sender.frameId === 0, page: LS.keyOf(sender.tab.url || '') }, msg.info);
    await chrome.storage.session.set({ [k]: frames });
  },

  // 영상 프레임이 "이 페이지 자막 있나요?" 하고 묻는다
  async getSubs(msg, sender) {
    if (!sender.tab || !sender.tab.url) return { rec: null };
    const k = 'sub:' + LS.keyOf(sender.tab.url);
    return { rec: (await chrome.storage.local.get(k))[k] || null };
  },

  async state(msg) {
    let health = null;
    try { health = await helper('/health'); } catch (e) { health = null; }
    const jobs = await pollJobs();
    chrome.action.getBadgeText({}).then((t) => { if (t === '✓') chrome.action.setBadgeText({ text: '' }); });
    return { health, jobs, rec: await getRec() };
  },

  async start(msg) {
    const key = LS.keyOf(msg.url);
    const s = await LS.getSettings();
    const media = await mediaFor(msg.tabId, msg.url);
    const body = {
      url: msg.url, title: msg.title || '', candidates: media.candidates, expect: media.expect,
      lang: msg.lang || s.lang, tone: msg.tone || s.tone, target: msg.target || s.target, notes: msg.notes || '', skip_interj: s.skipInterj,
    };
    const r = await helper('/jobs', body);
    const jobs = await getJobs();
    jobs[r.id] = { key, url: msg.url, title: msg.title || '', kind: 'link', started: Date.now(), state: r.state, pct: 0, text: r.text };
    await setJobs(jobs);
    await refreshBadge(jobs, false);
    return { ok: true, id: r.id };
  },

  async retranslate(msg) {
    const k = 'sub:' + msg.key;
    const rec = (await chrome.storage.local.get(k))[k];
    if (!rec) throw new Error('저장된 자막이 없습니다');
    const s = await LS.getSettings();
    const body = {
      url: rec.url, title: rec.title, dur: rec.dur, tone: msg.tone || s.tone, target: msg.target || s.target, notes: msg.notes || '',
      skip_interj: s.skipInterj, cues: rec.cues.map((c) => ({ s: c.s, e: c.e, src: c.src, lang: c.lang })),
    };
    const r = await helper('/retranslate', body);
    const jobs = await getJobs();
    jobs[r.id] = { key: msg.key, url: rec.url, title: rec.title, kind: 'retranslate', started: Date.now(), state: r.state, pct: 0, text: r.text };
    await setJobs(jobs);
    await refreshBadge(jobs, false);
    return { ok: true, id: r.id };
  },

  async cancel(msg) {
    try { await helper('/jobs/' + msg.id + '/cancel', {}); } catch (e) { /* 도우미가 꺼져 있어도 목록에서는 지운다 */ }
    const jobs = await getJobs();
    if (jobs[msg.id]) { jobs[msg.id].state = 'cancelled'; jobs[msg.id].text = '취소됨'; jobs[msg.id].ended = Date.now(); }
    await setJobs(jobs);
    await refreshBadge(jobs, false);
    return { ok: true };
  },

  async dismiss(msg) {
    const jobs = await getJobs();
    delete jobs[msg.id];
    await setJobs(jobs);
    return { ok: true };
  },

  async remove(msg) {
    const idx = (await chrome.storage.local.get('idx')).idx || {};
    delete idx[msg.key];
    await chrome.storage.local.remove('sub:' + msg.key);
    await chrome.storage.local.set({ idx });
    notifyTabs(msg.key);
    return { ok: true };
  },

  async changed(msg) { notifyTabs(msg.key); return { ok: true }; },
};

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const h = msg && handlers[msg.t];
  if (!h) return false;
  h(msg, sender).then((r) => sendResponse(r === undefined ? { ok: true } : r))
    .catch((e) => sendResponse({ error: String((e && e.message) || e) }));
  return true;
});
