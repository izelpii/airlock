import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { MemoryRouter } from 'react-router-dom';
import EventToAlbumCard from './EventToAlbumCard';

// Plain functions, not jest.fn: CRA's resetMocks clears jest.fn implementations.
const mockState = { calls: [], reply: null, fail: false };

jest.mock('../services/api', () => ({
  albumAPI: {
    getAll: () => Promise.resolve({ data: [
      { id: 2, name: 'Summer', mode: 'tools' },
      { id: 1, name: 'Beach', mode: 'words' }] }),
    importEventToSection: (c, albumId, eventId) => {
      mockState.calls.push([c, albumId, eventId]);
      if (mockState.fail) {
        // eslint-disable-next-line prefer-promise-reject-errors
        return Promise.reject({ response: { status: 500, data: { error: 'Boom' } } });
      }
      return Promise.resolve({ data: mockState.reply });
    },
  },
}));

let div; let root;
beforeEach(() => {
  mockState.calls = []; mockState.fail = false;
  mockState.reply = { id: 50, name: 'Beach day', photo_count: 42, was_reimport: false };
  div = document.createElement('div'); document.body.appendChild(div);
  root = createRoot(div);
});
afterEach(async () => { await act(async () => root.unmount()); div.remove(); });

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
const render = async (photoCount = 42) => {
  await act(async () => {
    root.render(<MemoryRouter>
      <EventToAlbumCard catalogId={9} eventId="77" photoCount={photoCount} />
    </MemoryRouter>);
  });
  await flush();
};
const pick = async (value) => {
  const sel = div.querySelector('select[aria-label="Album"]');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(sel, String(value));
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
};
const addButton = () => [...div.querySelectorAll('button')].find((b) => b.textContent === 'Add');
const clickAdd = async () => { await act(async () => { addButton().click(); }); await flush(); };
const status = () => div.querySelector('[data-testid="event-to-album-status"]');

test('adds the whole event in one request and links to the album', async () => {
  await render();
  expect(div.textContent).toContain('All 42 photos of this event');
  expect(addButton().disabled).toBe(true);
  await pick(2);
  await clickAdd();
  expect(mockState.calls).toEqual([[9, 2, 77]]);
  expect(status().textContent).toContain('Added 42 photos to Summer');
  expect(status().querySelector('a').getAttribute('href')).toBe('/albums/tools/2');
});

test('doing it again says the section was updated', async () => {
  mockState.reply = { id: 50, photo_count: 43, was_reimport: true };
  await render();
  await pick(1);
  await clickAdd();
  expect(status().textContent).toContain('Updated: 43 photos in Beach');
});

test('an error is shown', async () => {
  mockState.fail = true;
  await render();
  await pick(1);
  await clickAdd();
  expect(status().textContent).toBe('Boom');
});

test('an empty event cannot be added', async () => {
  await render(0);
  await pick(1);
  expect(addButton().disabled).toBe(true);
});
