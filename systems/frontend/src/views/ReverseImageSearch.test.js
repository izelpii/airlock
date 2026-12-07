import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import ReverseImageSearch, { bandFor } from './ReverseImageSearch';

// documentation/specs/reverseImageSearch-spec.md section 14.4.

const BANDS = { same: 0.95, very: 0.8, similar: 0.6, min_score: 0.5, loose: 0.4 };
const result = (id, extra = {}) => ({
  file_id: id, score: 0.99 - id / 1000, band: id === 1 ? 'same' : 'similar',
  name: `p${id}.jpg`, taken: '2020-05-06T10:00:00', type: 'Photo', thumbnail_url: `/t/${id}`, ...extra,
});

const mockState = {};
const mockCalls = { byImage: [], byFile: [], create: [] };
const STATUS_OK = {
  enabled: true,
  service: { reachable: true, model: 'm', present: true },
  index: { model: 'm', indexed: 100, indexable: 100, failures: 0, loaded: true },
  workflow: { registered: true, running: false },
};

const reset = () => {
  mockState.status = STATUS_OK;
  mockState.answer = { query: { kind: 'upload' }, exact: [], results: [result(1), result(2)], bands: BANDS };
  mockState.error = null;
  mockState.catalog = { id: 7, name: 'Test', role: 'owner' };
  mockCalls.byImage.length = 0;
  mockCalls.byFile.length = 0;
  mockCalls.create.length = 0;
};

jest.mock('../services/api', () => {
  const answer = () => (mockState.error
    ? Promise.reject({ response: { status: mockState.error.status, data: mockState.error.data } })
    : Promise.resolve({ data: mockState.answer }));
  return {
    __esModule: true,
    similarAPI: {
      status: () => Promise.resolve({ data: mockState.status }),
      byImage: (catalogId, file, params) => { mockCalls.byImage.push({ catalogId, file, params }); return answer(); },
      byFile: (catalogId, fileId, params) => { mockCalls.byFile.push({ catalogId, fileId, params }); return answer(); },
    },
    savedSearchAPI: {
      create: (catalogId, body) => {
        mockCalls.create.push(body);
        return Promise.resolve({ data: { id: 5, file_count: body.file_ids.length } });
      },
    },
  };
});
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => ({ activeCatalog: mockState.catalog }) }));

let location;
const Probe = () => { location = useLocation(); return null; };

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(reset);

const settle = async () => {
  for (let i = 0; i < 5; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => { await new Promise((r) => setTimeout(r, 5)); });
  }
};

async function mount(path = '/search/image') {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/search/image" element={<><ReverseImageSearch /><Probe /></>} />
          <Route path="/photos/:c/:f" element={<Probe />} />
          <Route path="/videos/:c/:f" element={<Probe />} />
        </Routes>
      </MemoryRouter>,
    );
  });
  await settle();
  const q = (sel) => container.querySelector(sel);
  const qa = (sel) => [...container.querySelectorAll(sel)];
  const button = (text) => qa('button').find((b) => b.textContent.trim().startsWith(text));
  const click = async (el) => {
    await act(async () => { el.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
    await settle();
  };
  const drop = async (file) => {
    await act(async () => {
      const ev = new Event('drop', { bubbles: true });
      ev.dataTransfer = { files: [file] };
      q('[data-testid="drop-zone"]').dispatchEvent(ev);
    });
    await settle();
  };
  return { container, root, q, qa, button, click, drop };
}

const picture = (bytes = 10, name = 'beach.jpg') => new File([new Uint8Array(bytes)], name, { type: 'image/jpeg' });

test('dropping a picture searches by it and shows the grid with bands and dates', async () => {
  const { q, qa, drop, root } = await mount();
  await drop(picture());
  expect(mockCalls.byImage).toHaveLength(1);
  expect(mockCalls.byImage[0].catalogId).toBe(7);
  expect(mockCalls.byImage[0].params.type).toBe('all');
  expect(qa('[data-testid="result-tile"]')).toHaveLength(2);
  expect(qa('[data-testid="band"]').map((b) => b.textContent)).toEqual(['Same picture', 'Similar']);
  expect(q('[data-testid="result-tile"]').textContent).toContain('2020-05-06');
  expect(q('[data-testid="result-tile"] img').getAttribute('src')).toContain('/t/1');
  act(() => root.unmount());
});

test('the results are paged 60 at a time', async () => {
  mockState.answer.results = Array.from({ length: 143 }, (_, i) => result(i + 1));
  const { q, qa, drop, button, click, root } = await mount();
  await drop(picture());
  expect(qa('[data-testid="result-tile"]')).toHaveLength(60);
  expect(q('[data-testid="range"]').textContent).toBe('1–60 of 143');
  await click(button('→'));
  expect(q('[data-testid="range"]').textContent).toBe('61–120 of 143');
  await click(button('→'));
  expect(qa('[data-testid="result-tile"]')).toHaveLength(23);
  act(() => root.unmount());
});

test('a tile opens Photos, and a video tile opens Videos', async () => {
  mockState.answer.results = [result(1), result(2, { type: 'Video' })];
  const { qa, q, drop, click, root } = await mount();
  await drop(picture());
  expect(q('[data-testid="video-icon"]')).not.toBeNull();
  await click(qa('[data-testid="result-tile"] > div:first-child')[1]);
  expect(location.pathname).toBe('/videos/7/2');
  act(() => root.unmount());
  const second = await mount();
  await second.drop(picture());
  await second.click(second.qa('[data-testid="result-tile"] > div:first-child')[0]);
  expect(location.pathname).toBe('/photos/7/1');
  act(() => second.root.unmount());
});

test('the exact-match banner shows when the file is already in the catalog', async () => {
  mockState.answer.exact = [{ file_id: 88, name: 'same.jpg', thumbnail_url: '/t/88' }];
  const { q, drop, root } = await mount();
  await drop(picture());
  expect(q('[data-testid="exact-match"]').textContent).toContain('This exact file is already in the catalog');
  expect(q('[data-testid="exact-match"] a').getAttribute('href')).toBe('/photos/7/88');
  act(() => root.unmount());
});

test('?file= searches by a catalog photo, with no upload', async () => {
  mockState.answer = { query: { kind: 'file', file_id: 42, thumbnail_url: '/t/42' }, exact: [], results: [result(3)], bands: BANDS };
  const { q, root } = await mount('/search/image?file=42');
  expect(mockCalls.byFile).toHaveLength(1);
  expect(mockCalls.byFile[0].fileId).toBe('42');
  expect(mockCalls.byImage).toHaveLength(0);
  expect(q('[data-testid="query-photo"] a').getAttribute('href')).toBe('/photos/7/42');
  act(() => root.unmount());
});

test('the type filter and "Only close matches" re-run the search', async () => {
  const { q, drop, root } = await mount();
  await drop(picture());
  await act(async () => {
    const sel = q('#ris-type');
    sel.value = 'video';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await settle();
  expect(mockCalls.byImage.at(-1).params.type).toBe('video');
  await act(async () => { q('#ris-close').click(); });
  await settle();
  expect(mockCalls.byImage.at(-1).params.min_score).toBe(0.6);
  act(() => root.unmount());
});

test('nothing above the cut-off offers looser matches, which lowers min_score to the loose band', async () => {
  mockState.answer.results = [];
  const { q, button, click, drop, root } = await mount();
  await drop(picture());
  expect(q('[data-testid="no-results"]').textContent).toContain('No photos look like this one.');
  await click(button('Show looser matches'));
  expect(mockCalls.byImage.at(-1).params.min_score).toBe(0.4);
  act(() => root.unmount());
});

test('Save sends the selected ids and the query; disabled with nothing selected', async () => {
  const { q, button, click, root } = await mount("/search/image?file=42");
  expect(q('[data-testid="save-button"]').disabled).toBe(true);
  await click(button('Select page'));
  expect(q('[data-testid="save-button"]').disabled).toBe(false);
  await click(q('[data-testid="save-button"]'));
  const input = document.querySelector('[data-testid="save-name"]');
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, 'Look-alikes');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await click(document.querySelector('[data-testid="save-confirm"]'));
  expect(mockCalls.create).toEqual([{ name: 'Look-alikes', query: 'similar_to=42', file_ids: [1, 2] }]);
  act(() => root.unmount());
  // An upload is saved as one that cannot be run again.
  reset();
  const up = await mount();
  await up.drop(picture());
  await up.click(up.button('Select page'));
  await up.click(up.q('[data-testid="save-button"]'));
  const input2 = [...document.querySelectorAll('[data-testid="save-name"]')].at(-1);
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input2, 'Upload');
    input2.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await up.click([...document.querySelectorAll('[data-testid="save-confirm"]')].at(-1));
  expect(mockCalls.create.at(-1).query).toBe('similar=upload');
  act(() => up.root.unmount());
});

test('a viewer cannot save', async () => {
  mockState.catalog = { id: 7, name: 'Test', role: 'viewer' };
  const { q, button, click, drop, root } = await mount();
  await drop(picture());
  await click(button('Select page'));
  expect(q('[data-testid="save-button"]').disabled).toBe(true);
  expect(q('[data-testid="save-button"]').parentElement.getAttribute('title')).toBe('Saving needs editor access.');
  act(() => root.unmount());
});

test('a picture over 25 MB is refused before sending', async () => {
  const { q, drop, root } = await mount();
  const big = picture(10);
  Object.defineProperty(big, 'size', { value: 26 * 1024 * 1024 });
  await drop(big);
  expect(mockCalls.byImage).toHaveLength(0);
  expect(q('[data-testid="search-error"]').textContent).toContain('over 25 MB');
  act(() => root.unmount());
});

// ── Section 9.6 states ──────────────────────────────────────────────────────

test('no catalog', async () => {
  mockState.catalog = null;
  const { container, root } = await mount();
  expect(container.textContent).toContain('No catalog selected');
  act(() => root.unmount());
});

test('feature off: an owner gets a link to the catalog settings, others are told to ask', async () => {
  mockState.status = { ...STATUS_OK, enabled: false };
  const owner = await mount();
  expect(owner.q('[data-testid="state-off"] a').getAttribute('href')).toBe('/catalogs');
  act(() => owner.root.unmount());
  mockState.catalog = { id: 7, name: 'Test', role: 'viewer' };
  const viewer = await mount();
  expect(viewer.q('[data-testid="state-off"]').textContent).toContain("Ask the catalog's owner");
  act(() => viewer.root.unmount());
});

test('nothing indexed yet', async () => {
  mockState.status = {
    ...STATUS_OK,
    index: { ...STATUS_OK.index, indexed: 0, indexable: 500 },
    workflow: { registered: true, running: true, processed: 0, total: 500 },
  };
  const { q, root } = await mount();
  expect(q('[data-testid="state-not-indexed"]').textContent).toContain('This catalog is being indexed');
  act(() => root.unmount());
});

test('partial coverage is shown', async () => {
  mockState.status = {
    ...STATUS_OK,
    index: { ...STATUS_OK.index, indexed: 41, indexable: 100 },
    workflow: { registered: true, running: true, processed: 41, total: 100 },
  };
  const { q, root } = await mount();
  expect(q('[data-testid="coverage"]').textContent).toContain('Searching 41 of 100 photos and videos. Indexing is still running.');
  act(() => root.unmount());
});

test('service down', async () => {
  mockState.status = { ...STATUS_OK, service: { reachable: false } };
  const { q, root } = await mount();
  expect(q('[data-testid="state-service-down"]')).not.toBeNull();
  act(() => root.unmount());
});

test('model mismatch from a search', async () => {
  mockState.error = { status: 409, data: { code: 'model_mismatch', error: 'x' } };
  const { q, drop, root } = await mount();
  await drop(picture());
  expect(q('[data-testid="state-mismatch"]').textContent).toContain('different model');
  act(() => root.unmount());
});

test('an unreadable picture shows the server\'s error', async () => {
  mockState.error = { status: 400, data: { code: 'unreadable_image', error: 'Not a picture we can read.' } };
  const { q, drop, root } = await mount();
  await drop(picture());
  expect(q('[data-testid="search-error"]').textContent).toContain('Not a picture we can read.');
  act(() => root.unmount());
});

test('bandFor follows the server thresholds', () => {
  expect(bandFor(0.97, BANDS)).toBe('same');
  expect(bandFor(0.9, BANDS)).toBe('very');
  expect(bandFor(0.7, BANDS)).toBe('similar');
  expect(bandFor(0.55, BANDS)).toBe('loose');
});

// ── The multipart request itself (section 8.3) ──────────────────────────────

test('byImage posts FormData with no JSON content type', async () => {
  const real = jest.requireActual('../services/api');
  const seen = [];
  const before = real.default.defaults.adapter;
  real.default.defaults.adapter = async (config) => {
    seen.push(config);
    return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
  };
  try {
    await real.similarAPI.byImage(7, picture(), { type: 'photo', min_score: null, sha256: 'abc' });
  } finally {
    real.default.defaults.adapter = before;
  }
  expect(seen).toHaveLength(1);
  const cfg = seen[0];
  expect(cfg.method).toBe('post');
  expect(cfg.url).toBe('/catalogs/7/similar');
  expect(cfg.data).toBeInstanceOf(FormData);
  expect(cfg.data.get('image')).toBeInstanceOf(File);
  expect(cfg.data.get('type')).toBe('photo');
  expect(cfg.data.get('sha256')).toBe('abc');
  expect(cfg.data.has('min_score')).toBe(false);
  const ct = cfg.headers.get ? cfg.headers.get('Content-Type') : cfg.headers['Content-Type'];
  expect(String(ct || '')).not.toMatch(/json/);
});
