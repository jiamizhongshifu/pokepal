// Observe the native decoder and output without replacing any audio or advancing its clock.
(() => {
  const buffers = new WeakMap();
  const output = new WeakSet();
  const events = [];
  let replayed = false;
  window.__releaseVoiceEvents = events;
  addEventListener('click', event => {
    if (event.target.closest?.('.task-listen .replay, .task-listen .round-hear')) replayed = true;
  }, true);

  const decode = BaseAudioContext.prototype.decodeAudioData;
  BaseAudioContext.prototype.decodeAudioData = function (bytes, ...args) {
    const hash = crypto.subtle.digest('SHA-256', bytes.slice(0)).then(array =>
      Array.from(new Uint8Array(array), byte => byte.toString(16).padStart(2, '0')).join(''));
    const result = decode.call(this, bytes, ...args);
    result.then(buffer => buffers.set(buffer, hash), () => {});
    return result;
  };

  const connect = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (target, ...args) {
    const result = connect.call(this, target, ...args);
    if (target === this.context.destination) output.add(this);
    return result;
  };

  const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (...args) {
    const result = start.apply(this, args);
    if (!replayed || !document.querySelector('.task-listen') || this.loop ||
        !output.has(this) || !buffers.has(this.buffer)) return result;
    const data = this.buffer.getChannelData(0);
    let peak = 0;
    for (let i = 0; i < data.length; i += 16) peak = Math.max(peak, Math.abs(data[i]));
    const began = this.context.currentTime;
    const seconds = this.buffer.duration / this.playbackRate.value;
    const running = this.context.state === 'running';
    this.addEventListener('ended', async () => {
      const elapsed = this.context.currentTime - began;
      if (running && peak > .001 && seconds > .15 && elapsed >= seconds * .9) {
        events.push({digest: await buffers.get(this.buffer), seconds, elapsed, peak});
      }
    }, {once: true});
    return result;
  };
})();
