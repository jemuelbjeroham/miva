// MIVA page audio bridge. Injected before Meet's own scripts.
// IN : taps every remote WebRTC audio track (per track + a mix), downsamples to 16 kHz PCM16 and hands it to
//      Python via the exposed binding window.__mivaAudio(sourceId, base64, captureEpochMs).
// OUT: getUserMedia() returns a stream fed by window.__mivaPlay(base64, rate); __mivaFlush() stops playback.
(() => {
  if (window.__miva) return;
  const OUT_RATE = 16000, BLOCK = 4096;
  const M = (window.__miva = { pcs: 0, trackEvents: 0, tracks: {}, ctx: null, mixIn: null, micDest: null, playing: [], queueEnd: 0 });

  const ctx = () => {
    if (!M.ctx) {
      M.ctx = new AudioContext();
      const mute = M.ctx.createGain(); mute.gain.value = 0; mute.connect(M.ctx.destination);
      M.mute = mute;
      M.mixIn = M.ctx.createGain();
      M.micDest = M.ctx.createMediaStreamDestination();
      tapNode(M.mixIn, 'mix');
    }
    if (M.ctx.state === 'suspended') M.ctx.resume();
    return M.ctx;
  };

  const b64 = (i16) => {
    let s = ''; const u8 = new Uint8Array(i16.buffer);
    for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(s);
  };

  const downsample = (f32, inRate) => {
    const ratio = inRate / OUT_RATE, n = Math.floor(f32.length / ratio), out = new Int16Array(n);
    for (let i = 0; i < n; i++) {
      const x = f32[Math.min(f32.length - 1, Math.round(i * ratio))];
      out[i] = Math.max(-1, Math.min(1, x)) * 0x7fff;
    }
    return out;
  };

  function tapNode(node, id) {
    const c = M.ctx, proc = c.createScriptProcessor(BLOCK, 1, 1);
    proc.onaudioprocess = (e) => {
      const data = e.inputBuffer.getChannelData(0);
      const started = Date.now() - (data.length / c.sampleRate) * 1000;
      if (window.__mivaAudio) window.__mivaAudio(id, b64(downsample(data, c.sampleRate)), started);
    };
    node.connect(proc); proc.connect(M.mute);
    return proc;
  }

  function tapTrack(track) {
    if (track.kind !== 'audio' || M.tracks[track.id]) return;
    // Chrome only decodes a remote WebRTC track into Web Audio while some media element is playing it;
    // otherwise createMediaStreamSource yields pure zeros. Keep a hidden, muted <audio> sink per track.
    const sink = new Audio(); sink.muted = true; sink.srcObject = new MediaStream([track]);
    sink.play().catch(() => {});
    const c = ctx(), src = c.createMediaStreamSource(new MediaStream([track]));
    src.connect(M.mixIn);
    const proc = tapNode(src, 'track:' + track.id);
    M.tracks[track.id] = { src, proc, sink };
    track.addEventListener('ended', () => {
      proc.disconnect(); src.disconnect(); sink.pause(); sink.srcObject = null; delete M.tracks[track.id];
    });
  }

  // Real Meet (seen 2026-11-28) decodes remote audio itself and plays it through its own AudioContexts:
  // its WebRTC receiver tracks carry no samples. So also tap everything a page AudioContext sends to its
  // speakers: each foreign context gets a collector, mirrored into our mix via a MediaStream.
  M.collectors = new Map(); M.playoutTaps = 0;
  const collectorFor = (c) => {
    let col = M.collectors.get(c);
    if (!col) {
      col = c.createGain();
      const out = c.createMediaStreamDestination();
      col.connect(out);
      const src = ctx().createMediaStreamSource(out.stream);
      src.connect(M.mixIn);
      M.collectors.set(c, col);
    }
    return col;
  };
  const origConnect = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (dest, ...rest) {
    const r = origConnect.call(this, dest, ...rest);
    try {
      if (dest instanceof AudioDestinationNode && this.context !== M.ctx) {
        origConnect.call(this, collectorFor(this.context));
        M.playoutTaps++;
      }
    } catch (e) { /* never break the page's own audio */ }
    return r;
  };

  const Orig = window.RTCPeerConnection;
  if (Orig) {
    function Wrapped(...args) {
      const pc = new Orig(...args);
      M.pcs++;
      pc.addEventListener('track', (ev) => { M.trackEvents++; tapTrack(ev.track); });
      return pc;
    }
    Wrapped.prototype = Orig.prototype;
    Object.setPrototypeOf(Wrapped, Orig);
    window.RTCPeerConnection = Wrapped;
  }

  const md = navigator.mediaDevices;
  if (md && md.getUserMedia) {
    const orig = md.getUserMedia.bind(md);
    md.getUserMedia = async (c) => {
      if (!c || !c.audio) return orig(c);
      const tracks = [...ctx() && M.micDest.stream.getAudioTracks()];
      if (c.video) { const v = await orig({ video: c.video }); tracks.push(...v.getVideoTracks()); }
      return new MediaStream(tracks);
    };
  }

  window.__mivaPlay = (data, rate) => {
    const c = ctx(), raw = atob(data), n = raw.length >> 1, buf = c.createBuffer(1, n, rate), ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) { let v = raw.charCodeAt(2 * i) | (raw.charCodeAt(2 * i + 1) << 8); if (v >= 0x8000) v -= 0x10000; ch[i] = v / 0x8000; }
    const s = c.createBufferSource(); s.buffer = buf; s.connect(M.micDest);
    const at = Math.max(c.currentTime + 0.02, M.queueEnd); s.start(at); M.queueEnd = at + buf.duration;
    M.playing.push(s); s.onended = () => { M.playing = M.playing.filter((x) => x !== s); };
  };
  window.__mivaFlush = () => { M.playing.forEach((s) => { try { s.stop(); } catch (e) {} }); M.playing = []; M.queueEnd = 0; };
  window.__mivaState = () => ({
    pcs: M.pcs, trackEvents: M.trackEvents, playoutTaps: M.playoutTaps, tracks: Object.keys(M.tracks).length, playing: M.playing.length,
    ctx: M.ctx ? M.ctx.state : 'none',
    audioEls: [...document.querySelectorAll('audio,video')].filter((e) => e.srcObject && e.srcObject.getAudioTracks().length).length,
  });
})();
