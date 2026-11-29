(() => {
  const captured = { chunks: [], bytes: 0, ended: false, mime: "audio/mp4" };
  const audioBuffers = new WeakSet();
  const originalSourceBuffer = MediaSource.prototype.addSourceBuffer;
  const originalAppend = SourceBuffer.prototype.appendBuffer;
  const originalEnd = MediaSource.prototype.endOfStream;

  MediaSource.prototype.addSourceBuffer = function (mime) {
    const buffer = originalSourceBuffer.call(this, mime);
    if (mime && mime.startsWith("audio/")) {
      captured.chunks = [];
      captured.bytes = 0;
      captured.ended = false;
      captured.mime = mime;
      audioBuffers.add(buffer);
    }
    return buffer;
  };

  SourceBuffer.prototype.appendBuffer = function (data) {
    if (audioBuffers.has(this)) {
      const copy = data instanceof ArrayBuffer
        ? data.slice(0)
        : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
      captured.chunks.push(copy);
      captured.bytes += copy.byteLength;
    }
    return originalAppend.call(this, data);
  };

  MediaSource.prototype.endOfStream = function (...args) {
    captured.ended = true;
    return originalEnd.apply(this, args);
  };

  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const reportProgress = async (audio) => {
    if (typeof window.__rbdSunoProgress !== "function") return;
    const ranges = audio && audio.buffered;
    await window.__rbdSunoProgress({
      bytes: captured.bytes,
      duration: audio && Number.isFinite(audio.duration) ? audio.duration : 0,
      bufferedEnd: ranges && ranges.length ? ranges.end(ranges.length - 1) : 0,
    });
  };

  window.__rbdSunoCapture = {
    async download() {
      let audio;
      for (let attempt = 0; attempt < 200; attempt++) {
        audio = document.querySelector("audio#active-audio-play");
        if (audio) await reportProgress(audio);
        if (audio && Number.isFinite(audio.duration) && audio.duration > 1 && captured.bytes > 0
            && ((!audio.paused && audio.currentTime > 0.2) || (audio.paused && audio.buffered.length))) break;
        await wait(50);
      }
      if (!audio || !Number.isFinite(audio.duration) || !captured.bytes) {
        throw new Error("Suno playback did not start");
      }

      audio.pause();
      audio.currentTime = Math.max(0, audio.duration - 0.01);
      let complete = false;
      for (let attempt = 0; attempt < 300; attempt++) {
        const ranges = audio.buffered;
        await reportProgress(audio);
        if (captured.ended || (ranges.length && ranges.end(ranges.length - 1) >= audio.duration - 0.1)) {
          complete = true;
          break;
        }
        await wait(50);
      }
      if (!complete || captured.bytes < 32000) {
        const ranges = audio.buffered;
        const bufferedEnd = ranges.length ? ranges.end(ranges.length - 1) : 0;
        throw new Error(`Suno playback capture was incomplete (${captured.bytes} bytes, ${bufferedEnd.toFixed(1)}/${audio.duration.toFixed(1)}s buffered, ended=${captured.ended})`);
      }

      const url = URL.createObjectURL(new Blob(captured.chunks, { type: captured.mime }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "suno-capture.m4a";
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    },
  };
})();
