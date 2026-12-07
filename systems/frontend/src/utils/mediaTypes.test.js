import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { extOf, isRaw, needsRenderedCopy, RAW_EXTENSIONS } from './mediaTypes';
import { Filmstrip } from '../components/Filmstrip';

// The browser's one list of RAW types (fix-raw-import-spec.md section 7.2), and
// the tile a RAW with no preview gets instead of a broken image (7.3).

global.IS_REACT_ACT_ENVIRONMENT = true;
// jsdom has no scrolling; the strip keeps its selected tile in view with it.
window.HTMLElement.prototype.scrollTo = function scrollTo() {};

it('knows every RAW format, case-insensitively', () => {
  expect(RAW_EXTENSIONS.size).toBe(27);
  expect(isRaw('IMG_1.PEF')).toBe(true);
  expect(isRaw('a.x3f')).toBe(true);
  expect(isRaw('a.jpg')).toBe(false);
  expect(needsRenderedCopy('a.HEIC')).toBe(true);
  expect(needsRenderedCopy('a.srw')).toBe(true);
  expect(needsRenderedCopy('a.png')).toBe(false);
  expect(extOf('noext')).toBe('');
});

it('shows "RAW · no preview" when a RAW tile has no image', async () => {
  const el = document.createElement('div');
  document.body.appendChild(el);
  const root = createRoot(el);
  const items = [{ id: 1, file_name: 'IMG_1.pef' }, { id: 2, file_name: 'a.jpg' }];
  await act(async () => {
    root.render(<Filmstrip items={items} activeId={1} activeIndex={0} srcFor={() => '/t.jpg'} onSelect={() => {}} />);
  });
  const imgs = el.querySelectorAll('img');
  await act(async () => { imgs.forEach((i) => i.dispatchEvent(new Event('error'))); });
  expect(el.querySelectorAll('[data-testid="raw-no-preview"]')).toHaveLength(1);
  expect(el.querySelector('[data-testid="raw-no-preview"]').textContent).toBe('RAWno preview');
  act(() => root.unmount());
  el.remove();
});
