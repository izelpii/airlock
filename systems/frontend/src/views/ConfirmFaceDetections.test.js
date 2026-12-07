import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import ConfirmFaceDetections from './ConfirmFaceDetections';

// Identify people counts and pages its candidates on the server. It used to
// download every unidentified face in the catalog - 469,839 faces and 188 MB
// on `family` - to show one person's matches a page at a time. These pin that
// it never asks for anything but counts and pages.

const mockCalls = [];
// Ana has 150 candidates on the server; each page is cut from that list.
const mockAna = Array.from({ length: 150 }, (_, i) => ({
  face_id: 1000 + i, file_id: 1, x: 0, y: 0, w: 10, h: 10,
  image_width: 100, image_height: 100, file_path: 'Images/a.jpg',
  file_name: 'a.jpg', master_datetime: '2021-05-05T10:00:00', ai_crop_path: null,
  best_match: { person_id: 1, person_name: 'Ana', distance: 0.2, metric: 'cosine',
                metric_distance: 0.2 },
}));
const mockDone = new Set();
// Faces also about as close to Ben (similar-people-spec.md 8), and the answers sent.
const mockAlike = new Set();
const mockAnswers = [];
const mockBulk = [];

jest.mock('../services/api', () => {
  const ok = (data) => Promise.resolve({ data });
  return {
    __esModule: true,
    default: {
      get: (url) => {
        mockCalls.push({ url });
        return ok(url.endsWith('/people')
          ? [{ id: 1, name: 'Ana', ai_face_count: 2 }, { id: 2, name: 'Ben' }] : []);
      },
      post: () => ok({}),
    },
    faceRecognitionAPI: {
      getUnidentifiedSummary: (catalogId, params) => {
        mockCalls.push({ url: 'summary', params });
        const left = mockAna.filter((f) => !mockDone.has(f.face_id)).length;
        return ok({ people: { 1: { candidates: left, matched: left } },
                    has_scores: true, has_unidentified: true });
      },
      getUnidentifiedFaces: (catalogId, params) => {
        mockCalls.push({ url: 'faces', params });
        const left = mockAna.filter((f) => !mockDone.has(f.face_id));
        const offset = Number(params.offset || 0);
        const page = left.slice(offset, offset + Number(params.limit)).map((f) => (
          mockAlike.has(f.face_id)
            ? { ...f, lookalike: { person_id: 2, name: 'Ben', distance: 0.22 } } : f));
        return ok({ faces: page,
                    total: left.length, limit: params.limit, offset });
      },
      rejectCandidate: () => ok({}),
    },
    faceDetectionAPI: {
      tagFace: (catalogId, faceId) => { mockDone.add(faceId); return ok({}); },
      tagFacesBulk: (catalogId, personId, faceIds) => {
        mockBulk.push(faceIds);
        faceIds.forEach((f) => mockDone.add(f));
        return ok({ assigned: faceIds.length, assigned_face_ids: faceIds });
      },
    },
    peopleCategoryAPI: { getAll: () => ok([]) },
    aiTagAPI: {
      list: () => ok({ total: 2, tags: [
        { face_id: 5001, file_id: 77, master_datetime: '2009-07-14 10:00:00', person_id: 1, person_name: 'Ana', confidence: 0.97, distance: 0.2, margin: 0.2 },
        { face_id: 5002, person_id: 1, person_name: 'Ana', confidence: 0.95, distance: 0.21, margin: 0.2 },
      ] }),
      accept: () => ok({}),
      reject: () => ok({}),
    },
    similarPeopleAPI: {
      answer: (catalogId, body) => {
        mockAnswers.push(body);
        mockDone.add(body.face_id);
        return ok({ success: true });
      },
    },
  };
});
// One object for the whole run, as the app's context is: a new one per render
// would read as a catalog switch on every render.
const mockCatalog = { activeCatalog: { id: 7, name: 'Test', similarity_metric: 'cosine' } };
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => mockCatalog }));
jest.mock('../components/FaceThumbnail', () => () => null);

let container;
let root;
const settle = async () => {
  for (let i = 0; i < 10; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  }
};
const click = async (el) => { await act(async () => { el.click(); }); await settle(); };
const personRow = (name) => [...container.querySelectorAll('div')]
  .find((d) => d.style.cursor === 'pointer' && d.textContent.includes(name));
const badgeOf = (name) => personRow(name).querySelector('.badge')?.textContent;
const cards = () => [...container.querySelectorAll('button')].filter((b) => b.textContent === '✓');

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(async () => {
  mockCalls.length = 0;
  mockDone.clear();
  mockAlike.clear();
  mockAnswers.length = 0;
  mockBulk.length = 0;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root.render(<ConfirmFaceDetections />); });
  await settle();
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  mockCatalog.activeCatalog = { ...mockCatalog.activeCatalog, ai_tags_mode: undefined };
});
const remount = async () => {
  act(() => root.unmount());
  root = createRoot(container);
  await act(async () => { root.render(<ConfirmFaceDetections />); });
  await settle();
};
const tabs = () => [...container.querySelectorAll('[role="tab"]')].map((t) => t.textContent);

test('opening the page asks for counts, never for a list of faces', () => {
  expect(mockCalls.some((c) => c.url === 'summary')).toBe(true);
  expect(mockCalls.some((c) => c.url === 'faces')).toBe(false);
  expect(badgeOf('Ana')).toBe('150');
});

test('choosing a person fetches one page of theirs', async () => {
  await click(personRow('Ana'));
  const asked = mockCalls.filter((c) => c.url === 'faces');
  expect(asked).toHaveLength(1);
  expect(asked[0].params).toMatchObject({ person_id: 1, limit: 100, offset: 0 });
  expect(cards()).toHaveLength(100);
});

test('confirming a face takes its card away and its person\'s badge down', async () => {
  await click(personRow('Ana'));
  await click(cards()[0]);
  expect(cards()).toHaveLength(99);
  expect(badgeOf('Ana')).toBe('149');
});

test('next continues where the server\'s list now continues', async () => {
  await click(personRow('Ana'));
  await click(cards()[0]);                 // one of the first hundred is gone
  const next = [...container.querySelectorAll('button')]
    .find((b) => b.textContent.includes('Next'));
  await click(next);
  const asked = mockCalls.filter((c) => c.url === 'faces');
  // 99 left on page one, so the server's 100th remaining face starts page two.
  expect(asked[asked.length - 1].params.offset).toBe(99);
  expect(cards()[0]).toBeTruthy();
  expect(cards()).toHaveLength(50);        // 149 remaining - 99 on page one
});

// ─── The check at tagging time (similar-people-spec.md 8) ───────────────────

const button = (text) => [...container.querySelectorAll('button')].find((b) => b.textContent === text);

test('a face also like someone else asks once, and records the answer', async () => {
  mockAlike.add(1000);
  await click(personRow('Ana'));
  expect(container.querySelectorAll('[data-testid="lookalike-badge"]')).toHaveLength(1);
  await click(cards()[0]);
  const ask = container.querySelector('[data-testid="lookalike-ask"]');
  expect(ask.textContent).toContain('also looks like Ben. Tag it as Ana?');
  expect(mockDone.has(1000)).toBe(false);          // nothing tagged yet
  await click([...ask.querySelectorAll('button')].find((b) => b.textContent === 'Ben'));
  expect(mockAnswers).toEqual([{ face_id: 1000, a: 1, b: 2, verdict: 'person',
                                 person_id: 2, face_was: null }]);
});

test('cancel leaves the face untagged', async () => {
  mockAlike.add(1000);
  await click(personRow('Ana'));
  await click(cards()[0]);
  await click(button('Cancel'));
  expect(container.querySelector('[data-testid="lookalike-ask"]')).toBeNull();
  expect(mockAnswers).toHaveLength(0);
  expect(cards()).toHaveLength(100);
});

test('a face with no look-alike tags with no question', async () => {
  await click(personRow('Ana'));
  await click(cards()[0]);
  expect(container.querySelector('[data-testid="lookalike-ask"]')).toBeNull();
  expect(mockDone.has(1000)).toBe(true);
});

test('tagging a page can leave the look-alikes out', async () => {
  mockAlike.add(1001);
  mockAlike.add(1002);
  await click(personRow('Ana'));
  await click([...container.querySelectorAll('button')].find((b) => /accept all/i.test(b.textContent)));
  // The modal renders into document.body, outside the container.
  expect(document.querySelector('[data-testid="lookalike-bulk"]').textContent).toContain('2 of these');
  await click([...document.querySelectorAll('button')].find((b) => b.textContent === 'Leave those 2 out'));
  expect(mockBulk).toHaveLength(1);
  expect(mockBulk[0]).toHaveLength(98);
  expect(mockBulk[0]).not.toContain(1001);
});

// ─── The right side's sections are tabs ─────────────────────────────────────

test('with AI tags off there is one tab, Candidates', async () => {
  await click(personRow('Ana'));
  expect(tabs()).toEqual(['Candidates (150)']);
  expect(container.querySelector('[data-testid="ai-strip"]')).toBeNull();
});

test('with AI tags on, the AI tags are a tab of their own', async () => {
  mockCatalog.activeCatalog = { ...mockCatalog.activeCatalog, ai_tags_mode: 'on' };
  await remount();
  await click(personRow('Ana'));
  expect(tabs()).toEqual(['Candidates (150)', 'AI tagged as Ana (2)']);
  expect(cards()).toHaveLength(100);                       // Candidates shown first
  expect(container.querySelector('[data-testid="ai-strip"]')).toBeNull();

  const aiTab = [...container.querySelectorAll('[role="tab"]')][1];
  await click(aiTab);
  expect(aiTab.getAttribute('aria-selected')).toBe('true');
  expect(container.querySelector('[data-testid="ai-strip"]')).toBeTruthy();
  expect(cards()).toHaveLength(0);                         // candidates hidden
  const aiLink = container.querySelector('[data-testid="ai-strip"] [data-testid="photo-link"]');
  expect(aiLink.getAttribute('href')).toBe('/photos/7/77');
  expect(aiLink.getAttribute('target')).toBe('_blank');

  // Yes on one AI tag: it leaves the tab and the count follows.
  const yes = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Yes');
  await click(yes);
  expect(tabs()[1]).toBe('AI tagged as Ana (1)');
});

test('each candidate links to its whole photo, in a new tab', async () => {
  await click(personRow('Ana'));
  const links = [...container.querySelectorAll('[data-testid="photo-link"]')];
  expect(links).toHaveLength(100);
  expect(links[0].getAttribute('href')).toBe('/photos/7/1');
  expect(links[0].getAttribute('target')).toBe('_blank');
  expect(links[0].getAttribute('rel')).toBe('noopener noreferrer');
  expect(links[0].parentElement.textContent).toBe('2021-05-05 · photo ↗');
});
