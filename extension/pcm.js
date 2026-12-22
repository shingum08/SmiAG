// 소리를 4096개씩 끊어 넘긴다
class Pcm extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(4096); this.n = 0; }
  process(inputs) {
    const ch = inputs[0];
    const len = ch && ch[0] ? ch[0].length : 128;
    for (let i = 0; i < len; i++) {
      let v = 0;
      if (ch && ch.length) { for (const c of ch) v += c[i]; v /= ch.length; }
      this.buf[this.n++] = v;
      if (this.n === 4096) { this.port.postMessage(this.buf.slice(0)); this.n = 0; }
    }
    return true;
  }
}
registerProcessor('pcm', Pcm);
