import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import CatalogList from './CatalogList';

// The pencil on a catalog card flips it to the only edit form the Catalogs
// page has. Reverse image search was missing from it, so an existing catalog
// could never turn it on.

// Plain values, not jest.fn: CRA's resetMocks clears jest.fn implementations.
const mockState = { updates: [], activeSet: [] };
const CATALOGS = [{
  id: 5, name: 'Family', target_directory: '/opt/airlock/catalogs/family', role: 'owner',
  file_strategy: 'local', similarity_metric: 'cosine',
  pets_enabled: true, image_search_enabled: false,
}];

jest.mock('../services/api', () => {
  const ok = (data) => () => Promise.resolve({ data });
  const any = (over = {}) => new Proxy(over, { get: (t, k) => (k in t ? t[k] : ok({})) });
  return new Proxy({
    catalogAPI: any({
      getAll: () => Promise.resolve({ data: CATALOGS }),
      update: (id, body) => { mockState.updates.push([id, body]); return Promise.resolve({ data: {} }); },
    }),
    storageRouteAPI: any({ getAll: ok({ routes: [] }) }),
  }, { get: (t, k) => (k in t ? t[k] : any()) });
});
jest.mock('../context/CatalogContext', () => {
  const value = {
    activeCatalog: null,
    setActiveCatalog: (c) => { mockState.activeSet.push(c); },
    clearActiveCatalog: () => {},
  };
  return { useCatalog: () => value, __value: value };
});
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: { id: 1 }, isAdmin: true }) }));
jest.mock('./StorageRouteCards', () => () => null);
jest.mock('./BackupCards', () => () => null);
jest.mock('./UploadTab', () => () => null);

let div; let root;
beforeAll(() => { global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }; });
beforeEach(() => {
  mockState.updates = []; mockState.activeSet = [];
  require('../context/CatalogContext').__value.activeCatalog = null;
  div = document.createElement('div'); document.body.appendChild(div);
  root = createRoot(div);
});
afterEach(async () => { await act(async () => root.unmount()); div.remove(); });

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 10)); });
const render = async () => {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/catalogs']}><CatalogList onEdit={() => {}} onCreate={() => {}} /></MemoryRouter>);
  });
  await flush(); await flush();
};
const click = async (el) => { await act(async () => { el.click(); }); await flush(); };
const editAndSave = async () => {
  await click(div.querySelector('button[title="Edit catalog"]'));
  const sw = div.querySelector('#image_search_enabled_5');
  expect(sw).not.toBeNull();
  expect(sw.checked).toBe(false);
  expect(div.querySelector('#pets_enabled_5').checked).toBe(true);
  await click(sw);
  expect(div.textContent).toContain('Saving queues the indexing');
  await click([...div.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Save'));
};

// Only the open catalog's card can be edited (closed cards have no pencil).
test('the edit card turns reverse image search on, and the open catalog follows', async () => {
  require('../context/CatalogContext').__value.activeCatalog = CATALOGS[0];
  await render();
  await editAndSave();
  expect(mockState.updates).toHaveLength(1);
  const [id, body] = mockState.updates[0];
  expect(id).toBe(5);
  expect(body.image_search_enabled).toBe(true);
  expect(body.pets_enabled).toBe(true);
  // The context holds the open catalog: without this, Photos shows no
  // "Find similar" until the catalog is opened again.
  expect(mockState.activeSet).toHaveLength(1);
  expect(mockState.activeSet[0]).toMatchObject({ id: 5, image_search_enabled: true });
});
