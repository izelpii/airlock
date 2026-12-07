import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import UploadPanel from './UploadPanel';
import UploadHistory from './UploadHistory';

// One upload, live, and the history beside it.

global.IS_REACT_ACT_ENVIRONMENT = true;

const mockState = { batch: null, files: [], list: [], calls: [], socket: {} };

jest.mock('../services/api', () => ({
  uploadAPI: {
    get: (c, u) => { mockState.calls.push(['get', u]); return Promise.resolve({ data: mockState.batch }); },
    files: (c, u, page) => {
      mockState.calls.push(['files', page]);
      return Promise.resolve({ data: { files: mockState.files, total: mockState.total ?? mockState.files.length } });
    },
    cancel: (c, u) => { mockState.calls.push(['cancel', u]); return Promise.resolve({}); },
    list: (c, page) => {
      mockState.calls.push(['list', page]);
      return Promise.resolve({ data: { uploads: mockState.list, total: mockState.listTotal ?? mockState.list.length, per_page: 20 } });
    },
  },
}));
jest.mock('../services/socket', () => ({
  __esModule: true,
  default: {
    connect: () => {},
    onUploadProgress: (cb) => { mockState.socket.progress = cb; return () => {}; },
    onUploadFile: (cb) => { mockState.socket.file = cb; return () => {}; },
    onUploadDone: (cb) => { mockState.socket.done = cb; return () => {}; },
  },
}));

const BATCH = {
  id: 4, folder: 'upload-004', label: 'Trip', status: 'uploading', total_files: 2,
  total_bytes: 2048, received_files: 0, received_bytes: 0,
};

let container;
let root;
beforeEach(() => {
  mockState.batch = { ...BATCH };
  mockState.files = [
    { id: 1, original_path: 'Trip/a.jpg', size_bytes: 1024, received_bytes: 0, status: 'pending' },
    { id: 2, original_path: 'Trip/b.zip', size_bytes: 1024, received_bytes: 1024, status: 'unpacked', unpacked_files: 12, left_out_files: 2 },
  ];
  mockState.list = [];
  mockState.calls = [];
  mockState.total = undefined;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

const settle = async () => { for (let i = 0; i < 3; i += 1) { await act(async () => { await new Promise((r) => setTimeout(r, 5)); }); } };
const render = async (el) => { await act(async () => { root.render(<MemoryRouter>{el}</MemoryRouter>); }); await settle(); };
const button = (re) => [...container.querySelectorAll('button')].find((b) => re.test(b.textContent.trim()));

describe('UploadPanel', () => {
  it('draws this browser\'s upload from the engine: bytes, speed and time left', async () => {
    const local = {
      status: 'uploading', sentBytes: 1024, doneFiles: 1, speed: 512, secondsLeft: 2,
      current: [{ name: 'Trip/a.jpg', sent: 512, size: 1024 }],
      files: { 1: { sent: 512, status: 'uploading' } },
    };
    await render(<UploadPanel catalogId={7} uploadId={4} local={local} canUpload />);
    const overall = container.querySelector('[data-testid="upload-overall"]').textContent;
    expect(overall).toContain('1 of 2 files · 1.0 KB of 2.0 KB');
    expect(overall).toContain('512 B/s');
    expect(overall).toContain('about 2s left');
    expect(container.textContent).toContain('Trip/a.jpg · 512 B of 1.0 KB');
    expect(container.textContent).toContain('unpacked · 12 files (2 left out)');
  });

  it('follows another browser\'s upload through the socket, filtered by catalog and upload', async () => {
    await render(<UploadPanel catalogId={7} uploadId={4} canUpload />);
    await act(async () => {
      mockState.socket.progress({ catalog_id: 8, upload_id: 4, status: 'uploading', received_files: 2, received_bytes: 2048 });
    });
    expect(container.textContent).toContain('0 of 2 files');            // another catalog's
    await act(async () => {
      mockState.socket.progress({ catalog_id: 7, upload_id: 4, status: 'uploading', received_files: 1, received_bytes: 1024,
        current: { name: 'Trip/a.jpg', received_bytes: 100, size_bytes: 1024 } });
    });
    expect(container.textContent).toContain('1 of 2 files');
    await act(async () => { mockState.socket.file({ catalog_id: 7, upload_id: 4, file_id: 1, status: 'failed', error: 'unreadable' }); });
    expect(container.textContent).toContain('unreadable');
  });

  it('shows what the import did once handed over', async () => {
    mockState.batch = { ...BATCH, status: 'queued' };
    await render(<UploadPanel catalogId={7} uploadId={4} canUpload />);
    expect(container.textContent).toContain('Waiting for the import');
    mockState.batch = { ...BATCH, status: 'imported', imported_files: 412, duplicate_files: 18, import_failed_files: 2 };
    await act(async () => { mockState.socket.done({ catalog_id: 7, upload_id: 4, status: 'imported' }); });
    await settle();
    const text = container.querySelector('[data-testid="upload-import-state"]').textContent;
    expect(text).toContain('Imported 412');
    expect(text).toContain('18 already in the catalog');
    expect(text).toContain('2 failed');
  });

  it('offers Cancel while sending and Resume when paused, only to editors', async () => {
    await render(<UploadPanel catalogId={7} uploadId={4} canUpload />);
    expect(button(/Cancel/)).toBeDefined();
    await act(async () => { button(/Cancel/).click(); });
    expect(mockState.calls).toContainEqual(['cancel', 4]);

    mockState.batch = { ...BATCH, status: 'paused' };
    const resumed = [];
    await render(<UploadPanel catalogId={7} uploadId={5} canUpload onResume={(b) => resumed.push(b.id)} />);
    await act(async () => { button(/Resume/).click(); });
    expect(resumed).toEqual([4]);

    await render(<UploadPanel catalogId={7} uploadId={6} canUpload={false} />);
    expect(button(/Resume|Cancel/)).toBeUndefined();
  });

  it('pages the file table 8 at a time', async () => {
    mockState.total = 20;
    await render(<UploadPanel catalogId={7} uploadId={4} canUpload />);
    expect(container.textContent).toContain('1 / 3');
    await act(async () => { button(/^›$/).click(); });
    await settle();
    expect(mockState.calls).toContainEqual(['files', 2]);
  });
});

describe('UploadHistory', () => {
  it('lists uploads with their status, opens one, and offers Resume for a paused one', async () => {
    mockState.list = [
      { id: 9, folder: 'upload-009', label: null, status: 'imported', total_files: 5, imported_files: 3, created_at: '2026-11-28 10:00:00' },
      { id: 8, folder: 'upload-008', label: 'Scans', status: 'paused', total_files: 2, created_at: '2026-11-28 09:00:00' },
    ];
    const picked = [];
    const resumed = [];
    await render(<UploadHistory catalogId={7} canUpload onSelect={(u) => picked.push(u.id)} onResume={(u) => resumed.push(u.id)} />);
    const rows = container.querySelectorAll('[data-testid="upload-history-row"]');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain('upload-009');
    expect(rows[0].textContent).toContain('Imported');
    expect(rows[0].textContent).toContain('3 new');
    expect(rows[1].textContent).toContain('Scans');
    await act(async () => { rows[0].click(); });
    expect(picked).toEqual([9]);
    await act(async () => { button(/^Resume$/).click(); });
    expect(resumed).toEqual([8]);
    expect(picked).toEqual([9]);            // Resume does not also open the row
  });

  it('pages at 20, and says when there is nothing', async () => {
    mockState.listTotal = 45;
    mockState.list = [{ id: 1, folder: 'upload-001', status: 'imported', total_files: 1, created_at: '2026-11-28 10:00:00' }];
    await render(<UploadHistory catalogId={7} />);
    expect(container.textContent).toContain('1 / 3');
    mockState.listTotal = 0;
    mockState.list = [];
    await render(<UploadHistory catalogId={7} refreshKey={2} />);
    expect(container.textContent).toContain('Nothing uploaded yet.');
  });
});
