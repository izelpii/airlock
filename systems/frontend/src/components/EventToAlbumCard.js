import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { CButton, CCard, CCardBody, CCardHeader, CSpinner } from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilLibraryAdd } from '@coreui/icons';
import { albumAPI } from '../services/api';
import { albumRoute } from './AddToAlbumCard';

// ─── Add a whole event to an album ────────────────────────────────────────────
// The event page's counterpart of the Photos page's "Add to album" card: pick
// an album, press Add, and every photo and video in the event goes into it.
//
// It goes in as one section named after the event - the same import the album
// editor's "add an event" does (import-event, album_templates.add_event_section),
// so it is one request and one rebuild of the album's folder however large the
// event. Doing it again refreshes that section to the event's current photos
// rather than adding a second copy.
//
// The photos stay in the event: an event is the photos taken in a stretch of
// time, so nothing can take them out of it.

const EventToAlbumCard = ({ catalogId, eventId, photoCount }) => {
  const [albums, setAlbums] = useState(null);       // null while loading
  const [albumId, setAlbumId] = useState('');
  const [adding, setAdding] = useState(false);
  const [status, setStatus] = useState(null);       // { ok, text, album }

  useEffect(() => {
    let live = true;
    setAlbums(null); setAlbumId(''); setStatus(null);
    albumAPI.getAll(catalogId)
      .then(({ data }) => {
        if (!live) return;
        setAlbums((Array.isArray(data) ? data : [])
          .slice().sort((a, b) => (a.name || '').localeCompare(b.name || '')));
      })
      .catch(() => { if (live) setAlbums([]); });
    return () => { live = false; };
  }, [catalogId, eventId]);

  const album = albums?.find((a) => String(a.id) === String(albumId));
  const n = Number(photoCount) || 0;

  const add = async () => {
    if (!album) return;
    setAdding(true); setStatus(null);
    try {
      const { data } = await albumAPI.importEventToSection(catalogId, album.id, Number(eventId));
      const count = data?.photo_count ?? n;
      const what = `${count} photo${count === 1 ? '' : 's'}`;
      setStatus({
        ok: true,
        album,
        text: data?.was_reimport ? `Updated: ${what} in` : `Added ${what} to`,
      });
    } catch (e) {
      setStatus({ ok: false, text: e?.response?.data?.error || 'Could not add the event.' });
    } finally {
      setAdding(false);
    }
  };

  return (
    <CCard data-testid="event-to-album">
      <CCardHeader className="d-flex align-items-center py-2">
        <CIcon icon={cilLibraryAdd} className="me-2" />
        <strong>Add to album</strong>
      </CCardHeader>
      <CCardBody className="py-2">
        {albums === null ? (
          <CSpinner size="sm" />
        ) : albums.length === 0 ? (
          <div style={{ fontSize: '0.8rem', color: '#888', fontStyle: 'italic' }}>
            No albums yet. <Link to="/albums">Make one</Link>
          </div>
        ) : (
          <>
            <select className="form-select form-select-sm mb-2" aria-label="Album"
                    value={albumId}
                    onChange={(e) => { setAlbumId(e.target.value); setStatus(null); }}>
              <option value="">Choose an album…</option>
              {albums.map((a) => (
                <option key={a.id} value={a.id}>{a.name || `Album ${a.id}`}</option>
              ))}
            </select>
            <div style={{ fontSize: '0.72rem', color: '#888' }} className="mb-2">
              All {n} photo{n === 1 ? '' : 's'} of this event, as a section named after it.
            </div>
            <div className="d-flex align-items-center justify-content-between gap-2">
              <div style={{ fontSize: '0.72rem', minWidth: 0 }} data-testid="event-to-album-status">
                {status && (status.ok ? (
                  <span style={{ color: '#2e7d32' }}>
                    ✓ {status.text} <Link to={albumRoute(status.album)}>{status.album.name}</Link>
                  </span>
                ) : (
                  <span className="text-danger">{status.text}</span>
                ))}
              </div>
              <CButton size="sm" color="primary" variant="outline" className="flex-shrink-0"
                       disabled={!album || n === 0 || adding} onClick={add}>
                {adding ? <CSpinner size="sm" /> : 'Add'}
              </CButton>
            </div>
          </>
        )}
      </CCardBody>
    </CCard>
  );
};

export default EventToAlbumCard;
