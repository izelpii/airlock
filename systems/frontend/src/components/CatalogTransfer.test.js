import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import SendToCatalogModal from './SendToCatalogModal';
import CatalogTransferPanel, { phaseIndex } from './CatalogTransferPanel';
import CompareCatalogs from '../views/CompareCatalogs';

// Sending an album to another catalog, its progress panel, and Compare
// (documentation/specs/catalog-transfer-spec.md sections 10 and 12), driven as
// a person would against a mocked API.

const mockState = {};

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {},
  catalogTransferAPI: {
    targets: () => Promise.resolve({ data: mockState.targets }),
    preview: (c, a, t, mode, confirm) => {
      mockState.calls.push(['preview', t, mode, confirm]);
      if (mockState.refusal) return Promise.reject({ response: { data: mockState.refusal } });
      return Promise.resolve({ data: { ...mockState.preview, mode } });
    },
    send: (c, a, t, mode, confirm) => {
      mockState.calls.push(['send', a, t, mode, confirm]);
      return Promise.resolve({ data: { id: 41 } });
    },
    get: () => Promise.resolve({ data: mockState.transfer }),
    cancel: (c, id) => { mockState.calls.push(['cancel', id]); return Promise.resolve({}); },
    retry: (c, id) => { mockState.calls.push(['retry', id]); return Promise.resolve({}); },
    comparePreview: () => Promise.resolve({ data: mockState.comparePreview }),
    compare: (c, o, albums, near) => {
      mockState.calls.push(['compare', o, albums, near]);
      return Promise.resolve({ data: { id: 5, status: 'running' } });
    },
    getCompare: () => Promise.resolve({ data: { id: 5, status: 'running' } }),
  },
}));

jest.mock('../context/CatalogContext', () => ({
  useCatalog: () => ({ activeCatalog: mockState.activeCatalog }),
}));

jest.mock('../services/socket', () => ({
  __esModule: true,
  default: {
    connect: () => {},
    onCatalogTransferProgress: () => () => {},
    onCatalogTransferDone: () => () => {},
    onCatalogCompareProgress: () => () => {},
  },
}));

const PREVIEW = {
  album: { id: 3, name: 'Lima 2016' }, total_files: 5, listed_photos: 4, total_bytes: 2048,
  new: 2, already_in_target: 1, restore_in_target: 1, send_again: 0, damaged: 1,
  linked_bytes: 2048, copied_bytes: 0, disk: { need: 0, free: 1e12 }, warnings: [],
};

const TRANSFER = {
  id: 41, album_name: 'Lima 2016', mode: 'move', status: 'cleaning',
  source_catalog_name: 'family', target_catalog_name: 'band', total_files: 4,
  total_bytes: 4096, staged_files: 3, linked_files: 3, already_in_target: 1,
  restored_in_target: 0, verified_files: 4, cleaned_files: 2, damaged_files: 0,
  failed_files: 0, phase_detail: 'Removing the moved photos from family',
  can_cancel: false, can_stop_before_clean: false, problems: [],
};

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(() => {
  Object.assign(mockState, {
    activeCatalog: { id: 1, name: 'family', role: 'owner' },
    targets: [{ id: 2, name: 'band' }], preview: PREVIEW, refusal: null, calls: [],
    transfer: TRANSFER,
    comparePreview: {
      counts: { duplicates: 10, partly: 2, removed: 0, only_here: 30 },
      totals: { files: 44, images: 42 }, near_duplicates_possible: false,
      near_duplicates_reason: 'band has no image search index.',
    },
  });
});

const settle = async () => {
  for (let i = 0; i < 5; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  }
};

async function mount(element) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => { root.render(<MemoryRouter>{element}</MemoryRouter>); });
  await settle();
  const text = () => document.body.textContent;
  const button = (label) => [...document.body.querySelectorAll('button')]
    .find((b) => b.textContent.trim() === label);
  const click = async (el) => { await act(async () => { el.click(); }); await settle(); };
  return { root, text, button, click };
}

const setValue = async (el, value) => {
  const proto = el.tagName === 'SELECT' ? window.HTMLSelectElement : window.HTMLInputElement;
  const setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
  await act(async () => {
    setter.call(el, String(value));
    el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
  });
  await settle();
};

afterEach(() => { document.body.innerHTML = ''; });

// ── the dialog ───────────────────────────────────────────────────────────────

test('copy: the only catalog is chosen and the server plan is shown', async () => {
  const started = [];
  const { root, text, button, click } = await mount(
    <SendToCatalogModal visible album={{ id: 3, name: 'Lima 2016' }} catalogId={1}
      catalogName="family" onClose={() => {}} onStarted={(t) => started.push(t)} />,
  );
  expect(document.getElementById('ct-target').value).toBe('2');
  expect(text()).toContain('4 photo(s) and video(s)');
  expect(text()).toContain('5 files with RAW and Live Photo partners');
  expect(text()).toContain('1 already in band');
  expect(text()).toContain('1 removed in band: will be restored there');
  expect(text()).toContain('1 original(s) missing or damaged');
  expect(text()).toContain('(same disk)');
  await click(button('Copy'));
  expect(mockState.calls.at(-1)).toEqual(['send', 3, 2, 'copy', false]);
  expect(started).toEqual([{ id: 41 }]);
  act(() => root.unmount());
});

test('move: warned, and confirmed by typing the album name', async () => {
  const { root, text, button } = await mount(
    <SendToCatalogModal visible album={{ id: 3, name: 'Lima 2016' }} catalogId={1}
      catalogName="family" onClose={() => {}} onStarted={() => {}} />,
  );
  await act(async () => { document.getElementById('ct-move').click(); });
  await settle();
  expect(text()).toContain('The originals will be deleted from family');
  expect(button('Move').disabled).toBe(true);
  await setValue(document.getElementById('ct-name'), 'Lima');
  expect(button('Move').disabled).toBe(true);
  await setValue(document.getElementById('ct-name'), 'Lima 2016');
  expect(button('Move').disabled).toBe(false);
  act(() => root.unmount());
});

test('a refusal is shown, and photos in published albums can be confirmed', async () => {
  mockState.refusal = { error: 'Some of these photos are also in published albums: Public.',
                        code: 'in_published_albums' };
  const { root, text, button } = await mount(
    <SendToCatalogModal visible album={{ id: 3, name: 'Lima 2016' }} catalogId={1}
      catalogName="family" onClose={() => {}} onStarted={() => {}} />,
  );
  expect(text()).toContain('also in published albums');
  expect(button('Copy').disabled).toBe(true);
  mockState.refusal = null;
  await act(async () => { document.getElementById('ct-confirm-published').click(); });
  await settle();
  expect(mockState.calls.at(-1)).toEqual(['preview', 2, 'copy', true]);
  act(() => root.unmount());
});

test('no other catalog owned: says so', async () => {
  mockState.targets = [];
  const { root, text } = await mount(
    <SendToCatalogModal visible album={{ id: 3, name: 'Lima 2016' }} catalogId={1}
      catalogName="family" onClose={() => {}} onStarted={() => {}} />,
  );
  expect(text()).toContain('You need to own another catalog');
  act(() => root.unmount());
});

// ── the panel ────────────────────────────────────────────────────────────────

test('the panel shows the phase, the counts and what can still be stopped', async () => {
  const { root, text, button } = await mount(
    <CatalogTransferPanel catalogId={1} transferId={41} />,
  );
  expect(text()).toContain('Move from family to band');
  expect(text()).toContain('Cleaning the source');
  expect(text()).toContain('2 removed from the source');
  expect(button('Cancel')).toBeUndefined();
  act(() => root.unmount());

  mockState.transfer = { ...TRANSFER, status: 'verifying', can_stop_before_clean: true };
  const second = await mount(<CatalogTransferPanel catalogId={1} transferId={41} />);
  await second.click(second.button('Stop before cleaning'));
  expect(mockState.calls).toContainEqual(['cancel', 41]);
  act(() => second.root.unmount());

  mockState.transfer = { ...TRANSFER, status: 'done_with_problems', problems: [
    { id: 9, file_name: 'b.jpg', state: 'damaged', error: 'no longer matches' }] };
  const third = await mount(<CatalogTransferPanel catalogId={1} transferId={41} />);
  expect(third.text()).toContain('damaged — kept here: b.jpg');
  await third.click(third.button('Retry'));
  expect(mockState.calls).toContainEqual(['retry', 41]);
  act(() => third.root.unmount());
});

test('phase order', () => {
  expect(phaseIndex('planning')).toBe(0);
  expect(phaseIndex('import_incomplete')).toBe(phaseIndex('published'));
  expect(phaseIndex('cleaning')).toBe(5);
  expect(phaseIndex('done')).toBe(6);
});

test('a one-side owner sees no details', async () => {
  mockState.transfer = { id: 41, restricted: true, status: 'done' };
  const { root, text } = await mount(<CatalogTransferPanel catalogId={1} transferId={41} />);
  expect(text()).toContain('a catalog you do not own');
  expect(text()).not.toContain('Lima');
  act(() => root.unmount());
});

// ── compare ──────────────────────────────────────────────────────────────────

test('compare: a page for the open catalog; counts first, then only the albums ticked', async () => {
  const { root, text, button, click } = await mount(<CompareCatalogs />);
  expect(text()).toContain('Compare with another catalog');
  expect(text()).toContain('photos and videos of family');
  await setValue(document.getElementById('cc-other'), 2);
  expect(text()).toContain('42 photos and videos here');
  expect(text()).toContain('Duplicates — 10');
  expect(document.getElementById('cc-removed').disabled).toBe(true);
  expect(document.getElementById('cc-near').disabled).toBe(true);
  expect(text()).toContain('band has no image search index.');
  await click(button('Create albums'));
  expect(mockState.calls.at(-1)).toEqual(['compare', 2, ['duplicates', 'partly'], false]);
  expect(text()).toContain('Comparing');
  act(() => root.unmount());
});

test('compare: only the owner of the open catalog can use the page', async () => {
  mockState.activeCatalog = { id: 1, name: 'family', role: 'viewer' };
  const { root, text } = await mount(<CompareCatalogs />);
  expect(text()).toContain('Only the owner of family can compare it.');
  expect(document.getElementById('cc-other')).toBeNull();
  act(() => root.unmount());
});
