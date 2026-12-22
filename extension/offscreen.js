// 탭에서 나는 소리를 받아, 그때의 영상 시간과 함께 도우미로 보낸다
const BLOCK = 4096, RATE = 16000;
let R = null;   // 지금 하는 녹음

const tell = (patch) => chrome.runtime.sendMessage(Object.assign({ t: 'recState', id: R && R.id }, patch)).catch(() => {});

async function start(msg) {
  if (R) throw new Error('이미 다른 영상을 받아 적는 중입니다');
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { mandatory: { chromeMediaSource: 'tab', chromeMediaSourceId: msg.streamId } }, video: false });
  const ctx = new AudioContext({ sampleRate: RATE });
  await ctx.audioWorklet.addModule('pcm.js');
  const src = ctx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ctx, 'pcm', { numberOfOutputs: 1 });
  src.connect(node); node.connect(ctx.destination);      // 연결해 둬야 계속 돈다 (소리는 안 난다)
  // 듣기용은 원래 음질로 따로 내보낸다
  const out = new AudioContext(); const osrc = out.createMediaStreamSource(stream);
  const ogain = out.createGain(); ogain.gain.value = msg.listen ? 1 : 0; osrc.connect(ogain); ogain.connect(out.destination);
  R = { id: msg.id, stream, ctx, out, ogain, clock: null, blocks: [], times: [], sent: 0, loud: Date.now(), dur: 0, chain: Promise.resolve(), fail: 0, tick: 0 };
  node.port.onmessage = (e) => onBlock(e.data);
  stream.getAudioTracks()[0].onended = () => { if (R) tell({ ended: true }); };   // 탭이 닫힘
}

function onBlock(f32) {
  if (!R) return;
  const c = R.clock, now = Date.now();
  if (++R.tick % 8 === 0) report();
  if (!c || !c.playing || now - c.wall > 3000) return;    // 멈춤·버퍼링 중에는 버린다
  const mid = now - (BLOCK / RATE) * 1000;                // 이 블록이 시작된 때
  R.times.push((c.vt + ((mid - c.wall) / 1000) * c.rate).toFixed(3) + '@' + c.rate);
  let peak = 0; const pcm = new Int16Array(BLOCK);
  for (let i = 0; i < BLOCK; i++) { const v = Math.max(-1, Math.min(1, f32[i])); pcm[i] = v * 32767; if (Math.abs(v) > peak) peak = Math.abs(v); }
  if (peak > 0.003) R.loud = now;
  R.blocks.push(pcm); R.sent++;
  if (R.blocks.length >= 8) flush();
}

function report() {
  const c = R.clock;
  tell({ vt: c ? c.vt : 0, dur: R.dur, playing: !!(c && c.playing && Date.now() - c.wall < 3000), secs: R.sent * BLOCK / RATE,
    silent: !!(c && c.playing && R.sent > 40 && Date.now() - R.loud > 20000), mute: !!(c && c.mute), rate: c ? c.rate : 1, fail: R.fail });
}

function flush() {
  const r = R; if (!r || !r.blocks.length) return Promise.resolve();
  const blocks = r.blocks, times = r.times; r.blocks = []; r.times = [];
  r.chain = r.chain.then(async () => {
    for (let k = 0; k < 5; k++) {
      try {
        const res = await fetch(LS.HELPER + '/rec/' + r.id + '/chunk', { method: 'POST', headers: { 'X-Times': times.join(',') }, body: new Blob(blocks) });
        r.fail = res.ok ? 0 : 99;
        return;
      } catch (e) { r.fail++; await new Promise((s) => setTimeout(s, 1000)); }
    }
  });
  return r.chain;
}

async function stop() {
  if (!R) return { dur: 0, secs: 0 };
  const r = R; const p = flush();
  r.stream.getTracks().forEach((t) => { t.onended = null; t.stop(); });
  await p; R = null; r.ctx.close(); r.out.close();
  return { dur: r.dur, secs: r.sent * BLOCK / RATE };
}

chrome.runtime.onMessage.addListener((m, s, reply) => {
  if (m.t === 'recTime') {
    if (R && m.id === R.id) {
      R.clock = m; R.dur = m.dur || R.dur;
      if (m.ended && R.sent > 40) tell({ ended: true });
    }
    return false;
  }
  if (m.t === 'offStart') { start(m).then(() => reply({ ok: true })).catch((e) => { R = null; reply({ error: String(e.message || e) }); }); return true; }
  if (m.t === 'offStop') { stop().then(reply); return true; }
  if (m.t === 'offListen') { if (R) R.ogain.gain.value = m.on ? 1 : 0; reply({ ok: true }); return false; }
  return false;
});
