// ---- Voice to text, shared by the Copilot and the Ask composer ----
// LifeInboxVoice.start({onLevel, onTime, onWords}) starts listening and returns a session:
//   session.done()   -> stop now and resolve with the words heard ('' if none)
//   session.cancel() -> stop and throw the recording away (resolves with null)
//   session.result   -> the same promise, for whoever waits on it
// The server turns speech into text when it can (Whisper on this computer: every browser, voice stays here).
// Otherwise the browser's own speech recognition is used. By default listening never stops on a pause (you decide);
// pass silenceMs to have it finish by itself after that long a pause.
(function () {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const canRecord = Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  const MAX_MS = 60000;
  let engine;  // "local" | "openai" | null
  const ready = fetch('/api/copilot/voice').then(r => (r.ok ? r.json() : null)).then(d => { engine = d && d.engine; }).catch(() => { engine = null; });
  const mode = () => (engine && canRecord ? 'server' : Recognition ? 'browser' : null);

  function friendly(err) {
    const name = err && (err.name || err.error);
    if (name === 'NotAllowedError' || name === 'not-allowed') return 'Microphone access is blocked. Allow it in the address bar.';
    if (name === 'NotFoundError' || name === 'audio-capture') return 'No microphone found.';
    if (name === 'network') return 'This browser can’t turn speech into text.';
    return (err && err.message) || 'Voice didn’t work. Try again.';
  }

  async function startServer(opts) {
    const stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
    const type = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'].find(t => MediaRecorder.isTypeSupported(t)) || '';
    const recorder = new MediaRecorder(stream, type ? {mimeType: type} : undefined);
    const chunks = [];
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = Ctx ? new Ctx() : null;
    let analyser = null;
    if (ctx) { analyser = ctx.createAnalyser(); analyser.fftSize = 1024; ctx.createMediaStreamSource(stream).connect(analyser); }
    const buffer = new Uint8Array(analyser ? analyser.fftSize : 0);
    const started = performance.now();
    let smooth = 0, heard = false, raf = 0, cancelled = false, finished = false, lastVoice = 0;
    let resolve;
    const result = new Promise(r => { resolve = r; });
    const release = () => { cancelAnimationFrame(raf); stream.getTracks().forEach(t => t.stop()); try { ctx && ctx.close(); } catch { /* closed */ } };
    recorder.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
    recorder.onstop = async () => {
      release();
      if (cancelled || !chunks.length) return resolve(cancelled ? null : '');
      opts.onWorking && opts.onWorking();
      const blob = new Blob(chunks, {type: (recorder.mimeType || type || 'audio/webm').split(';')[0]});
      const ext = blob.type.includes('mp4') ? 'm4a' : blob.type.includes('ogg') ? 'ogg' : 'webm';
      const form = new FormData();
      form.append('file', blob, `speech.${ext}`);
      try {
        const r = await fetch('/api/copilot/listen', {method: 'POST', body: form});
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || 'I couldn’t make out the words. Try again.');
        resolve((d.text || '').trim());
      } catch (err) { opts.onError && opts.onError(friendly(err)); resolve(''); }
    };
    const tick = () => {
      if (finished) return;
      const now = performance.now();
      if (analyser) {
        analyser.getByteTimeDomainData(buffer);
        let sum = 0;
        for (let i = 0; i < buffer.length; i++) { const x = (buffer[i] - 128) / 128; sum += x * x; }
        const rms = Math.sqrt(sum / buffer.length);
        smooth = smooth * 0.7 + Math.min(1, rms * 7) * 0.3;  // eased, so the bars glide instead of flicker
        if (rms > 0.03) heard = true;
        if (rms > 0.022) lastVoice = now;                        // the last moment there was real sound
        opts.onLevel && opts.onLevel(smooth, heard);
        // a short pause after you have spoken means you are done (opts.silenceMs), so nobody has to press Done
        if (opts.silenceMs && heard && lastVoice && now - lastVoice > opts.silenceMs && now - started > 900) return stop(false);
      }
      opts.onTime && opts.onTime(now - started, heard);
      if (now - started > MAX_MS) return stop(false);
      raf = requestAnimationFrame(tick);
    };
    function stop(cancel) {
      if (finished) return;
      finished = true;
      cancelled = cancel;
      if (recorder.state !== 'inactive') recorder.stop(); else { release(); resolve(cancel ? null : ''); }
    }
    recorder.start(250);
    raf = requestAnimationFrame(tick);
    return {mode: 'server', result, done: () => { stop(false); return result; }, cancel: () => { stop(true); return result; }};
  }

  function startBrowser(opts) {
    const r = new Recognition();
    r.lang = 'en-IN';  // Indian English, which also catches Hinglish
    r.interimResults = true;
    r.continuous = !opts.silenceMs;  // by default pauses do not end it and done() does; with silenceMs a pause ends it
    let finalText = '', cancelled = false, finished = false, resolve;
    const result = new Promise(res => { resolve = res; });
    const started = performance.now();
    const timer = setInterval(() => { opts.onTime && opts.onTime(performance.now() - started, Boolean(finalText)); if (performance.now() - started > MAX_MS) r.stop(); }, 200);
    r.onresult = event => {
      let interim = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        if (event.results[i].isFinal) finalText += event.results[i][0].transcript; else interim += event.results[i][0].transcript;
      }
      opts.onWords && opts.onWords(finalText, interim);
    };
    r.onerror = event => { if (event.error !== 'aborted' && event.error !== 'no-speech') opts.onError && opts.onError(friendly(event)); };
    r.onend = () => { clearInterval(timer); finished = true; resolve(cancelled ? null : finalText.trim()); };
    r.start();
    return {
      mode: 'browser', result,
      done: () => { if (!finished) r.stop(); return result; },
      cancel: () => { cancelled = true; if (!finished) r.abort(); return result; },
    };
  }

  async function start(opts = {}) {
    await ready;
    const m = mode();
    if (!m) throw new Error('Voice is not set up here.');
    try {
      return m === 'server' ? await startServer(opts) : startBrowser(opts);
    } catch (err) {
      throw new Error(friendly(err));
    }
  }

  window.LifeInboxVoice = {start, ready, mode: () => mode(), engine: () => engine};
})();
