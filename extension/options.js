const $ = (id) => document.getElementById(id);

function fill(sel, items) {
  for (const [v, label] of items) {
    const o = document.createElement('option'); o.value = v; o.textContent = label; sel.appendChild(o);
  }
}

function download(name, text) {
  const blob = new Blob(['\ufeff' + text], { type: 'text/plain;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

async function renderList() {
  const idx = (await chrome.storage.local.get('idx')).idx || {};
  const items = Object.entries(idx).sort((a, b) => b[1].created - a[1].created);
  $('empty').hidden = items.length > 0;
  $('list').innerHTML = '';
  for (const [key, it] of items) {
    const li = document.createElement('li');
    const name = document.createElement('div'); name.className = 'name';
    const a = document.createElement('a'); a.href = it.url; a.target = '_blank'; a.rel = 'noreferrer'; a.textContent = it.title || it.url;
    const t = document.createElement('div'); t.appendChild(a);
    const s = document.createElement('small');
    s.textContent = it.n + '줄 · ' + LS.clock(it.dur) + ' · ' + new Date(it.created).toLocaleDateString('ko-KR');
    name.append(t, s);
    const smi = document.createElement('button'); smi.textContent = '.smi';
    smi.onclick = async () => {
      const rec = (await chrome.storage.local.get('sub:' + key))['sub:' + key];
      if (rec) download(LS.fileName(rec.title) + '.smi', LS.toSmi(rec));
    };
    const del = document.createElement('button'); del.textContent = '삭제'; del.className = 'ghost danger';
    del.onclick = async () => {
      if (del.dataset.armed !== '1') {
        del.dataset.armed = '1'; del.textContent = '정말 삭제';
        setTimeout(() => { del.dataset.armed = ''; del.textContent = '삭제'; }, 3000);
        return;
      }
      await chrome.runtime.sendMessage({ t: 'remove', key });
      renderList();
    };
    li.append(name, smi, del);
    $('list').appendChild(li);
  }
}

async function init() {
  fill($('lang'), LS.LANGS);
  fill($('tone'), LS.TONES);
  fill($('show'), LS.SHOWS);
  fill($('target'), LS.TARGETS);
  const s = await LS.getSettings();
  for (const id of ['enabled', 'skipInterj']) {
    $(id).checked = !!s[id];
    $(id).onchange = () => LS.setSettings({ [id]: $(id).checked });
  }
  for (const id of ['size', 'lang', 'tone', 'show', 'target']) {
    $(id).value = s[id];
    $(id).onchange = () => LS.setSettings({ [id]: $(id).value });
  }
  $('pos').value = s.pos;
  $('pos').onchange = () => {
    const v = Math.max(0, Math.min(90, parseInt($('pos').value, 10) || 0));
    $('pos').value = v; LS.setSettings({ pos: v });
  };
  $('shade').value = s.shade;
  $('shade').onchange = () => {
    const v = Math.max(0, Math.min(100, parseInt($('shade').value, 10) || 0));
    $('shade').value = v; LS.setSettings({ shade: v });
  };
  renderList();
  chrome.storage.onChanged.addListener((ch) => { if (ch.idx) renderList(); });
}

init();
