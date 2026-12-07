import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import AlbumTransfers from './AlbumTransfers';

// The Transfers page: Recent transfers is a card in the left column, and
// Sending, Sending to multiple, Receiving and Between catalogs are tabs under
// the live transfer, drawn as the Catalogs page draws its tabs.

const mockState = { role: 'owner', transfers: [], batches: [], calls: [], startError: null };

jest.mock('../services/api', () => ({
  transferAPI: {
    list: () => Promise.resolve({ data: {
      transfers: [{ id: 5, album_name: 'Trip', direction: 'receive', status: 'completed',
        done_files: 3, total_files: 3, started_at: '2026-12-02 10:00:00' },
      ...mockState.transfers],
      batches: mockState.batches,
    } }),
    start: (c, albumId) => {
      mockState.calls.push(['start', albumId]);
      if (mockState.startError) return Promise.reject(mockState.startError);
      mockState.transfers.push({ id: 40, album_id: albumId, album_name: 'Summer', direction: 'send',
        status: 'waiting_peer', done_files: 0, total_files: 9, started_at: '2026-12-04 10:00:00' });
      return Promise.resolve({ data: { transfer_id: 40, missing_files: ['a.jpg'] } });
    },
  },
  albumAPI: {
    getAll: () => Promise.resolve({ data: [{ id: 3, name: 'Summer' }, { id: 2, name: 'Lima' }] }),
  },
}));
jest.mock('../context/CatalogContext', () => ({
  useCatalog: () => ({ activeCatalog: { id: 7, role: mockState.role, target_directory: '/c' } }),
}));
jest.mock('../components/TransferPanel', () => ({
  __esModule: true,
  default: ({ transferId }) => <div data-testid="live-panel">{`transfer ${transferId}`}</div>,
  TRANSFER_ACTIVE_STATUSES: ['waiting_peer', 'transferring'],
}));
jest.mock('../components/TransferBatch', () => ({ batchId }) => (
  <div data-testid="live-panel">{`group ${batchId}`}</div>));
jest.mock('../components/MassTransferForm', () => ({ album }) => (
  <div data-testid="mass-form">{album.name}</div>));
jest.mock('../components/CatalogTransferHistory', () => () => <div data-testid="catalog-history" />);

let location;
const Probe = () => { location = useLocation(); return null; };
let container;
let root;

async function open(entry) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/albums/transfers" element={<><AlbumTransfers /><Probe /></>} />
        </Routes>
      </MemoryRouter>,
    );
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
}

const tabs = () => [...container.querySelectorAll('[role="tab"]')];
const selected = () => tabs().find((t) => t.getAttribute('aria-selected') === 'true')?.textContent;

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(() => {
  Object.assign(mockState, { role: 'owner', transfers: [], batches: [], calls: [], startError: null });
});

const setValue = async (el, value) => {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
  await act(async () => {
    setter.call(el, String(value));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  });
};
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 10)); });
const buttonNamed = (name) => [...container.querySelectorAll('button')]
  .find((b) => b.textContent.trim() === name);
afterEach(() => { act(() => root.unmount()); container.remove(); });

test('Recent transfers is a card in the left column, before the tabs', async () => {
  await open('/albums/transfers');
  const card = container.querySelector('[data-testid="recent-transfers"]');
  expect(card.className).toContain('card');
  expect(card.textContent).toContain('Recent transfers');
  expect(card.textContent).toContain('Trip');
  // Its column comes first in the row; the tabs are in the next one.
  const column = card.parentElement;
  expect(column.nextElementSibling.querySelector('[role="tablist"]')).not.toBeNull();
});

test('four tabs, Sending first; the tab follows the URL', async () => {
  await open('/albums/transfers');
  expect(tabs().map((t) => t.textContent)).toEqual(
    ['Sending', 'Sending to multiple', 'Receiving', 'Between catalogs']);
  expect(selected()).toBe('Sending');
  expect(container.querySelector('#send-album')).not.toBeNull();

  await act(async () => { tabs()[2].click(); });
  expect(selected()).toBe('Receiving');
  expect(location.search).toBe('?tab=receive');
  expect(container.querySelector('#wh-code')).not.toBeNull();
  expect(container.querySelector('[data-testid="catalog-history"]')).toBeNull();

  await act(async () => { tabs()[3].click(); });
  expect(selected()).toBe('Between catalogs');
  expect(location.search).toBe('?tab=catalogs');
  expect(container.querySelector('[data-testid="catalog-history"]')).not.toBeNull();
});

test('a link to a catalog transfer opens Between catalogs', async () => {
  await open({ pathname: '/albums/transfers', state: { catalogTransferId: 3 } });
  expect(selected()).toBe('Between catalogs');
});

test('a viewer has no Between catalogs', async () => {
  mockState.role = 'viewer';
  await open('/albums/transfers?tab=catalogs');
  expect(tabs().map((t) => t.textContent)).toEqual(
    ['Sending', 'Sending to multiple', 'Receiving']);
  expect(selected()).toBe('Sending');
});

test('Sending: choose the album, start, and the transfer shows above', async () => {
  await open('/albums/transfers');
  // Albums by name; nothing can start before one is chosen.
  const select = container.querySelector('#send-album');
  expect([...select.options].map((o) => o.textContent)).toEqual(['Choose an album…', 'Lima', 'Summer']);
  expect(buttonNamed('Start sending').disabled).toBe(true);

  await setValue(select, 3);
  await act(async () => { buttonNamed('Start sending').click(); });
  await settle();
  expect(mockState.calls).toEqual([['start', 3]]);
  expect(container.querySelector('[data-testid="live-panel"]').textContent).toBe('transfer 40');
  expect(container.textContent).toContain('1 original file(s) are missing on disk');

  // The album is sending now: the button shows that transfer, not a second.
  expect(buttonNamed('Show the running transfer')).not.toBeUndefined();
});

test('Sending an album already sending shows that transfer', async () => {
  mockState.startError = { response: { status: 409, data: { transfer_id: 33 } } };
  mockState.transfers = [{ id: 33, album_id: 9, album_name: 'Other', direction: 'send',
    status: 'completed', done_files: 1, total_files: 1, started_at: '2026-12-01 10:00:00' }];
  await open('/albums/transfers');
  await setValue(container.querySelector('#send-album'), 2);
  await act(async () => { buttonNamed('Start sending').click(); });
  await settle();
  expect(container.querySelector('[data-testid="live-panel"]').textContent).toBe('transfer 33');
});

test('Sending to multiple: the form for the chosen album, or its open group', async () => {
  mockState.batches = [{ id: 12, album_id: 2, album_name: 'Lima', people: 3, is_open: true,
    is_active: false, created_at: '2026-12-01 10:00:00', counts: {} }];
  await open('/albums/transfers?tab=multiple');
  expect(selected()).toBe('Sending to multiple');
  expect(container.querySelector('[data-testid="mass-form"]')).toBeNull();

  await setValue(container.querySelector('#many-album'), 3);
  expect(container.querySelector('[data-testid="mass-form"]').textContent).toBe('Summer');

  await setValue(container.querySelector('#many-album'), 2);
  expect(container.querySelector('[data-testid="mass-form"]')).toBeNull();
  expect(container.textContent).toContain('already has a group of codes');
  await act(async () => { buttonNamed('Show the group').click(); });
  await settle();
  expect(container.querySelector('[data-testid="live-panel"]').textContent).toBe('group 12');
});

test("an album card's Transfer lands on Sending with the send started, once", async () => {
  await open({ pathname: '/albums/transfers', search: '?tab=send',
    state: { sendAlbumId: 3, startSend: true } });
  await settle();
  expect(selected()).toBe('Sending');
  expect(container.querySelector('#send-album').value).toBe('3');
  expect(mockState.calls).toEqual([['start', 3]]);
  expect(container.querySelector('[data-testid="live-panel"]').textContent).toBe('transfer 40');
  // Taken out of the history entry: a reload would start nothing.
  expect(location.state).toBeNull();
  expect(location.search).toBe('?tab=send');
});

test("an album card's Mass transfer lands on Sending to multiple with the album chosen", async () => {
  await open({ pathname: '/albums/transfers', search: '?tab=multiple',
    state: { sendAlbumId: 3 } });
  await settle();
  expect(selected()).toBe('Sending to multiple');
  expect(container.querySelector('#many-album').value).toBe('3');
  expect(container.querySelector('[data-testid="mass-form"]').textContent).toBe('Summer');
  expect(mockState.calls).toEqual([]);
});
