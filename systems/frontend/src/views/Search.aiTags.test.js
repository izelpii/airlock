import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import Search from './Search';

// AI face tags in search (ai-face-tags-spec.md 9.2): AI names are shown apart,
// and "Human tags only" restricts a search to tags people gave.

const mockSearches = [];
const mockCatalog = { activeCatalog: { id: 7, ai_tags_mode: 'on' } };

jest.mock('../services/api', () => {
  const ok = (data) => () => Promise.resolve({ data });
  return {
    __esModule: true,
    searchAPI: {
      search: (catalogId, p) => {
        mockSearches.push(new URLSearchParams(p).toString());
        return Promise.resolve({ data: { total: 1, total_capped: false, next_cursor: null, results: [
          { kind: 'file', file_id: 1, name: 'a.jpg', thumbnail_url: '/t/1',
            people: ['Ana'], ai_people: ['Ben'], pets: [] }] } });
      },
    },
    savedSearchAPI: { list: ok({ saved_searches: [] }), get: ok({}) },
    peopleAPI: { getAll: ok([]) },
    petAPI: { getAll: ok([]) },
    locationAPI: { getAll: ok([]) },
  };
});
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => mockCatalog }));

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(() => { mockSearches.length = 0; mockCatalog.activeCatalog.ai_tags_mode = 'on'; });

async function mount(path = '/search?q=person:Ana') {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[path]}><Search /></MemoryRouter>);
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  const openFilters = async () => {
    const b = [...container.querySelectorAll('button')].find((x) => x.textContent === 'Filters');
    await act(async () => { b.click(); });
  };
  return { container, root, openFilters };
}

test('AI names are shown apart from human ones', async () => {
  const { container, root } = await mount();
  expect(container.querySelector('[data-testid="ai-people"]').textContent).toBe(', Ben (AI)');
  expect(container.textContent).toContain('Ana');
  act(() => root.unmount());
});

test('"Human tags only" sets tags=human and becomes a chip', async () => {
  const { container, root, openFilters } = await mount();
  await openFilters();
  const box = container.querySelector('#search-human-tags');
  expect(box).not.toBeNull();
  await act(async () => { box.click(); });
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(mockSearches[mockSearches.length - 1]).toContain('tags=human');
  expect(container.textContent).toContain('Human tags only');
  act(() => root.unmount());
});

test('no "Human tags only" while AI tags are not on', async () => {
  mockCatalog.activeCatalog.ai_tags_mode = 'shadow';
  const { container, root, openFilters } = await mount();
  await openFilters();
  expect(container.querySelector('#search-human-tags')).toBeNull();
  act(() => root.unmount());
});
