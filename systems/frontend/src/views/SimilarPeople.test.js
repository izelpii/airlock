import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter, useLocation } from 'react-router-dom';
import SimilarPeople from './SimilarPeople';

// Similar people (similar-people-spec.md 10.3): pairs on the left, a second
// look at each face, and counts that move with every answer.

const mockState = {};
const mockCalls = [];

const face = (id, extra = {}) => ({
  face_id: id, file_id: id, x: 0, y: 0, w: 10, h: 10, image_width: 100, image_height: 100,
  file_path: `Images/${id}.jpg`, file_name: `${id}.jpg`, photo_date: '2009-07-14',
  event: { id: 1, name: 'Lima 2009' }, others_in_photo: [], a_in_photo: false,
  b_in_photo: false, person_a: 1, person_b: 2, distance_a: 0.21, distance_b: 0.19,
  check: null, ...extra,
});

const reset = () => {
  mockState.pairs = {
    calibrated: true, built_at: '2026-12-06 08:41:12',
    pairs: [
      { a: { id: 1, name: 'Ana', face: null }, b: { id: 2, name: 'Ben', face: null },
        tagged: 2, unnamed: 3, checked: 0, skipped: 0, open: 5 },
      { a: { id: 2, name: 'Ben', face: null }, b: { id: 3, name: 'Carl', face: null },
        tagged: 0, unnamed: 1, checked: 0, skipped: 0, open: 1 },
      { a: { id: 4, name: 'Dora', face: null }, b: { id: 5, name: 'Eva', face: null },
        tagged: 0, unnamed: 0, checked: 22, skipped: 0, open: 0 },
    ],
  };
  mockState.items = {
    tagged: [face(10, { kind: 'tagged', current_person_id: 1, b_in_photo: true }),
             face(11, { kind: 'tagged', current_person_id: 2 })],
    unnamed: [face(20, { kind: 'unnamed', current_person_id: null }),
              face(21, { kind: 'unnamed', current_person_id: null }),
              face(22, { kind: 'unnamed', current_person_id: null })],
  };
  mockState.status = 200;
  mockCalls.length = 0;
};

jest.mock('../services/api', () => {
  const ok = (data) => Promise.resolve({ data });
  return {
    __esModule: true,
    similarPeopleAPI: {
      pairs: () => ok(mockState.pairs),
      list: (catalogId, params) => {
        mockCalls.push({ list: params });
        const items = mockState.items[params.kind] || [];
        return ok({ items, total: items.length });
      },
      references: () => ok({ a: [{ face_id: 1, year: '2010' }], b: [{ face_id: 2, year: '2011' }] }),
      answer: (catalogId, body) => {
        mockCalls.push({ answer: body });
        if (mockState.status !== 200) {
          // eslint-disable-next-line prefer-promise-reject-errors
          return Promise.reject({ response: { status: mockState.status,
                                              data: { error: 'This face was changed; reload to see it.' } } });
        }
        return ok({ success: true });
      },
      answerBulk: (catalogId, a, b, personId, faces) => {
        mockCalls.push({ bulk: { a, b, personId, faces } });
        return ok({ success: true, answered: faces.map((f) => f.face_id), skipped: [] });
      },
    },
  };
});
jest.mock('../context/CatalogContext', () => {
  const value = { activeCatalog: { id: 7, name: 'Family' } };
  return { useCatalog: () => value };
});
jest.mock('../components/FaceThumbnail', () => () => null);

let container;
let root;
let where;
const Where = () => { where = useLocation(); return null; };
const settle = async () => {
  for (let i = 0; i < 8; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  }
};
const click = async (el) => { await act(async () => { el.click(); }); await settle(); };
const buttons = (scope = container) => [...scope.querySelectorAll('button')];
const byText = (text, scope) => buttons(scope).find((b) => b.textContent === text);
const cards = () => [...container.querySelectorAll('[data-testid="similar-card"]')];
const rows = () => [...container.querySelectorAll('[data-testid="pair-row"]')];

async function mount(path = '/similar-people') {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[path]}><SimilarPeople /><Where /></MemoryRouter>);
  });
  await settle();
}

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(() => { reset(); window.confirm = jest.fn(() => true); });
afterEach(() => { act(() => root.unmount()); container.remove(); });

test('pairs are listed with the finished ones last, and the first opens', async () => {
  await mount();
  expect(rows().map((r) => r.textContent)).toEqual([
    'Ana / Ben2 · 3', 'Ben / Carl0 · 1', 'Dora / Eva✓ 22']);
  expect(container.textContent).toContain('done');
  expect(where.search).toBe('?a=1&b=2&tab=tagged');
  expect(container.querySelector('[data-testid="references"]').textContent)
    .toContain('This is Ana');
  expect(cards()).toHaveLength(2);
  expect(cards()[0].textContent).toContain('Tagged as Ana');
  expect(cards()[0].textContent).toContain('Ben is already tagged in this photo');
  expect(byText('✓ Ana', cards()[0])).toBeTruthy();       // confirm the current tag
  expect(byText('Ben', cards()[0])).toBeTruthy();
});

test('the pair and tab are in the address', async () => {
  await mount('/similar-people?a=2&b=1&tab=unnamed');
  expect(cards()).toHaveLength(3);
  expect(mockCalls.find((c) => c.list).list).toMatchObject({ a: 1, b: 2, kind: 'unnamed' });
  await click(rows()[1]);
  expect(where.search).toBe('?a=2&b=3&tab=unnamed');
});

test('an answer takes the card away and moves both counts', async () => {
  await mount();
  await click(byText('✓ Ana', cards()[0]));
  expect(mockCalls.find((c) => c.answer).answer).toEqual({
    face_id: 10, a: 1, b: 2, verdict: 'person', person_id: 1, face_was: 1 });
  expect(cards()).toHaveLength(1);
  expect(rows()[0].textContent).toBe('Ana / Ben1 · 3');
  expect(byText('Check tags (1)')).toBeTruthy();
});

test('Neither on a tagged face asks first', async () => {
  await mount();
  window.confirm = jest.fn(() => false);
  await click(byText('Neither', cards()[0]));
  expect(window.confirm).toHaveBeenCalledWith('Remove the tag Ana from this face?');
  expect(mockCalls.some((c) => c.answer)).toBe(false);
  window.confirm = jest.fn(() => true);
  await click(byText('Neither', cards()[0]));
  expect(mockCalls.find((c) => c.answer).answer.verdict).toBe('neither');
});

test('a stale face shows the message', async () => {
  mockState.status = 409;
  await mount();
  await click(byText('Not sure', cards()[0]));
  expect(container.textContent).toContain('This face was changed; reload to see it.');
});

test('Decide can tag a page at once, behind a confirm', async () => {
  await mount('/similar-people?a=1&b=2&tab=unnamed');
  await click(byText('These are all Ben'));
  expect(window.confirm).toHaveBeenCalledWith('Tag all 3 faces on this page as Ben?');
  expect(mockCalls.find((c) => c.bulk).bulk).toEqual({
    a: 1, b: 2, personId: 2,
    faces: [{ face_id: 20, face_was: null }, { face_id: 21, face_was: null },
            { face_id: 22, face_was: null }] });
  expect(cards()).toHaveLength(0);
  expect(container.textContent).toContain('Nothing to decide');
});

test('Check tags has no bulk action', async () => {
  await mount();
  expect(buttons().some((b) => b.textContent.startsWith('These are all'))).toBe(false);
});

test('empty states', async () => {
  mockState.pairs = { calibrated: true, built_at: null, pairs: [] };
  await mount();
  expect(container.querySelector('[data-testid="similar-empty"]').textContent)
    .toContain('built by Re-rank Matches by Context');
  act(() => root.unmount());
  container.remove();
  mockState.pairs = { calibrated: false, built_at: null, pairs: [] };
  await mount();
  expect(container.querySelector('[data-testid="similar-empty"]').textContent)
    .toContain('calibrated face model');
});

test('each card links to its whole photo, in a new tab', async () => {
  await mount();
  const link = cards()[0].querySelector('[data-testid="photo-link"]');
  expect(link.getAttribute('href')).toBe('/photos/7/10');
  expect(link.getAttribute('target')).toBe('_blank');
  expect(link.getAttribute('rel')).toBe('noopener noreferrer');
  expect(link.parentElement.textContent).toBe('2009-07-14 · Lima 2009 · photo ↗');
});
