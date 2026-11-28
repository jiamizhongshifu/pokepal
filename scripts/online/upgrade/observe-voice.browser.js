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

  const interrupted = new WeakSet();
  const disconnect = AudioNode.prototype.disconnect;
  AudioNode.prototype.disconnect = function (...args) {
    const result = disconnect.apply(this, args);
    if (output.has(this) && (!args.length || args[0] === this.context.destination || typeof args[0] === 'number')) {
      output.delete(this);
      interrupted.add(this);
    }
    return result;
  };
  const stop = AudioBufferSourceNode.prototype.stop;
  AudioBufferSourceNode.prototype.stop = function (...args) {
    interrupted.add(this);
    return stop.apply(this, args);
  };
  const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (...args) {
    const result = start.apply(this, args);
    if (!replayed || !document.querySelector('.task-listen') || this.loop ||
        !output.has(this) || !buffers.has(this.buffer)) return result;
    const data = this.buffer.getChannelData(0);
    let peak = 0;
    for (let i = 0; i < data.length; i += 16) peak = Math.max(peak, Math.abs(data[i]));
    const started = performance.now();
    const began = this.context.currentTime;
    const seconds = this.buffer.duration / this.playbackRate.value;
    const running = this.context.state === 'running';
    const stateChanged = () => {
      if (this.context.state !== 'running') interrupted.add(this);
    };
    this.context.addEventListener('statechange', stateChanged);
    window.dispatchEvent(new CustomEvent('qa-prompt-start', {detail: {seconds}}));
    this.addEventListener('ended', async () => {
      this.context.removeEventListener('statechange', stateChanged);
      const elapsed = this.context.currentTime - began;
      const ended = performance.now();
      const delivered = window.__releaseTiming?.delivered;
      if (!interrupted.has(this) && running && peak > .001 && seconds > .15 && elapsed + .04 >= seconds) {
        events.push({digest: await buffers.get(this.buffer), seconds, elapsed, peak, started, ended,
          duringUpdate: started <= delivered && delivered < ended});
      }
    }, {once: true});
    return result;
  };
})();
