import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { AiSampleCard, AiTagStrip } from './AiTagPanels';

// Identify people's AI sections (ai-face-tags-spec.md 8.2, 8.3).

const mockCalls = [];
const mockState = { stats: { checked: 0, yes: 0, no: 0, unsure: 0, precision: null } };
const tag = (id, person = 1, name = 'Ana') => ({
  face_id: id, person_id: person, person_name: name, confidence: 0.987, distance: 0.21,
  margin: 0.15, runner_up_name: 'Lucia', file_path: `Images/${id}.jpg`, x: 0, y: 0, w: 10, h: 10,
});

jest.mock('../services/api', () => ({
  aiTagAPI: {
    summary: () => Promise.resolve({ data: { total: 1234 } }),
    reviewStats: () => Promise.resolve({ data: mockState.stats }),
    list: (cid, opts) => {
      mockCalls.push(['list', opts]);
      return Promise.resolve({ data: { tags: [tag(11), tag(12)], total: 2 } });
    },
    accept: (...a) => { mockCalls.push(['accept', ...a]); return Promise.resolve({ data: {} }); },
    reject: (...a) => { mockCalls.push(['reject', ...a]); return Promise.resolve({ data: {} }); },
    unsure: (...a) => { mockCalls.push(['unsure', ...a]); return Promise.resolve({ data: {} }); },
    acceptBulk: (...a) => {
      mockCalls.push(['bulk', ...a]);
      return Promise.resolve({ data: { accepted: a[2], skipped: [] } });
    },
  },
  catalogAPI: { update: (...a) => { mockCalls.push(['update', ...a]); return Promise.resolve({}); } },
}));

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
beforeEach(() => {
  mockCalls.length = 0;
  mockState.stats = { checked: 0, yes: 0, no: 0, unsure: 0, precision: null };
  window.confirm = () => true;
});

async function render(el) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => { root.render(el); });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  const button = (text) => [...container.querySelectorAll('button')].find((b) => b.textContent === text);
  const click = async (b) => {
    await act(async () => { b.click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  };
  return { container, root, button, click };
}

test('shadow: check a sample, record verdicts, switch on only after 100', async () => {
  const modes = [];
  const { container, root, button, click } = await render(
    <AiSampleCard catalog={{ id: 7 }} isOwner onModeChanged={(m) => modes.push(m)} />);
  expect(container.textContent).toContain('1,234 faces would be tagged');
  expect(button('Switch AI tags on').disabled).toBe(true);

  await click(button('Check a sample'));
  expect(mockCalls[0]).toEqual(['list', { order: 'random', unreviewed: true, limit: 50 }]);
  expect(container.querySelectorAll('[data-testid="ai-face"]')).toHaveLength(2);
  expect(container.textContent).toContain('Ana?');
  expect(container.textContent).toContain('AI 98%');       // rounded down

  mockState.stats = { checked: 100, yes: 98, no: 2, unsure: 0, precision: 0.98, low: 0.93, high: 0.99 };
  await click(button('Right'));
  expect(mockCalls).toContainEqual(['accept', 7, 11, 1, true]);
  expect(container.querySelector('[data-testid="ai-tally"]').textContent).toContain('Right 98 of 100');
  await click(button('Wrong'));
  expect(mockCalls).toContainEqual(['reject', 7, 12, 1, true]);

  expect(button('Switch AI tags on').disabled).toBe(false);
  await click(button('Switch AI tags on'));
  expect(mockCalls).toContainEqual(['update', 7, { ai_tags_mode: 'on' }]);
  expect(modes).toEqual(['on']);
  act(() => root.unmount());
});

test('shadow: a viewer or editor cannot switch it on', async () => {
  const { button, root } = await render(<AiSampleCard catalog={{ id: 7 }} isOwner={false} onModeChanged={() => {}} />);
  expect(button('Switch AI tags on')).toBeUndefined();
  act(() => root.unmount());
});

test('on: a person\'s AI tags, Yes, Not them, and Yes to all on this page', async () => {
  const changes = [];
  const { container, root, button, click } = await render(
    <AiTagStrip catalogId={7} person={{ id: 1, name: 'Ana' }} onChanged={(w, n) => changes.push([w, n])} />);
  expect(container.textContent).toContain('AI tagged as Ana (2)');
  await click([...container.querySelectorAll('button')].find((b) => b.textContent === 'Yes'));
  expect(mockCalls).toContainEqual(['accept', 7, 11, 1]);
  await click(button('Not Ana'));
  expect(mockCalls).toContainEqual(['reject', 7, 12, 1]);
  expect(changes).toEqual([['accepted', 1], ['rejected', 1]]);
  act(() => root.unmount());
});

test('on: "Yes to all on this page" sends the page and asks first', async () => {
  const { root, button, click } = await render(<AiTagStrip catalogId={7} person={{ id: 1, name: 'Ana' }} />);
  await click(button('Yes to all on this page'));
  expect(mockCalls).toContainEqual(['bulk', 7, 1, [11, 12]]);
  act(() => root.unmount());
});
