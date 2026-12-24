const $ = (id) => document.getElementById(id);
const ACTIVE = ['queued', 'download', 'stt', 'translate'];
const STAGE = { queued: '차례 대기', download: '1/3 소리 받기', stt: '2/3 받아쓰기', translate: '3/3 번역' };

let tab = null, key = '', pageOk = false, rec = null, settings = null, lastState = null, timer = null;

const call = async (msg) => {
  const r = await chrome.runtime.sendMessage(msg);
  if (r && r.error) throw new Error(r.error);
  return r;
};

function fill(sel, items, value) {
  sel.innerHTML = '';
  for (const [v, label] of items) {
    const o = document.createElement('option'); o.value = v; o.textContent = label; sel.appendChild(o);
  }
  sel.value = value;
}

function showMsg(text) { $('msg').hidden = !text; $('msg').textContent = text || ''; }

async function loadRec() {
  const k = 'sub:' + key;
  rec = (await chrome.storage.local.get(k))[k] || null;
}

function download(name, text) {
  const blob = new Blob(['\ufeff' + text], { type: 'text/plain;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

function render() {
  const st = lastState || { health: null, jobs: {} };
  const h = st.health;
  $('helper').className = 'pill ' + (h ? 'on' : 'off');
  $('helper').textContent = h ? '도우미 연결됨' : '도우미 꺼짐';
  $('helperHelp').hidden = !!h || lastState === null;
  const trBad = h && h.translator && !h.translator.ok;
  $('trWarn').hidden = !trBad;
  if (trBad) $('trWarn').textContent = '번역 모델 ' + h.translator.model + ': ' + h.translator.msg;

  const jobs = Object.entries(st.jobs || {}).map(([id, j]) => Object.assign({ id }, j));
  const mine = jobs.filter((j) => j.key === key).sort((a, b) => b.started - a.started)[0];
  const running = mine && ACTIVE.includes(mine.state);
  const cap = st.rec && pageOk && st.rec.tabId === tab.id ? st.rec : null;

  $('pageTitle').textContent = pageOk ? (tab.title || tab.url) : '';
  $('vNoPage').hidden = pageOk;
  $('vCap').hidden = !cap;
  $('vJob').hidden = !(pageOk && running && !cap);
  $('vRec').hidden = !(pageOk && !running && rec && !cap);
  $('vNew').hidden = !(pageOk && !running && !rec && !cap);
  if (cap) {
    showMsg('');
    $('capBar').style.width = (cap.dur ? Math.min(100, (cap.vt || 0) * 100 / cap.dur) : 0) + '%';
    $('capText').textContent = (cap.playing ? '받아 적는 중' : '재생을 기다리는 중') + ' · ' + LS.clock(cap.vt) + ' / ' + LS.clock(cap.dur) + (cap.rate && cap.rate !== 1 ? ' · ' + cap.rate + '배속' : '');
    $('chkListen').checked = !!cap.listen;
    const w = !h || cap.fail > 2 ? '도우미와 연결이 끊겼습니다. start.bat 창을 확인해 주세요.'
      : cap.mute ? '영상이 음소거 상태라 소리를 받지 못합니다. 영상의 음소거를 풀고, 조용히 하려면 아래 "소리 듣기"를 끄세요.'
      : cap.silent ? '20초 넘게 소리가 없습니다. 영상 소리가 켜져 있는지 확인해 주세요.'
      : cap.rate > 1.5 ? '1.5배속보다 빠르면 받아쓰기가 많이 틀립니다.' : '';
    $('capWarn').hidden = !w; $('capWarn').textContent = w;
  }

  if (running) {
    $('jobBar').style.width = (mine.state === 'queued' ? 0 : mine.pct) + '%';
    $('jobText').textContent = (STAGE[mine.state] || '') + ' · ' + (mine.offline ? '도우미 연결이 끊겼습니다. 다시 켜면 이어서 확인합니다.' : (mine.text || ''));
    $('btnCancel').onclick = async () => { await call({ t: 'cancel', id: mine.id }); refresh(); };
  } else if (mine && (mine.state === 'error') && !rec && !cap) {
    showMsg('만들지 못했습니다: ' + (mine.text || '') + (mine.kind === 'link' ? '\n\n→ 이 사이트에서는 "재생하면서 받아 적기"를 써 보세요.' : ''));
  }

  if (rec && !running) {
    $('recInfo').textContent = '자막 ' + rec.cues.length + '줄 · ' + LS.clock(rec.dur);
    $('offset').textContent = ((rec.offset || 0) > 0 ? '+' : '') + (rec.offset || 0).toFixed(1) + '초';
    $('recWarn').hidden = !rec.warn; $('recWarn').textContent = rec.warn || '';
    $('sceneNote').hidden = !rec.note; $('sceneNote').textContent = rec.note ? '지난번에 파악한 장면: ' + rec.note : '';
  }
  $('vPick').hidden = !!running || !!cap || !(picks.length || pageOk);
  $('rowFile').hidden = !pageOk;
  $('pick').hidden = !picks.length;
  $('btnFloat').hidden = !picks.length;
  $('btnFloat').disabled = !h;
  $('btnStart').disabled = !h;
  $('btnRedo').disabled = !h;
  $('btnCap').disabled = !h || !!st.rec;

  const others = jobs.filter((j) => j.key !== key && (ACTIVE.includes(j.state) || j.state === 'error'))
    .sort((a, b) => a.started - b.started);
  $('others').hidden = others.length === 0;
  $('jobList').innerHTML = '';
  for (const j of others) {
    const li = document.createElement('li');
    const name = document.createElement('div'); name.className = 'name';
    const t = document.createElement('div'); t.textContent = j.title || j.url;
    const s = document.createElement('small');
    s.textContent = j.state === 'error' ? '실패: ' + (j.text || '') : (STAGE[j.state] || '') + (j.state === 'queued' ? '' : ' ' + Math.round(j.pct || 0) + '%');
    name.append(t, s);
    const b = document.createElement('button');
    b.textContent = j.state === 'error' ? '지우기' : '취소';
    b.onclick = async () => { await call({ t: j.state === 'error' ? 'dismiss' : 'cancel', id: j.id }); refresh(); };
    li.append(name, b);
    $('jobList').appendChild(li);
  }
}

let prevDone = '';
async function refresh() {
  try { lastState = await call({ t: 'state' }); } catch (e) { lastState = { health: null, jobs: {} }; }
  // 방금 끝난 작업이 있으면 저장된 자막을 다시 읽는다
  const doneSig = Object.entries(lastState.jobs || {}).filter(([, j]) => j.state === 'done').map(([id]) => id).join(',');
  if (doneSig !== prevDone) { prevDone = doneSig; if (pageOk) await loadRec(); }
  render();
}

let picks = [], pageDur = 0;
async function loadPicks() {
  const r = await call({ t: 'listSubs', tabId: tab && tab.id, url: pageOk ? tab.url : '' }).catch(() => ({ items: [] }));
  picks = r.items; pageDur = r.dur || 0;
  fill($('pick'), picks.map((p) => [p.key, (p.near ? '★ ' : '') + (p.title || p.key).slice(0, 40) + ' · ' + LS.clock(p.dur)]), '');
  $('pick').value = picks.some((p) => p.key === key) ? key : (picks[0] || {}).key || '';
  if (!rec && picks[0] && picks[0].near) $('vPick').open = true;
  pickNote();
}
function pickNote() {
  const p = picks.find((x) => x.key === $('pick').value);
  $('btnAttach').hidden = !pageOk || !p || p.key === key;
  $('pickNote').textContent = !p ? '' : p.near ? '★ 지금 영상과 길이가 같습니다.'
    : pageDur && p.dur ? '지금 영상은 ' + LS.clock(pageDur) + '로 길이가 다릅니다. 많이 다르면 붙여도 나오지 않습니다.'
    : '별도 창은 어떤 화면 위에든 띄울 수 있습니다.';
}

async function saveRec() {
  await chrome.storage.local.set({ ['sub:' + key]: rec });
  await call({ t: 'changed', key });
}

async function init() {
  settings = await LS.getSettings();
  const forced = new URLSearchParams(location.search).get('tabId');   // 창으로 따로 열어 볼 때
  if (forced) tab = await chrome.tabs.get(Number(forced));
  else [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  pageOk = !!(tab && tab.url && /^https?:\/\//.test(tab.url));
  key = pageOk ? LS.keyOf(tab.url) : '';
  fill($('lang'), LS.LANGS, settings.lang);
  fill($('tone'), LS.TONES, settings.tone);
  fill($('tone2'), LS.TONES, settings.tone);
  fill($('target'), LS.TARGETS, settings.target);
  fill($('target2'), LS.TARGETS, settings.target);
  fill($('show'), LS.SHOWS, settings.show);
  $('show').onchange = () => LS.setSettings({ show: $('show').value });
  $('chkEnabled').checked = settings.enabled;
  if (pageOk) await loadRec();
  await loadPicks();
  render();

  $('pick').onchange = pickNote;
  $('btnAttach').onclick = async () => {
    try { await call({ t: 'attachSub', from: $('pick').value, url: tab.url, tabId: tab.id }); showMsg(''); await loadRec(); await loadPicks(); $('vPick').open = false; }
    catch (e) { showMsg('붙이지 못했습니다: ' + e.message); }
    render();
  };
  $('btnFile').onclick = () => $('file').click();
  $('file').onchange = async () => {
    const f = $('file').files[0];
    if (!f) return;
    try {
      const buf = new Uint8Array(await f.arrayBuffer());
      let text;
      try { text = new TextDecoder(buf[0] === 0xff && buf[1] === 0xfe ? 'utf-16le' : 'utf-8', { fatal: true }).decode(buf); }
      catch (e) { text = new TextDecoder('euc-kr').decode(buf); }      // 옛 한글 자막
      const p = LS.parseSubs(f.name, text);
      if (!p.cues.length) throw new Error('자막을 찾지 못했습니다');
      await call({ t: 'importSub', url: tab.url, title: p.title || f.name.replace(/\.[^.]+$/, ''), dur: p.dur, cues: p.cues });
      showMsg(''); await loadRec(); await loadPicks(); $('vPick').open = false;
    } catch (e) { showMsg('파일을 읽지 못했습니다: ' + e.message); }
    $('file').value = ''; render();
  };
  $('btnFloat').onclick = async () => {
    showMsg(''); $('btnFloat').disabled = true;
    try { await call({ t: 'floatOpen', key: $('pick').value, tabId: pageOk ? tab.id : 0 }); }
    catch (e) { showMsg('창을 띄우지 못했습니다: ' + e.message); }
    render();
  };
  $('btnStart').onclick = async () => {
    showMsg('');
    $('btnStart').disabled = true;
    try {
      await call({ t: 'start', tabId: tab.id, url: tab.url, title: tab.title || '', lang: $('lang').value, tone: $('tone').value, target: $('target').value, notes: $('notes').value.trim() });
    } catch (e) { showMsg('시작하지 못했습니다: ' + e.message); }
    refresh();
  };
  $('btnCap').onclick = async () => {
    showMsg('');
    $('btnCap').disabled = true;
    try {
      const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
      await call({ t: 'recStart', streamId, tabId: tab.id, url: tab.url, title: tab.title || '', lang: $('lang').value, tone: $('tone').value, target: $('target').value, notes: $('notes').value.trim(), listen: true });
    } catch (e) { await refresh(); showMsg('시작하지 못했습니다: ' + e.message); return; }
    refresh();
  };
  $('btnCapEnd').onclick = async () => { try { await call({ t: 'recEnd', make: true }); } catch (e) { showMsg(e.message); } refresh(); };
  $('btnCapCancel').onclick = async () => { await call({ t: 'recEnd', make: false }).catch(() => {}); refresh(); };
  $('chkListen').onchange = () => call({ t: 'recListen', on: $('chkListen').checked }).catch(() => {});
  $('btnRedo').onclick = async () => {
    showMsg('');
    try { await call({ t: 'retranslate', key, tone: $('tone2').value, target: $('target2').value, notes: $('notes2').value.trim() }); }
    catch (e) { showMsg('시작하지 못했습니다: ' + e.message); }
    refresh();
  };
  $('chkEnabled').onchange = async () => { settings = await LS.setSettings({ enabled: $('chkEnabled').checked }); };
  document.querySelectorAll('.sync button').forEach((b) => {
    b.onclick = async () => {
      rec.offset = Math.round(((rec.offset || 0) + parseFloat(b.dataset.d)) * 10) / 10;
      await saveRec(); render();
    };
  });
  $('btnSmi').onclick = () => download(LS.fileName(rec.title) + '.smi', LS.toSmi(rec));
  $('btnSrt').onclick = () => download(LS.fileName(rec.title) + '.srt', LS.toSrt(rec));
  $('btnDelete').onclick = async () => {
    if ($('btnDelete').dataset.armed !== '1') {       // 한 번 더 눌러야 지운다
      $('btnDelete').dataset.armed = '1'; $('btnDelete').textContent = '정말 삭제';
      setTimeout(() => { $('btnDelete').dataset.armed = ''; $('btnDelete').textContent = '삭제'; }, 3000);
      return;
    }
    await call({ t: 'remove', key }); rec = null; render();
  };
  $('openOptions').onclick = (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); };

  await refresh();
  timer = setInterval(refresh, 1500);
}

init();
