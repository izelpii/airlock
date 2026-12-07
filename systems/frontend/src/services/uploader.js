import { uploadAPI } from './api';

// ─── The upload engine ────────────────────────────────────────────────────────
// upload-spec.md sections 6 and 10.6.
//
// A singleton outside React, like services/socket.js: the upload loop must not
// live in a component, or leaving the Upload tab would stop it. The Upload tab
// and the top menu both subscribe to it.
//
// A file goes up in chunks (the server's chunk_size, 8 MiB) at an offset. The
// gateway refuses any request over 100 MB and the backend has eight request
// threads, so this keeps at most PARALLEL chunk requests in flight - one per
// file, two files at a time. A 409 'offset' means the server already has more
// (a retry that landed, or a resume) and says where to continue. Other failures
// retry with backoff, then the file is given up on without failing the batch.

export const PARALLEL = 2;
export const RETRY_DELAYS = [1000, 2000, 4000, 8000, 16000];
const SPEED_WINDOW_MS = 10000;
const NOTIFY_EVERY_MS = 200;

const errorText = (e) => e?.response?.data?.error || e?.message || 'Upload failed';

class Uploader {
  constructor() {
    this.batches = new Map();     // uploadId -> state
    this.listeners = new Set();
    this.lastNotify = 0;
    this.sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    this.now = () => Date.now();
    this.onBeforeUnload = (e) => {
      if (!this.isSending()) return undefined;
      e.preventDefault();
      // Browsers show their own wording; this is for the ones that still read it.
      e.returnValue = 'Uploads in progress will pause.';
      return e.returnValue;
    };
  }

  // ── subscribers ────────────────────────────────────────────────────────────

  subscribe(cb) {
    this.listeners.add(cb);
    cb(this.snapshot());
    return () => this.listeners.delete(cb);
  }

  notify(force = false) {
    const t = this.now();
    if (!force && t - this.lastNotify < NOTIFY_EVERY_MS) return;
    this.lastNotify = t;
    const snap = this.snapshot();
    this.listeners.forEach((cb) => cb(snap));
  }

  isSending() {
    return [...this.batches.values()].some((b) => b.status === 'uploading');
  }

  // What the panels draw for this browser's own uploads.
  snapshot() {
    const batches = [...this.batches.values()].map((b) => this.summary(b));
    const sending = batches.filter((b) => b.status === 'uploading');
    const total = sending.reduce((a, b) => a + b.totalBytes, 0);
    const sent = sending.reduce((a, b) => a + b.sentBytes, 0);
    return {
      sending: sending.length > 0,
      percent: total ? Math.min(100, Math.floor((sent * 100) / total)) : 0,
      batches,
    };
  }

  summary(b) {
    const sentBytes = b.files.reduce((a, f) => a + f.sent, 0);
    const current = b.files.filter((f) => f.status === 'uploading')
      .map((f) => ({ fileId: f.id, name: f.path, sent: f.sent, size: f.size }));
    const speed = this.speedOf(b);
    const left = b.totalBytes - sentBytes;
    return {
      catalogId: b.catalogId,
      uploadId: b.uploadId,
      status: b.status,
      error: b.error,
      totalBytes: b.totalBytes,
      sentBytes,
      totalFiles: b.files.length,
      doneFiles: b.files.filter((f) => f.status === 'received').length,
      failedFiles: b.files.filter((f) => f.status === 'failed').length,
      current,
      files: Object.fromEntries(b.files.map((f) => [f.id, { sent: f.sent, status: f.status, error: f.error }])),
      // Shown only once there are 3 s of samples: the first second of an
      // upload says nothing about the next twenty minutes.
      speed: speed && this.now() - b.startedAt >= 3000 ? speed : null,
      secondsLeft: speed && this.now() - b.startedAt >= 3000 && left > 0 ? left / speed : null,
    };
  }

  // Bytes per second over the last SPEED_WINDOW_MS.
  speedOf(b) {
    const t = this.now();
    b.samples = b.samples.filter((s) => t - s.t <= SPEED_WINDOW_MS);
    if (b.samples.length < 2) return null;
    const first = b.samples[0];
    const last = b.samples[b.samples.length - 1];
    const dt = (last.t - first.t) / 1000;
    return dt > 0 ? (last.bytes - first.bytes) / dt : null;
  }

  sample(b) {
    b.samples.push({ t: this.now(), bytes: b.files.reduce((a, f) => a + f.sent, 0) });
  }

  // ── starting, resuming, cancelling ─────────────────────────────────────────

  // staged: {label, files: [{file, path, unzip}]}. Returns the create response.
  async start(catalogId, staged) {
    const entries = staged.files.map((s) => ({
      path: s.path, size: s.file.size, last_modified: s.file.lastModified, unzip: s.unzip,
    }));
    const { data } = await uploadAPI.create(catalogId, { label: staged.label || null, files: entries });
    const byPath = new Map(staged.files.map((s) => [s.path, s.file]));
    const files = data.files.map((r) => ({
      id: r.id, path: r.path, file: byPath.get(r.path), size: byPath.get(r.path)?.size || 0,
      sent: 0, status: 'pending', error: null,
    }));
    this.track(catalogId, data.upload_id, data.chunk_size, files);
    return data;
  }

  // Continue a paused upload: the user chose the files again. They are matched
  // to the upload's rows by path and size; the rest are ignored and counted.
  async resume(catalogId, uploadId, chosen, chunkSize) {
    const rows = [];
    for (let page = 1; ; page += 1) {
      // eslint-disable-next-line no-await-in-loop
      const { data } = await uploadAPI.files(catalogId, uploadId, page, 500);
      rows.push(...data.files);
      if (rows.length >= data.total || !data.files.length) break;
    }
    const byKey = new Map(chosen.map((s) => [`${s.path}|${s.file.size}`, s.file]));
    const waiting = rows.filter((r) => r.status === 'pending' || r.status === 'uploading');
    const files = [];
    const missing = [];
    waiting.forEach((r) => {
      const file = byKey.get(`${r.original_path}|${r.size_bytes}`);
      if (file) {
        files.push({ id: r.id, path: r.original_path, file, size: r.size_bytes,
                     sent: r.received_bytes, status: 'pending', error: null });
      } else {
        missing.push(r.original_path);
      }
    });
    const matched = new Set(files.map((f) => `${f.path}|${f.size}`));
    const ignored = chosen.filter((s) => !matched.has(`${s.path}|${s.file.size}`)).length;
    if (files.length) {
      // Received rows count too, so the overall bar starts where it left off.
      rows.filter((r) => r.status === 'received').forEach((r) => files.push({
        id: r.id, path: r.original_path, file: null, size: r.size_bytes,
        sent: r.size_bytes, status: 'received', error: null,
      }));
      this.track(catalogId, uploadId, chunkSize, files);
    }
    return { matched: files.filter((f) => f.file).length, missing, ignored };
  }

  track(catalogId, uploadId, chunkSize, files) {
    const b = {
      catalogId, uploadId, chunkSize: chunkSize || 8 * 1024 * 1024, files,
      totalBytes: files.reduce((a, f) => a + f.size, 0),
      status: 'uploading', error: null, controllers: new Set(),
      samples: [], startedAt: this.now(), cancelled: false,
    };
    this.batches.set(uploadId, b);
    if (typeof window !== 'undefined') window.addEventListener('beforeunload', this.onBeforeUnload);
    this.notify(true);
    b.done = this.run(b);
    return b;
  }

  async cancel(uploadId) {
    const b = this.batches.get(uploadId);
    if (b) {
      b.cancelled = true;
      b.controllers.forEach((c) => c.abort());
      b.status = 'cancelled';
    }
    try {
      if (b) await uploadAPI.cancel(b.catalogId, uploadId);
    } finally {
      this.notify(true);
    }
  }

  forget(uploadId) {
    this.batches.delete(uploadId);
    this.notify(true);
  }

  // ── the loop ───────────────────────────────────────────────────────────────

  async run(b) {
    let next = 0;
    const queue = b.files.filter((f) => f.status === 'pending');
    const worker = async () => {
      while (!b.cancelled && next < queue.length) {
        const f = queue[next];
        next += 1;
        // eslint-disable-next-line no-await-in-loop
        await this.sendFile(b, f);
      }
    };
    await Promise.all(Array.from({ length: PARALLEL }, worker));
    if (b.cancelled) return;
    if (!b.files.some((f) => f.status === 'received')) {
      b.status = 'failed';
      b.error = 'No file could be uploaded.';
      this.notify(true);
      return;
    }
    try {
      b.status = 'completing';
      this.notify(true);
      await uploadAPI.complete(b.catalogId, b.uploadId);
      b.status = 'sent';
    } catch (e) {
      b.status = 'failed';
      b.error = errorText(e);
    }
    this.notify(true);
    if (typeof window !== 'undefined' && !this.isSending()) {
      window.removeEventListener('beforeunload', this.onBeforeUnload);
    }
  }

  async sendFile(b, f) {
    f.status = 'uploading';
    this.notify(true);
    let attempt = 0;
    while (!b.cancelled && f.sent < f.size) {
      const start = f.sent;
      const blob = f.file.slice(start, Math.min(start + b.chunkSize, f.size));
      const controller = new AbortController();
      b.controllers.add(controller);
      try {
        // eslint-disable-next-line no-await-in-loop
        const { data } = await uploadAPI.chunk(
          b.catalogId, b.uploadId, f.id, start, blob,
          (ev) => {
            f.sent = start + (ev.loaded || 0);
            this.sample(b);
            this.notify();
          },
          controller.signal,
        );
        f.sent = data.received_bytes;
        attempt = 0;
        this.sample(b);
        this.notify();
      } catch (e) {
        if (b.cancelled) return;
        const body = e?.response?.data;
        if (e?.response?.status === 409 && body?.code === 'offset') {
          f.sent = body.received_bytes;            // the server knows better
          continue;                                // eslint-disable-line no-continue
        }
        f.sent = start;
        if (attempt >= RETRY_DELAYS.length || (e?.response?.status >= 400 && e?.response?.status < 500)) {
          f.status = 'failed';
          f.error = errorText(e);
          this.notify(true);
          try { await uploadAPI.failFile(b.catalogId, b.uploadId, f.id, f.error); } catch (_) { /* best effort */ }
          return;
        }
        // eslint-disable-next-line no-await-in-loop
        await this.sleep(RETRY_DELAYS[attempt]);
        attempt += 1;
      } finally {
        b.controllers.delete(controller);
      }
    }
    if (!b.cancelled && f.sent >= f.size) {
      f.status = 'received';
      this.notify(true);
    }
  }
}

export { Uploader };
const uploader = new Uploader();
export default uploader;
