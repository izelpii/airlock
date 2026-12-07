import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import UploadTab from './UploadTab';

// The tab that joins the drop zone, the engine, the panel and the history.

global.IS_REACT_ACT_ENVIRONMENT = true;

const mockState = { started: [], resumed: [], startResult: null, resumeResult: null, dropProps: null,
  panelProps: null, historyProps: null, subscriber: null };

jest.mock('../services/api', () => ({
  uploadAPI: { config: () => Promise.resolve({ data: { chunk_size: 4, extensions: {}, ignored: {} } }) },
}));
jest.mock('../services/uploader', () => ({
  __esModule: true,
  default: {
    snapshot: () => ({ sending: false, percent: 0, batches: [] }),
    subscribe: (cb) => { mockState.subscriber = cb; return () => {}; },
    start: (c, staged) => { mockState.started.push([c, staged]); return Promise.resolve(mockState.startResult); },
    resume: (c, id, files, chunk) => { mockState.resumed.push([c, id, files.length, chunk]); return Promise.resolve(mockState.resumeResult); },
  },
}));
jest.mock('./UploadDropZone', () => (props) => { mockState.dropProps = props; return <div data-testid="drop">{props.resumeFor ? 'resume' : 'new'}</div>; });
jest.mock('./UploadPanel', () => ({
  __esModule: true,
  UPLOAD_ACTIVE_STATUSES: ['uploading', 'paused', 'unpacking', 'queued'],
  default: (props) => { mockState.panelProps = props; return <div data-testid="panel">{props.uploadId}</div>; },
}));
jest.mock('./UploadHistory', () => ({
  __esModule: true,
  HISTORY_WIDTH: 340,
  default: (props) => { mockState.historyProps = props; return <div data-testid="history" />; },
}));

let container;
let root;
beforeEach(() => {
  Object.assign(mockState, { started: [], resumed: [], dropProps: null, panelProps: null, historyProps: null });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

const settle = async () => { for (let i = 0; i < 3; i += 1) { await act(async () => { await new Promise((r) => setTimeout(r, 5)); }); } };
const mount = async (props) => { await act(async () => { root.render(<UploadTab catalogId={7} {...props} />); }); await settle(); };
const panel = () => container.querySelector('[data-testid="panel"]');

it('starts an upload, shows it, and passes on what the server refused', async () => {
  mockState.startResult = { upload_id: 12, refused: [{ path: 'a.pdf', reason: 'Not a photo' }], disk: { severity: 'warning' } };
  await mount({ canUpload: true });
  expect(panel()).toBeNull();
  expect(container.textContent).toContain('Nothing is uploading');
  await act(async () => { await mockState.dropProps.onStart({ label: 'x', files: [{ path: 'a.jpg' }] }); });
  await settle();
  expect(mockState.started[0][0]).toBe(7);
  expect(panel().textContent).toBe('12');
  expect(container.textContent).toContain('a.pdf (Not a photo)');
  expect(container.textContent).toContain('nearly full');
});

it('shows the newest active upload from the history when none was picked', async () => {
  await mount({ canUpload: true });
  await act(async () => { mockState.historyProps.onLoaded([{ id: 5, status: 'imported' }, { id: 4, status: 'queued' }]); });
  expect(panel().textContent).toBe('4');
  await act(async () => { mockState.historyProps.onSelect({ id: 5 }); });
  expect(panel().textContent).toBe('5');
});

it('resumes: the drop zone asks again, and the engine matches the files', async () => {
  mockState.resumeResult = { matched: 2, missing: ['c.jpg'], ignored: 1 };
  await mount({ canUpload: true });
  await act(async () => { mockState.historyProps.onResume({ id: 8, folder: 'upload-008' }); });
  expect(container.querySelector('[data-testid="drop"]').textContent).toBe('resume');
  await act(async () => { await mockState.dropProps.onStart({ files: [{ path: 'a' }, { path: 'b' }, { path: 'z' }] }); });
  await settle();
  expect(mockState.resumed).toEqual([[7, 8, 3, 4]]);
  expect(panel().textContent).toBe('8');
  expect(container.textContent).toContain('1 of the files you chose are not part of this upload');
  expect(container.textContent).toContain('1 file(s) it waits for were not chosen');
  expect(container.querySelector('[data-testid="drop"]').textContent).toBe('new');
});

it('says so when none of the chosen files belong to the upload', async () => {
  mockState.resumeResult = { matched: 0, missing: ['a'], ignored: 3 };
  await mount({ canUpload: true });
  await act(async () => { mockState.historyProps.onResume({ id: 8, folder: 'upload-008' }); });
  await act(async () => { await mockState.dropProps.onStart({ files: [{ path: 'z' }] }); });
  await settle();
  expect(container.textContent).toContain('None of those files belong to this upload.');
});

it('has no drop zone for a viewer', async () => {
  await mount({ canUpload: false });
  expect(container.querySelector('[data-testid="drop"]')).toBeNull();
  expect(container.textContent).toContain('Uploading needs editor access.');
});
