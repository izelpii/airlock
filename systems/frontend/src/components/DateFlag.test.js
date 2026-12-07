import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import DateFlag, { describeSource } from './DateFlag';
import DateFlagTool from './DateFlagTool';

// "This date is wrong": the Date card's switch (DateFlag) and the saved search
// tool panel's card (DateFlagTool). backend/date_flags.py holds the mark.

const mockCalls = [];
let mockResult;
let mockRole = 'editor';

global.IS_REACT_ACT_ENVIRONMENT = true;

// Plain functions, not jest.fn: CRA's resetMocks clears jest.fn implementations.
jest.mock('../services/api', () => ({
  photoAPI: {
    setDateInvalid: (...args) => {
      mockCalls.push(args);
      return mockResult(...args);
    },
  },
}));
jest.mock('../context/CatalogContext', () => ({
  useCatalog: () => ({ activeCatalog: { id: 7, role: mockRole } }),
}));

let container;
let root;

beforeEach(() => {
  mockCalls.length = 0;
  mockRole = 'editor';
  mockResult = (cid, ids, invalid) => Promise.resolve({ data: { changed: ids.length, file_ids: ids, invalid } });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const render = async (el) => {
  await act(async () => { root.render(el); });
};

const click = async (el) => {
  await act(async () => { el.click(); });
};

const button = (re) => [...container.querySelectorAll('button')].find((b) => re.test(b.textContent.trim()));

describe('describeSource', () => {
  it('says where a date came from in words', () => {
    expect(describeSource('filesystem')).toBe("guessed from the file's timestamp");
    expect(describeSource('directory')).toBe('from the folder name');
    expect(describeSource('something-new')).toBe('from something-new');
    expect(describeSource(null)).toBeNull();
  });
});

describe('DateFlag', () => {
  it('shows the badge only when marked, and the source', async () => {
    await render(<DateFlag fileId={3} invalid={false} source="exif" />);
    expect(container.querySelector('[data-testid="date-wrong-badge"]')).toBeNull();
    expect(container.textContent).toContain('Date from the camera (EXIF)');
    await render(<DateFlag fileId={3} invalid source="exif" />);
    expect(container.querySelector('[data-testid="date-wrong-badge"]')).not.toBeNull();
  });

  it('marks and clears through the API and reports the new state', async () => {
    const seen = [];
    await render(<DateFlag fileId={3} invalid={false} source="exif" onChange={(v) => seen.push(v)} />);
    await click(container.querySelector('input[type="checkbox"]'));
    expect(mockCalls).toEqual([[7, [3], true]]);
    expect(seen).toEqual([true]);
  });

  it('keeps the state and says so when saving fails', async () => {
    mockResult = () => Promise.reject({ response: { data: { error: 'nope' } } });
    const seen = [];
    await render(<DateFlag fileId={3} invalid={false} onChange={(v) => seen.push(v)} />);
    await click(container.querySelector('input[type="checkbox"]'));
    expect(seen).toEqual([]);
    expect(container.textContent).toContain('nope');
  });

  it('has no switch for a viewer', async () => {
    mockRole = 'viewer';
    await render(<DateFlag fileId={3} invalid source="exif" />);
    expect(container.querySelector('input[type="checkbox"]')).toBeNull();
    expect(container.querySelector('[data-testid="date-wrong-badge"]')).not.toBeNull();
  });
});

describe('DateFlagTool', () => {
  const invalid = new Map([[1, true], [2, false], [3, false]]);

  it('counts what is already marked and marks the selection', async () => {
    const changed = [];
    await render(<DateFlagTool catalogId={7} selectedIds={[1, 2, 3]} invalidById={invalid} canEdit
                               onChanged={(ids, v) => changed.push([ids, v])} />);
    expect(container.textContent).toContain('1 of 3 selected already marked.');
    await click(button(/^Mark 3 as wrong$/));
    expect(mockCalls).toEqual([[7, [1, 2, 3], true]]);
    expect(changed).toEqual([[[1, 2, 3], true]]);
    expect(container.textContent).toContain('Marked 3 as having a wrong date.');
  });

  it('clears the mark', async () => {
    await render(<DateFlagTool catalogId={7} selectedIds={[1, 2]} invalidById={invalid} canEdit />);
    await click(button(/^Clear the mark$/));
    expect(mockCalls).toEqual([[7, [1, 2], false]]);
  });

  it('disables what would do nothing', async () => {
    await render(<DateFlagTool catalogId={7} selectedIds={[]} invalidById={invalid} canEdit />);
    expect(button(/^Mark as wrong$/).disabled).toBe(true);
    await render(<DateFlagTool catalogId={7} selectedIds={[1]} invalidById={invalid} canEdit />);
    expect(button(/^Mark 1 as wrong$/).disabled).toBe(true);           // already marked
    await render(<DateFlagTool catalogId={7} selectedIds={[2]} invalidById={invalid} canEdit />);
    expect(button(/^Clear the mark$/).disabled).toBe(true);            // nothing to clear
    await render(<DateFlagTool catalogId={7} selectedIds={[2]} invalidById={invalid} canEdit={false} />);
    expect(button(/^Mark 1 as wrong$/).disabled).toBe(true);
    expect(container.textContent).toContain('Marking dates needs editor access.');
  });
});
