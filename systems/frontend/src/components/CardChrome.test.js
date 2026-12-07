import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import {
  CardHead, CARD_KIND_ACCENT, MUTED_ACCENT, accentFor, cardChromeStyle,
} from './CardChrome';

// One colour per KIND of card - album, deployment, catalog - and grey for a
// card that is switched off (a closed catalog, a disabled deployment).

describe('CardChrome', () => {
  it('gives each kind its own colour, and every card of a kind the same one', () => {
    const colours = Object.values(CARD_KIND_ACCENT);
    expect(new Set(colours).size).toBe(colours.length);
    expect(cardChromeStyle('album').borderTop).toContain(CARD_KIND_ACCENT.album);
    expect(cardChromeStyle('deployment').borderTop).toContain(CARD_KIND_ACCENT.deployment);
  });

  it('draws a switched-off card in grey', () => {
    expect(accentFor('catalog', true)).toBe(MUTED_ACCENT);
    expect(cardChromeStyle('catalog', { muted: true }).borderTop).toContain(MUTED_ACCENT);
  });

  it('names the kind of card, the card and its actions', async () => {
    const el = document.createElement('div');
    const root = createRoot(el);
    await act(async () => {
      root.render(<CardHead kind="deployment" title="Family site"
                            actions={<button type="button">edit</button>}
                            meta={<span>3 albums</span>} />);
    });
    expect(el.querySelector('[data-testid="card-kind"]').textContent).toBe('deployment');
    expect(el.textContent).toContain('Family site');
    expect(el.textContent).toContain('3 albums');
    expect(el.querySelector('.card-icon-actions button')).not.toBeNull();
    await act(async () => root.unmount());
  });
});
