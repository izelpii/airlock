import React from 'react';
import { CCard, CCol } from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilImage } from '@coreui/icons';
import { galleryThumbUrl, GALLERY_THUMB_SIZE } from '../config';
import {
  CARD_KIND_ACCENT, KindPill, CardHead, CardField, cardChromeStyle,
} from './CardChrome';

// ─── One album, as a card ─────────────────────────────────────────────────────
// THE album card. An album is one concept, so it has one card, drawn the same
// way wherever it appears: beside the deployment that publishes it, and in the
// list of albums that can be sent to another machine. Two spellings of the same
// card is how the two pages drift apart, and there is nothing about a page that
// makes an album a different kind of thing.
//
// What a page contributes is its CONTROLS, never the chrome:
//
//   headerActions  the icon buttons beside the name (edit, delete, …)
//   badges         extra badges under the name (e.g. which deployment)
//   children       a call to action pinned to the bottom
//   catalogId      which catalog to fetch the cover thumbnail from
//
// The look (2026-12-02, from the owner's mockup): a white card with a thin
// strip of colour along the top edge and a small "ALBUM" pill in the corner,
// in place of the 50px gradient band. EVERY album has the same colour - the
// colour says what kind of card it is, and the cover says which album; a
// different gradient per album was saying neither. Deployment and catalog
// cards have the same look in colours of their own (CardChrome.js).
//
// The cover under the name is a PHOTO FROM THE ALBUM, resolved by the albums
// endpoint (app._album_cover_file_id): the fastest way to tell two albums
// apart, and the same 320 thumbnail the event and section cards already draw.

// The colours, pill and head are shared with deployment and catalog cards.
export { CARD_KIND_ACCENT, KindPill };
export const ALBUM_ACCENT = CARD_KIND_ACCENT.album;

const DECOR_THEME = 'theme3';
const DECOR_COUNT = 20;
// No longer drawn by this card, kept because it is exported: the colours an
// album used to be given, derived from its id.
export const albumDecorator = (album) =>
  `${DECOR_THEME}/cardDeco${((Number(album?.id) || 0) * 7) % DECOR_COUNT + 1}.png`;

// As wide as catalog and deployment cards.
export const CARD_WIDTH = 360;
// A floor, not a fixed height: every card in a row lines up whether or not it
// has a description, and a long one still grows the card rather than being cut.
// Includes the cover.
export const CARD_MIN_HEIGHT = 400;

// How an album was built. Here rather than in either page, because the card is
// what shows it and both pages show the card.
export const ALBUM_MODE_OPTIONS = [
  {
    value: 'words',
    title: 'Create album with words',
    short: 'Words',
    description: 'Build the album with natural-language filters.',
    route: 'words',
  },
  {
    value: 'tools',
    title: 'Create album with tools',
    short: 'Tools',
    description: 'Build the album with tools.',
    route: 'tools',
  },
];

const modeOf = (album) =>
  ALBUM_MODE_OPTIONS.find((o) => o.value === album?.mode) || ALBUM_MODE_OPTIONS[0];

export function getAlbumEditorRoute(album) {
  return `/albums/${modeOf(album).route}/${album.id}`;
}

export const formatDate = (value) => {
  if (!value) return '—';
  const d = new Date(String(value).includes('T') ? value : String(value).replace(' ', 'T'));
  return Number.isNaN(d.getTime()) ? value : d.toLocaleDateString();
};

// Fixed height, full card width: a banner rather than a giant square, and every
// card in a row keeps the same one whether or not its album has a cover. It
// opens the BODY, under the header - the name and the controls are what the eye
// needs first, and the picture reads as the album's contents rather than as a
// title bar behind them.
export const COVER_HEIGHT = 130;

const AlbumCover = ({ album, catalogId }) => {
  const url = album?.cover_file_id && catalogId
    ? galleryThumbUrl(catalogId, album.cover_file_id, GALLERY_THUMB_SIZE)
    : null;
  return (
    <div style={{
      width: '100%', height: COVER_HEIGHT, flexShrink: 0, background: '#f1f3f4',
      display: 'flex', alignItems: 'center', justifyContent: 'center',
      overflow: 'hidden',
    }}>
      {url ? (
        <img
          src={url}
          alt=""
          loading="lazy"
          // A square thumbnail in a wide box: objectFit crops it rather than
          // stretching it, and the onError leaves the grey box behind if the
          // thumbnail has gone missing since the endpoint resolved it.
          style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
          onError={(e) => { e.currentTarget.style.display = 'none'; }}
        />
      ) : (
        // A real case, not a defensive branch: a new album has chosen no
        // photographs yet, and a photo has no thumbnail until that workflow
        // has run.
        <CIcon icon={cilImage} style={{ width: 32, height: 32, color: '#c4c8cc' }} />
      )}
    </div>
  );
};

const AlbumCard = ({ album, badges, headerActions, children, catalogId }) => (
  <CCol xs="auto">
    <CCard className="d-flex flex-column"
           style={{ width: CARD_WIDTH, minHeight: CARD_MIN_HEIGHT,
                    ...cardChromeStyle('album') }}>
      <CardHead
        kind="album"
        title={album.name}
        actions={headerActions}
        meta={(
          <>
            {album.photo_count != null && (
              <span className="me-1">
                <CIcon icon={cilImage} style={{ width: 11, height: 11 }} className="me-1" />
                {album.photo_count}
              </span>
            )}
            <span className="me-1">{modeOf(album).short}</span>
            {badges}
          </>
        )}
      />

      {/* The cover edge to edge, then the fields with padding of their own. */}
      <div className="d-flex flex-column flex-grow-1">
        <AlbumCover album={album} catalogId={catalogId} />
        <div className="d-flex flex-column flex-grow-1" style={{ padding: '10px 12px 12px 16px' }}>
          <CardField label="Created">{formatDate(album.created_at)}</CardField>
          <CardField label="Description">
            {album.description
              ? <span className="text-truncate d-block">{album.description}</span>
              : <span>—</span>}
          </CardField>
          {/* mt-auto: whatever the page puts here sits on the bottom edge, so a
              row of cards has its buttons on one line however tall each card
              is. */}
          {children && <div className="mt-auto pt-2 card-compact-actions">{children}</div>}
        </div>
      </div>
    </CCard>
  </CCol>
);

export default AlbumCard;
