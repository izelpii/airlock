import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import AddToAlbumCard, { albumRoute } from './AddToAlbumCard';

// Plain functions, not jest.fn: CRA's resetMocks clears jest.fn implementations.
const mockState = { sections: {}, calls: [], addStatus: 201 };

jest.mock('../services/api', () => ({
  albumAPI: {
    getAll: () => Promise.resolve({ data: [
      { id: 2, name: 'Summer', mode: 'tools' },
      { id: 1, name: 'Beach', mode: 'words' },
      { id: 3, name: 'Empty', mode: 'tools' }] }),
    getById: (c, id) => Promise.resolve({ data: { id, sections: mockState.sections[id] || [] } }),
    createSection: (c, albumId, name) => {
      mockState.calls.push(['createSection', albumId, name]);
      return Promise.resolve({ data: { id: 99, name } });
    },
    addSectionPhoto: (c, albumId, sectionId, fileId) => {
      mockState.calls.push(['add', albumId, String(sectionId), fileId]);
      if (mockState.addStatus === 409) {
        // eslint-disable-next-line prefer-promise-reject-errors
        return Promise.reject({ response: { status: 409, data: { error: 'dup' } } });
      }
      return Promise.resolve({ data: {} });
    },
  },
}));

let div; let root;
beforeEach(() => {
  mockState.sections = {
    1: [{ id: 10, name: 'All' }],
    2: [{ id: 20, name: 'June' }, { id: 21, name: 'July' }],
    3: [],
  };
  mockState.calls = []; mockState.addStatus = 201;
  div = document.createElement('div'); document.body.appendChild(div);
  root = createRoot(div);
});
afterEach(async () => { await act(async () => root.unmount()); div.remove(); });

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
const render = async (fileId = 7) => {
  await act(async () => {
    root.render(<MemoryRouter><AddToAlbumCard catalogId={9} fileId={fileId} /></MemoryRouter>);
  });
  await flush();
};
const pick = async (label, value) => {
  const sel = div.querySelector(`select[aria-label="${label}"]`);
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
    setter.call(sel, String(value));
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await flush();
};
const addButton = () => [...div.querySelectorAll('button')].find((b) => b.textContent === 'Add');
const clickAdd = async () => { await act(async () => { addButton().click(); }); await flush(); };

test('lists albums by name and waits for a choice', async () => {
  await render();
  const names = [...div.querySelectorAll('select[aria-label="Album"] option')].map((o) => o.textContent);
  expect(names).toEqual(['Choose an album…', 'Beach', 'Empty', 'Summer']);
  expect(addButton().disabled).toBe(true);
});

test('one section: adds there without asking', async () => {
  await render();
  await pick('Album', 1);
  expect(div.querySelector('select[aria-label="Section"]')).toBeNull();
  await clickAdd();
  expect(mockState.calls).toEqual([['add', 1, '10', 7]]);
  const status = div.querySelector('[data-testid="add-to-album-status"]');
  expect(status.textContent).toContain('Added to Beach');
  expect(status.querySelector('a').getAttribute('href')).toBe('/albums/words/1');
});

test('several sections: asks which, and adds to the chosen one', async () => {
  await render();
  await pick('Album', 2);
  await pick('Section', 21);
  await clickAdd();
  expect(mockState.calls).toEqual([['add', 2, '21', 7]]);
});

test('no sections: makes one named after the album first', async () => {
  await render();
  await pick('Album', 3);
  await clickAdd();
  expect(mockState.calls).toEqual([['createSection', 3, 'Empty'], ['add', 3, '99', 7]]);
});

test('a photo already there says so, and moving on clears the message', async () => {
  mockState.addStatus = 409;
  await render();
  await pick('Album', 1);
  await clickAdd();
  const status = () => div.querySelector('[data-testid="add-to-album-status"]').textContent;
  expect(status()).toContain('Already in Beach');
  await render(8);
  expect(status()).toBe('');
  // The album stays chosen for the next photo.
  expect(div.querySelector('select[aria-label="Album"]').value).toBe('1');
});

test('albumRoute follows the album mode', () => {
  expect(albumRoute({ id: 4, mode: 'tools' })).toBe('/albums/tools/4');
  expect(albumRoute({ id: 4, mode: 'words' })).toBe('/albums/words/4');
});
