// Observe the native decoder and output without replacing any audio or advancing its clock.
(() => {
  const buffers = new WeakMap();
  const output = new WeakSet();
  const playing = new WeakMap();
  let replayed = false;
  window.__releaseVoiceEvents = [];
  addEventListener('click', event => {
    if (event.target.closest?.('.task-listen .replay, .task-listen .round-hear')) {
      replayed = true;
      window.__releaseVoiceEvents = [];
    }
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
  const disconnect = AudioNode.prototype.disconnect;
  AudioNode.prototype.disconnect = function (...args) {
    const result = disconnect.apply(this, args);
    if (output.has(this) && (!args.length || args[0] === this.context.destination || typeof args[0] === 'number')) {
      output.delete(this);
      const event = playing.get(this);
      if (event) event.reason ??= 'disconnected';
    }
    return result;
  };
  const stop = AudioBufferSourceNode.prototype.stop;
  AudioBufferSourceNode.prototype.stop = function (...args) {
    const result = stop.apply(this, args);
    const event = playing.get(this);
    if (event) event.reason ??= 'stop';
    return result;
  };

  const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (...args) {
    if (!replayed || !document.querySelector('.task-listen') || this.loop ||
        !output.has(this) || !buffers.has(this.buffer)) return start.apply(this, args);

    const data = this.buffer.getChannelData(0);
    let peak = 0;
    for (let i = 0; i < data.length; i += 16) peak = Math.max(peak, Math.abs(data[i]));
    const seconds = this.buffer.duration / this.playbackRate.value;
    // The audio thread can already be playing when start() returns to the observer.
    const began = Math.max(this.context.currentTime, args[0] ?? 0);
    const event = {started: performance.now(), seconds, peak, status: 'playing'};
    if (this.context.state !== 'running') event.reason = this.context.state;
    if (args[1] > 0 || args[2] < this.buffer.duration) event.reason = 'partial-buffer';
    const result = start.apply(this, args);
    playing.set(this, event);
    window.__releaseVoiceEvents.push(event);
    buffers.get(this.buffer).then(hash => { event.digest = hash; });
    const stateChanged = () => {
      if (this.context.state !== 'running') event.reason ??= this.context.state;
    };
    this.context.addEventListener('statechange', stateChanged);
    this.addEventListener('ended', () => {
      this.context.removeEventListener('statechange', stateChanged);
      playing.delete(this);
      event.elapsed = this.context.currentTime - began;
      event.ended = performance.now();
      const delivered = window.__releaseTiming?.delivered;
      event.duringUpdate = event.started <= delivered && delivered < event.ended;
      if (peak <= .001 || seconds <= .15) event.reason ??= 'no-voice';
      if (event.elapsed + .04 < seconds) event.reason ??= 'short-playback';
      event.status = event.reason ? 'incomplete' : 'complete';
    }, {once: true});
    window.dispatchEvent(new CustomEvent('qa-prompt-start', {detail: {seconds}}));
    return result;
  };
})();
