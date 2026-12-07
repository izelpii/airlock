import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import Workflows from './Workflows';

// The Workflows page: the queue (with each run's progress) is a column on the
// left, as Recent transfers is on the Transfers page; beside it two tabs,
// Pipeline (the diagram) and Executions (what was the Workflow Executions
// report).

jest.mock('../services/api', () => ({
  workflowAPI: {
    getDefaults: () => Promise.resolve({ data: [] }),
    graph: () => Promise.resolve({ data: { nodes: [] } }),
  },
  queueAPI: {},
}));
// One object, as the real context keeps: a new one each render would re-run
// the page's checks on every render.
const mockCatalog = { activeCatalog: { id: 7, role: 'owner' } };
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => mockCatalog }));
jest.mock('../components/WorkflowQueue', () => ({ catalogId }) => (
  <div data-testid="queue">{`queue ${catalogId}`}</div>));
jest.mock('../components/WorkflowCanvas', () => () => <div data-testid="canvas" />);
jest.mock('../components/WorkflowExecutionsReport', () => ({ catalogId }) => (
  <div data-testid="executions">{`executions ${catalogId}`}</div>));
jest.mock('../components/WorkflowForm', () => () => null);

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
          <Route path="/workflows" element={<><Workflows /><Probe /></>} />
          <Route path="/workflow-executions"
                 element={<Navigate to="/workflows?tab=executions" replace />} />
        </Routes>
      </MemoryRouter>,
    );
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
}

const tabs = () => [...container.querySelectorAll('[role="tab"]')];
const selected = () => tabs().find((t) => t.getAttribute('aria-selected') === 'true')?.textContent;
const has = (id) => container.querySelector(`[data-testid="${id}"]`) !== null;

beforeAll(() => { global.IS_REACT_ACT_ENVIRONMENT = true; });
afterEach(() => { act(() => root.unmount()); container.remove(); });

test('the queue is a column on the left, before the tabs', async () => {
  await open('/workflows');
  const column = container.querySelector('[data-testid="queue-column"]');
  expect(column.textContent).toBe('queue 7');
  expect(column.nextElementSibling.querySelector('[role="tablist"]')).not.toBeNull();
});

test('two tabs, Pipeline first; the tab follows the URL', async () => {
  await open('/workflows');
  expect(tabs().map((t) => t.textContent)).toEqual(['Pipeline', 'Executions']);
  expect(selected()).toBe('Pipeline');
  expect(has('canvas')).toBe(true);
  expect(has('executions')).toBe(false);

  await act(async () => { tabs()[1].click(); });
  expect(selected()).toBe('Executions');
  expect(location.search).toBe('?tab=executions');
  expect(container.querySelector('[data-testid="executions"]').textContent).toBe('executions 7');
  expect(has('canvas')).toBe(false);
  // The queue stays whichever tab is shown.
  expect(has('queue')).toBe(true);

  await act(async () => { tabs()[0].click(); });
  expect(selected()).toBe('Pipeline');
  expect(location.search).toBe('');
});

test('the old Workflow Executions address opens the Executions tab', async () => {
  await open('/workflow-executions');
  expect(location.pathname).toBe('/workflows');
  expect(selected()).toBe('Executions');
});
