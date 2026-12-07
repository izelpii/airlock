import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import LocationsMap from './LocationsMap';

// Clicking a map marker lists its events in the panel, paged - the only way to
// reach the events of a marker that groups several places.

global.IS_REACT_ACT_ENVIRONMENT = true;

const mockNavigate = [];
const mockEventsCalls = [];
let mockEventsTotal = 45;

jest.mock('react-router-dom', () => ({ useNavigate: () => (to) => mockNavigate.push(to) }));
jest.mock('../context/CatalogContext', () => ({ useCatalog: () => ({ activeCatalog: { id: 7 } }) }));
jest.mock('../components/YearRange', () => () => null);
jest.mock('leaflet/dist/leaflet.css', () => ({}));
// Leaflet needs a real layout; a marker here is a button that fires its click.
jest.mock('react-leaflet', () => ({
  MapContainer: ({ children }) => <div>{children}</div>,
  TileLayer: () => null,
  Tooltip: () => null,
  Popup: () => null,
  useMapEvents: () => null,
  CircleMarker: ({ eventHandlers, center }) => (
    <button data-testid="marker" data-at={center.join(',')} onClick={() => eventHandlers.click()} />
  ),
}));
jest.mock('../services/api', () => ({
  locationAPI: {
    map: () => Promise.resolve({ data: {
      groups: [{ lat: 1.01, lng: 2.01, locations: 2, events: 45, files: 90, cell: [1, 2], ids: [5, 6] }],
      years: { min: 2010, max: 2020, counts: {} }, round_to: 0,
      total: { locations: 2, events: 45, files: 90 },
    } }),
    mapEvents: (catalogId, args) => {
      mockEventsCalls.push([catalogId, args]);
      const events = [];
      for (let i = args.offset; i < Math.min(args.offset + args.limit, mockEventsTotal); i += 1) {
        events.push({ id: 100 + i, name: `Party ${i}`, start_time: '2019-04-21 10:00:00',
                      files_here: 2, places: ['Abuela', 'Tia'] });
      }
      return Promise.resolve({ data: {
        events, total: mockEventsTotal, offset: args.offset, limit: args.limit,
        locations: [{ id: 5, name: 'Abuela' }, { id: 6, name: 'Tia' }],
      } });
    },
  },
}));

let container;
let root;
beforeEach(() => {
  mockNavigate.length = 0;
  mockEventsCalls.length = 0;
  mockEventsTotal = 45;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

const flush = () => act(async () => { await Promise.resolve(); });
const click = async (el) => { await act(async () => { el.click(); }); await flush(); };
const button = (re) => [...container.querySelectorAll('button')].find((b) => re.test(b.textContent.trim()));
const events = () => [...container.querySelectorAll('[data-testid="marker-event"]')].map((b) => b.textContent);

it('lists a merged marker’s events and opens one', async () => {
  await act(async () => { root.render(<LocationsMap />); });
  await flush();
  expect(container.textContent).toContain('Click a marker to list its events here.');
  await click(container.querySelector('[data-testid="marker"]'));
  expect(mockEventsCalls[0]).toEqual([7, expect.objectContaining({ cell: [1, 2], roundTo: 0, offset: 0, limit: 20 })]);
  expect(container.textContent).toContain('2 locations here');
  expect(container.textContent).toContain('45 events, newest first');
  expect(events()).toHaveLength(20);
  // An event opens in a new tab: the map stays where it is.
  const party = [...container.querySelectorAll('[data-testid="marker-event"]')]
    .find((a) => a.textContent === 'Party 3');
  expect(party.tagName).toBe('A');
  expect(party.getAttribute('href')).toBe('/events/7/103');
  expect(party.getAttribute('target')).toBe('_blank');
  expect(party.getAttribute('rel')).toContain('noopener');
  await click(button(/^Tia$/));
  expect(mockNavigate).toEqual(['/locations/7/6']);
});

it('pages through the events', async () => {
  await act(async () => { root.render(<LocationsMap />); });
  await flush();
  await click(container.querySelector('[data-testid="marker"]'));
  expect(container.textContent).toContain('1–20 of 45');
  expect(button(/Newer/).disabled).toBe(true);
  await click(button(/Older/));
  await click(button(/Older/));
  expect(container.textContent).toContain('41–45 of 45');
  expect(events()).toEqual(['Party 40', 'Party 41', 'Party 42', 'Party 43', 'Party 44']);
  expect(button(/Older/).disabled).toBe(true);
  await click(button(/Newer/));
  expect(container.textContent).toContain('21–40 of 45');
});

it('has no pager for a short list, and closes', async () => {
  mockEventsTotal = 3;
  await act(async () => { root.render(<LocationsMap />); });
  await flush();
  await click(container.querySelector('[data-testid="marker"]'));
  expect(events()).toHaveLength(3);
  expect(button(/Older/)).toBeUndefined();
  await click(container.querySelector('button[aria-label="Close"]'));
  expect(container.querySelector('[data-testid="marker-events"]')).toBeNull();
});
