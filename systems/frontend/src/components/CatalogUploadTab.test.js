import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import CatalogList, { CATALOG_TABS } from './CatalogList';
import TopMenu from './TopMenu';

// The Upload tab on the Catalog page, the URL that selects it, and the top
// menu's link to it (upload-spec.md sections 10.1 and 10.2).

global.IS_REACT_ACT_ENVIRONMENT = true;

const mockState = { role: 'editor', catalog: true, uploaderCb: null };

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {},
  catalogAPI: {
    getAll: () => Promise.resolve({ data: [{ id: 7, name: 'Family', role: mockState.role, target_directory: '/c' }] }),
  },
  storageRouteAPI: { getAll: () => Promise.resolve({ data: { routes: [] } }) },
}));
jest.mock('../context/CatalogContext', () => ({
  useCatalog: () => ({
    activeCatalog: mockState.catalog ? { id: 7, name: 'Family', role: mockState.role } : null,
    setActiveCatalog: () => {},
    clearActiveCatalog: () => {},
  }),
}));
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: null, logout: () => {}, isAdmin: false }) }));
jest.mock('./StorageRouteCards', () => () => <div data-testid="routes-pane" />);
jest.mock('./BackupCards', () => () => <div data-testid="backup-pane" />);
jest.mock('./UploadTab', () => ({ canUpload }) => <div data-testid="upload-pane">{canUpload ? 'can' : 'cannot'}</div>);
jest.mock('./CatalogSharePanel', () => () => null);
jest.mock('./CatalogSelector', () => () => null);
jest.mock('./AlertsBell', () => () => null);
jest.mock('./VersionBadge', () => () => null);
jest.mock('../services/uploader', () => ({
  __esModule: true,
  default: {
    subscribe: (cb) => { mockState.uploaderCb = cb; cb({ sending: false, percent: 0 }); return () => {}; },
  },
}));

let container;
let root;
let nav;
const NavGrab = () => { nav = useNavigate(); return null; };

beforeEach(() => {
  mockState.role = 'editor';
  mockState.catalog = true;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

const settle = async () => { for (let i = 0; i < 3; i += 1) { await act(async () => { await new Promise((r) => setTimeout(r, 5)); }); } };
const mount = async (el, path) => {
  await act(async () => { root.render(<MemoryRouter initialEntries={[path]}><NavGrab />{el}</MemoryRouter>); });
  await settle();
};
const tabs = () => [...container.querySelectorAll('[role="tab"]')];
const selected = () => tabs().find((t) => t.getAttribute('aria-selected') === 'true')?.textContent;

describe('the Catalog page tabs', () => {
  it('puts Upload between Storage routes and Backup', async () => {
    expect(CATALOG_TABS.map(([, l]) => l)).toEqual(['Storage routes', 'Upload', 'Backup']);
    await mount(<CatalogList />, '/catalogs');
    expect(tabs().map((t) => t.textContent)).toEqual(['Storage routes', 'Upload', 'Backup']);
    expect(selected()).toBe('Storage routes');
    expect(container.querySelector('[data-testid="upload-pane"]')).toBeNull();     // mounted on first open
  });

  it('opens from ?tab=upload, and follows the URL while mounted', async () => {
    await mount(<CatalogList />, '/catalogs?tab=upload');
    expect(selected()).toBe('Upload');
    expect(container.querySelector('[data-testid="upload-pane"]').textContent).toBe('can');
    await act(async () => { nav('/catalogs?tab=backup'); });
    await settle();
    expect(selected()).toBe('Backup');
    await act(async () => { nav('/catalogs?tab=upload'); });
    await settle();
    expect(selected()).toBe('Upload');
  });

  it('clicking a tab selects it', async () => {
    await mount(<CatalogList />, '/catalogs');
    await act(async () => { tabs()[1].click(); });
    await settle();
    expect(selected()).toBe('Upload');
    await act(async () => { tabs()[0].click(); });
    await settle();
    expect(selected()).toBe('Storage routes');
  });

  it('tells the tab a viewer cannot upload', async () => {
    mockState.role = 'viewer';
    await mount(<CatalogList />, '/catalogs?tab=upload');
    expect(container.querySelector('[data-testid="upload-pane"]').textContent).toBe('cannot');
  });
});

describe('the top menu Upload link', () => {
  const link = () => container.querySelector('[data-testid="top-menu-upload"]');

  it('goes to the Upload tab, and shows the percent while uploading', async () => {
    await mount(<><TopMenu /><CatalogList /></>, '/photos');
    // An icon only, like the bell and settings beside it: named for screen
    // readers and on hover.
    expect(link().textContent).toBe('');
    expect(link().getAttribute('aria-label')).toBe('Upload');
    await act(async () => { link().click(); });
    await settle();
    expect(selected()).toBe('Upload');
    await act(async () => { mockState.uploaderCb({ sending: true, percent: 42 }); });
    expect(link().textContent).toBe('42%');
  });

  it('is hidden with no catalog open, and for a viewer', async () => {
    mockState.catalog = false;
    await mount(<TopMenu />, '/');
    expect(link()).toBeNull();
    mockState.catalog = true;
    mockState.role = 'viewer';
    await mount(<TopMenu />, '/');
    expect(link()).toBeNull();
  });
});
