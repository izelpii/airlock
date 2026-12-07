import { Uploader, PARALLEL } from './uploader';

// The upload engine: chunks, offsets, retries, completing, cancelling, resuming.

const mockCalls = { create: [], chunk: [], complete: [], fail: [], cancel: [], files: [] };
let mockChunk;
let inFlight = 0;
let maxInFlight = 0;

jest.mock('./api', () => ({
  uploadAPI: {
    create: (c, body) => {
      mockCalls.create.push(body);
      return Promise.resolve({ data: {
        upload_id: 42, chunk_size: 4,
        files: body.files.map((f, i) => ({ id: i + 1, path: f.path, rel_path: f.path })),
      } });
    },
    chunk: (...args) => {
      mockCalls.chunk.push(args);
      return mockChunk(...args);
    },
    complete: (c, u) => { mockCalls.complete.push(u); return Promise.resolve({ data: {} }); },
    failFile: (c, u, f, err) => { mockCalls.fail.push([f, err]); return Promise.resolve({}); },
    cancel: (c, u) => { mockCalls.cancel.push(u); return Promise.resolve({}); },
    files: (c, u, page) => {
      mockCalls.files.push(page);
      return Promise.resolve({ data: { total: 3, files: [
        { id: 1, original_path: 'a.jpg', size_bytes: 8, received_bytes: 4, status: 'uploading' },
        { id: 2, original_path: 'b.jpg', size_bytes: 4, received_bytes: 4, status: 'received' },
        { id: 3, original_path: 'c.jpg', size_bytes: 6, received_bytes: 0, status: 'pending' },
      ] } });
    },
  },
}));

const file = (text, name = 'x') => new Blob([text], { type: 'image/jpeg' });
const staged = (pairs) => ({ files: pairs.map(([path, text]) => ({ path, file: Object.assign(file(text), { lastModified: 1700 }) })) });

const okChunk = async (c, u, f, offset, blob, onProgress) => {
  inFlight += 1;
  maxInFlight = Math.max(maxInFlight, inFlight);
  await Promise.resolve();
  onProgress({ loaded: blob.size });
  inFlight -= 1;
  return { data: { received_bytes: offset + blob.size } };
};

let up;
beforeEach(() => {
  Object.keys(mockCalls).forEach((k) => { mockCalls[k].length = 0; });
  inFlight = 0;
  maxInFlight = 0;
  mockChunk = okChunk;
  up = new Uploader();
  up.sleep = () => Promise.resolve();
});

it('creates the upload with paths, sizes and dates, then sends 4-byte chunks and completes', async () => {
  await up.start(7, staged([['d/a.jpg', 'abcdefghij'], ['b.jpg', 'xy']]));
  await up.batches.get(42).done;
  expect(mockCalls.create[0].files).toEqual([
    { path: 'd/a.jpg', size: 10, last_modified: 1700, unzip: undefined },
    { path: 'b.jpg', size: 2, last_modified: 1700, unzip: undefined },
  ]);
  const offsets = mockCalls.chunk.filter((c) => c[2] === 1).map((c) => [c[3], c[4].size]);
  expect(offsets).toEqual([[0, 4], [4, 4], [8, 2]]);
  expect(mockCalls.complete).toEqual([42]);
  const s = up.snapshot().batches[0];
  expect(s.status).toBe('sent');
  expect([s.doneFiles, s.sentBytes, s.totalBytes]).toEqual([2, 12, 12]);
});

it('keeps at most two requests in flight', async () => {
  await up.start(7, staged([['a', 'aaaaaaaa'], ['b', 'bbbbbbbb'], ['c', 'cccccccc'], ['d', 'dddd']]));
  await up.batches.get(42).done;
  expect(maxInFlight).toBeLessThanOrEqual(PARALLEL);
});

it('continues from where the server says after a 409 offset', async () => {
  let first = true;
  mockChunk = async (c, u, f, offset, blob, p) => {
    if (first) {
      first = false;
      const err = new Error('offset');
      err.response = { status: 409, data: { code: 'offset', received_bytes: 4 } };
      throw err;
    }
    return okChunk(c, u, f, offset, blob, p);
  };
  await up.start(7, staged([['a.jpg', 'abcdefgh']]));
  await up.batches.get(42).done;
  expect(mockCalls.chunk.map((c) => c[3])).toEqual([0, 4]);
  expect(up.snapshot().batches[0].status).toBe('sent');
});

it('retries a network failure, then gives the file up without failing the rest', async () => {
  mockChunk = async (c, u, f, offset, blob, p) => {
    if (f === 1) throw new Error('Network Error');
    return okChunk(c, u, f, offset, blob, p);
  };
  await up.start(7, staged([['bad.jpg', 'abcd'], ['good.jpg', 'ab']]));
  await up.batches.get(42).done;
  expect(mockCalls.chunk.filter((c) => c[2] === 1)).toHaveLength(6);    // 1 + 5 retries
  expect(mockCalls.fail).toEqual([[1, 'Network Error']]);
  expect(mockCalls.complete).toEqual([42]);
  expect(up.snapshot().batches[0].failedFiles).toBe(1);
});

it('cancel aborts what is in flight and tells the server', async () => {
  let release;
  mockChunk = (c, u, f, offset, blob, p, signal) => new Promise((resolve, reject) => {
    release = resolve;
    signal.addEventListener('abort', () => reject(new Error('aborted')));
  });
  await up.start(7, staged([['a.jpg', 'abcdefgh']]));
  await up.cancel(42);
  await up.batches.get(42).done;
  expect(mockCalls.cancel).toEqual([42]);
  expect(mockCalls.complete).toEqual([]);
  expect(up.snapshot().batches[0].status).toBe('cancelled');
  expect(release).toBeDefined();
});

it('resumes by matching the chosen files on path and size, from the received offset', async () => {
  const result = await up.resume(7, 42, staged([['a.jpg', 'abcdefgh'], ['zzz.jpg', 'q']]).files, 4);
  expect(result).toEqual({ matched: 1, missing: ['c.jpg'], ignored: 1 });
  await up.batches.get(42).done;
  expect(mockCalls.chunk.map((c) => [c[2], c[3]])).toEqual([[1, 4]]);
  const s = up.snapshot().batches[0];
  expect([s.sentBytes, s.totalBytes]).toEqual([12, 12]);
});

it('shows speed and time left only after three seconds', async () => {
  let t = 0;
  up.now = () => t;
  const b = up.track(7, 9, 4, [{ id: 1, path: 'a', file: file('abcdefgh'), size: 8, sent: 0, status: 'pending' }]);
  b.cancelled = true;           // stop the loop; drive the meter by hand
  b.samples = [{ t: 0, bytes: 0 }, { t: 2000, bytes: 2 }];
  b.files[0].sent = 2;
  t = 2000;
  expect(up.summary(b).speed).toBeNull();
  t = 3000;
  b.samples.push({ t: 3000, bytes: 3 });
  b.files[0].sent = 3;
  const s = up.summary(b);
  expect(s.speed).toBe(1);
  expect(s.secondsLeft).toBe(5);
});
