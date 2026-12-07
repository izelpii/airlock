import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { CButton, CCard, CCardBody, CCardHeader, CSpinner } from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilLibraryAdd } from '@coreui/icons';
import { albumAPI } from '../services/api';

// ─── Add the photo on screen to an album ──────────────────────────────────────
// A card in the Photos page's left column: pick an album, press Add. An album
// keeps its photos in sections, so:
//   - one section: the photo goes there, and the section is never mentioned;
//   - several: a second list asks which one;
//   - none: a section named after the album is made first.
//
// The chosen album stays chosen while you move through the photos, so filling
// an album is "next photo, Add, next photo, Add".

export const albumRoute = (album) =>
  `/albums/${album.mode === 'tools' ? 'tools' : 'words'}/${album.id}`;

const AddToAlbumCard = ({ catalogId, fileId }) => {
  const [albums, setAlbums] = useState(null);       // null while loading
  const [albumId, setAlbumId] = useState('');
  const [sections, setSections] = useState(null);   // of the chosen album
  const [sectionId, setSectionId] = useState('');
  const [adding, setAdding] = useState(false);
  const [status, setStatus] = useState(null);       // { ok, text }

  useEffect(() => {
    let live = true;
    setAlbums(null); setAlbumId(''); setSections(null); setSectionId('');
    albumAPI.getAll(catalogId)
      .then(({ data }) => {
        if (!live) return;
        const list = (Array.isArray(data) ? data : [])
          .slice().sort((a, b) => (a.name || '').localeCompare(b.name || ''));
        setAlbums(list);
      })
      .catch(() => { if (live) setAlbums([]); });
    return () => { live = false; };
  }, [catalogId]);

  // A new photo: the last one's "Added" no longer describes it.
  useEffect(() => { setStatus(null); }, [fileId]);

  useEffect(() => {
    let live = true;
    setSections(null); setSectionId('');
    if (!albumId) return undefined;
    albumAPI.getById(catalogId, albumId)
      .then(({ data }) => {
        if (!live) return;
        const secs = data?.sections || [];
        setSections(secs);
        setSectionId(secs.length ? String(secs[0].id) : '');
      })
      .catch(() => { if (live) setSections([]); });
    return () => { live = false; };
  }, [catalogId, albumId]);

  const album = albums?.find((a) => String(a.id) === String(albumId));

  const add = async () => {
    if (!album || !fileId) return;
    setAdding(true); setStatus(null);
    try {
      let target = sectionId;
      if (!target) {
        const { data } = await albumAPI.createSection(catalogId, album.id, album.name || 'Photos');
        target = String(data.id);
        setSections([data]); setSectionId(target);
      }
      await albumAPI.addSectionPhoto(catalogId, album.id, target, fileId);
      setStatus({ ok: true, text: 'Added to' });
    } catch (e) {
      if (e?.response?.status === 409) {
        setStatus({ ok: true, text: 'Already in' });
      } else {
        setStatus({ ok: false, text: e?.response?.data?.error || 'Could not add the photo.' });
      }
    } finally {
      setAdding(false);
    }
  };

  return (
    <CCard data-testid="add-to-album">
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
            {sections && sections.length > 1 && (
              <select className="form-select form-select-sm mb-2" aria-label="Section"
                      value={sectionId}
                      onChange={(e) => { setSectionId(e.target.value); setStatus(null); }}>
                {sections.map((s) => (
                  <option key={s.id} value={s.id}>{s.name || `Section ${s.id}`}</option>
                ))}
              </select>
            )}
            <div className="d-flex align-items-center justify-content-between gap-2">
              <div style={{ fontSize: '0.72rem', minWidth: 0 }} className="text-truncate"
                   data-testid="add-to-album-status">
                {status && (status.ok ? (
                  <span style={{ color: '#2e7d32' }}>
                    ✓ {status.text} <Link to={albumRoute(album)}>{album.name}</Link>
                  </span>
                ) : (
                  <span className="text-danger">{status.text}</span>
                ))}
              </div>
              <CButton size="sm" color="primary" variant="outline" className="flex-shrink-0"
                       disabled={!album || !fileId || sections === null || adding}
                       onClick={add}>
                {adding ? <CSpinner size="sm" /> : 'Add'}
              </CButton>
            </div>
          </>
        )}
      </CCardBody>
    </CCard>
  );
};

export default AddToAlbumCard;
