import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import AppSidebar from './Sidebar';

// The foot of the left panel: "Licensed to: <name>" with a valid license, and
// nothing otherwise (the red notice beside the logo covers that case).

const mockState = { license: null };

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {},
  systemAPI: {
    version: () => Promise.resolve({ data: { version: '6.4.1', license: mockState.license } }),
  },
}));
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => ({ activeCatalog: mockState.catalog || null }) }));
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ isAdmin: false }) }));

beforeAll(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  // react-pro-sidebar watches its own size; jsdom has no ResizeObserver.
  global.ResizeObserver = global.ResizeObserver || class {
    observe() {}

    unobserve() {}

    disconnect() {}
  };
});

async function mount(visible = true) {
  const container = document.createElement('div');
  const root = createRoot(container);
  await act(async () => {
    root.render(<MemoryRouter><AppSidebar visible={visible} setVisible={() => {}} /></MemoryRouter>);
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  return { root, line: () => container.querySelector('[data-testid="sidebar-licensee"]') };
}

test('a valid license is named at the foot of the panel', async () => {
  mockState.license = { status: 'licensed', name: 'izelpi', edition: 'Perpetual' };
  const { root, line } = await mount();
  expect(line().textContent).toBe('Licensed to: izelpi');
  expect(line().style.color).toBe('rgb(92, 104, 115)');      // the menu's own colour
  act(() => root.unmount());
});

test('no line without a valid license, or with the panel collapsed', async () => {
  for (const license of [{ status: 'unlicensed' }, { status: 'invalid' }, undefined]) {
    mockState.license = license;
    // eslint-disable-next-line no-await-in-loop
    const { root, line } = await mount();
    expect(line()).toBeNull();
    act(() => root.unmount());
  }
  mockState.license = { status: 'licensed', name: 'izelpi' };
  const { root, line } = await mount(false);
  expect(line()).toBeNull();
  act(() => root.unmount());
});

test('the Search group lists Reverse image search between Search and Saved searches', async () => {
  mockState.catalog = { id: 7, name: 'Test' };
  const container = document.createElement('div');
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/search/image']}>
        <AppSidebar visible setVisible={() => {}} />
      </MemoryRouter>,
    );
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  const labels = [...container.querySelectorAll('.ps-menu-label')].map((n) => n.textContent);
  const i = labels.indexOf('Reverse image search');
  expect(i).toBeGreaterThan(-1);
  expect(labels[i - 1]).toBe('Search');
  expect(labels[i + 1]).toBe('Saved searches');
  mockState.catalog = null;
  act(() => root.unmount());
});

test('Recognition lists Similar people after Identify groups, open on its page', async () => {
  mockState.catalog = { id: 7, name: 'Test' };
  const container = document.createElement('div');
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/similar-people']}>
        <AppSidebar visible setVisible={() => {}} />
      </MemoryRouter>,
    );
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  const labels = [...container.querySelectorAll('.ps-menu-label')].map((n) => n.textContent);
  const i = labels.indexOf('Similar people');
  expect(i).toBeGreaterThan(-1);
  expect(labels[i - 1]).toBe('Identify groups');
  expect(labels[i + 1]).toBe('Identify pets');
  mockState.catalog = null;
  act(() => root.unmount());
});
