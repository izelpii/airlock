import React from 'react';

// ─── The look shared by album, deployment and catalog cards ──────────────────
// From the owner's mockup (2026-12-02), first used on album cards: a white
// card with a thin strip of colour along its top edge, the kind of card in a
// small pill in the corner, and the name large beside grey icon actions.
//
// ONE colour per KIND of card, not one per card: the colour says "this is a
// deployment", and the name or cover says which one. The per-card gradients
// this replaced (the 50px CardBand, removed in v6.13.10) said neither. A card that is switched off - a
// closed catalog, a disabled deployment - is drawn in grey instead.
//
// The controls' quieter look (grey icons, small outlined buttons) is CSS in
// App.css, under .card-icon-actions and .card-compact-actions, so it reaches
// buttons a page draws itself.

export const CARD_KIND_ACCENT = {
  album: '#e8707a',
  deployment: '#5a67d8',
  catalog: '#2f9e86',
  event: '#e0a030',
  user: '#3d9bd6',
  person: '#8e6bd6',
  pet: '#b9773f',
  location: '#6a9f3a',
  savedSearch: '#c45ab3',
};

// What the pill says, where it differs from the key.
const KIND_LABEL = { savedSearch: 'saved search' };
export const MUTED_ACCENT = '#adb5bd';

export const accentFor = (kind, muted = false) =>
  (muted ? MUTED_ACCENT : CARD_KIND_ACCENT[kind] || MUTED_ACCENT);

// The card's own box: pass to a CCard's style, alongside its size.
export const cardChromeStyle = (kind, { muted = false } = {}) => ({
  border: '1px solid #e9ecef',
  borderTop: `4px solid ${accentFor(kind, muted)}`,
  borderRadius: 6,
  boxShadow: '0 1px 3px rgba(0,0,0,0.06)',
  overflow: 'hidden',
});

// The kind of card, top right: small capitals in the accent colour, on a tint
// of it.
export const KindPill = ({ label, colour }) => (
  <span data-testid="card-kind" style={{
    display: 'inline-block', padding: '2px 10px', borderRadius: 999,
    border: `1px solid ${colour}`, color: colour, background: `${colour}14`,
    fontSize: '0.62rem', fontWeight: 700, letterSpacing: '0.08em',
    textTransform: 'uppercase', lineHeight: 1.5,
  }}>
    {label}
  </span>
);

// A small outlined pill for a card's status line: quieter than a filled badge.
export const StatusPill = ({ colour = '#868e96', border, title, children }) => (
  <span title={title} style={{
    display: 'inline-block', padding: '0 7px', borderRadius: 999,
    border: `1px solid ${border || colour}`, color: colour,
    fontSize: '0.68rem', lineHeight: 1.6, whiteSpace: 'nowrap',
  }}>
    {children}
  </span>
);

// The top of the card: the pill, then the name with the actions beside it,
// then a line of small details underneath.
//
//   kind      a key of CARD_KIND_ACCENT - the pill and its colour
//   muted     grey instead of the kind's colour
//   compact   for the narrow cards (213-260px: events, people, pets,
//             locations, saved searches) - a smaller name and less padding
//   title     the name
//   icon      something drawn before the name (a lock, say)
//   actions   the icon buttons on the right
//   meta      the small line under the name
export const CardHead = ({
  kind, muted = false, title, icon, actions, meta, compact = false,
}) => (
  <div style={{ padding: compact ? '8px 8px 8px 12px' : '10px 12px 10px 16px',
                flexShrink: 0 }}>
    <div className="d-flex justify-content-end">
      <KindPill label={KIND_LABEL[kind] || kind} colour={accentFor(kind, muted)} />
    </div>
    <div className="d-flex justify-content-between align-items-center mt-1">
      <div className="d-flex align-items-center gap-2 overflow-hidden me-2">
        {icon}
        <div className="text-truncate"
             style={{ fontSize: compact ? '1rem' : '1.3rem', fontWeight: 500,
                      color: '#212529' }}
             title={typeof title === 'string' ? title : undefined}>
          {title}
        </div>
      </div>
      {actions && <div className="d-flex flex-shrink-0 card-icon-actions">{actions}</div>}
    </div>
    {meta && (
      <div className="d-flex gap-1 flex-wrap align-items-center mt-1"
           style={{ fontSize: '0.72rem', color: '#868e96' }}>
        {meta}
      </div>
    )}
  </div>
);

// The label of a value in a card's body, for pages that lay the value out
// themselves.
export const cardLabelStyle = {
  fontSize: '0.72rem', fontWeight: 600, color: '#343a40', marginBottom: 2,
};

// A labelled value in a card's body: a small dark label over grey text.
export const CardField = ({ label, children, breakAll = false, className = 'mb-2' }) => (
  <div className={className}>
    <div style={cardLabelStyle}>
      {label}
    </div>
    <div style={{ fontSize: '0.8rem', color: '#6c757d',
                  wordBreak: breakAll ? 'break-all' : 'break-word' }}>
      {children}
    </div>
  </div>
);
