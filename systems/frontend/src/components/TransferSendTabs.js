import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  CAlert, CButton, CCard, CCardBody, CFormLabel, CFormSelect, CSpinner,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilDataTransferUp } from '@coreui/icons';
import { albumAPI, transferAPI } from '../services/api';
import { TRANSFER_ACTIVE_STATUSES } from './TransferPanel';
import MassTransferForm from './MassTransferForm';

// ─── The Transfers page's two sending tabs ────────────────────────────────────
// "Sending" and "Sending to multiple". They were the Transfer and Mass transfer
// buttons on each album card; the Transfers page has everything else about a
// transfer, so the start lives there too, and the album is the first thing
// each tab asks for.
//
// Whatever starts is shown in the page's live row (onShow), above the tabs,
// as a receive is - the answer appears on the page that was asked.
//
// The album cards' Transfer and Mass transfer buttons land here with the album
// already chosen (initialAlbumId); Transfer also starts the send (autoStart),
// exactly as choosing the album and pressing Start sending would.

// Choose initialAlbumId once the albums are known, if it is one of them, and
// call then(id) for it - once.
const useInitialAlbum = (albums, initialAlbumId, setAlbumId, then) => {
  const done = useRef(false);
  useEffect(() => {
    if (done.current || !albums || initialAlbumId == null) return;
    done.current = true;
    const album = albums.find((a) => String(a.id) === String(initialAlbumId));
    if (!album) return;
    setAlbumId(String(album.id));
    if (then) then(String(album.id));
  }, [albums, initialAlbumId, setAlbumId, then]);
};

// The catalog's albums, by name. Loaded once per tab that shows it.
const useAlbums = (catalogId) => {
  const [albums, setAlbums] = useState(null);         // null while loading
  useEffect(() => {
    let live = true;
    setAlbums(null);
    albumAPI.getAll(catalogId)
      .then(({ data }) => {
        if (live) {
          setAlbums((Array.isArray(data) ? data : [])
            .slice().sort((a, b) => (a.name || '').localeCompare(b.name || '')));
        }
      })
      .catch(() => { if (live) setAlbums([]); });
    return () => { live = false; };
  }, [catalogId]);
  return albums;
};

const AlbumPicker = ({ id, albums, value, onChange }) => {
  if (albums === null) return <CSpinner size="sm" />;
  if (albums.length === 0) {
    return (
      <div className="text-muted small">
        No albums yet. <Link to="/albums">Make one</Link> to send it.
      </div>
    );
  }
  return (
    <div className="mb-3">
      <CFormLabel htmlFor={id}>Album</CFormLabel>
      <CFormSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}
                   style={{ maxWidth: 420 }}>
        <option value="">Choose an album…</option>
        {albums.map((a) => (
          <option key={a.id} value={a.id}>{a.name || `Album ${a.id}`}</option>
        ))}
      </CFormSelect>
    </div>
  );
};

const missingNote = (missing) => (missing?.length
  ? `${missing.length} original file(s) are missing on disk and will be reported `
    + `as failed: ${missing.slice(0, 3).join(', ')}${missing.length > 3 ? '…' : ''}`
  : null);

// ─── Sending: one album to one other machine ─────────────────────────────────
// Never disabled for want of content: whether an album has transferable
// originals (a sha256 and the file on disk, for every photo) is the endpoint's
// test, so its 400 is reported rather than guessed at (transfer-spec.md 3.2).
export const SendAlbumTab = ({
  catalogId, transfers, onShow, onChanged, initialAlbumId, autoStart = false,
}) => {
  const albums = useAlbums(catalogId);
  const [albumId, setAlbumId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  // The running send of this album, so the tab shows it rather than starting
  // a duplicate the backend refuses (409). Group members do not count: a group
  // and a single send never collide (album-mass-transfer-spec.md 3.8).
  const runningFor = (id) => id && transfers.find(
    (t) => t.direction === 'send' && String(t.album_id) === String(id) && !t.batch_id
           && TRANSFER_ACTIVE_STATUSES.includes(t.status));
  const running = runningFor(albumId);

  const start = async (id = albumId) => {
    const already = runningFor(id);
    if (already) { onShow({ kind: 'transfer', id: already.id }); return; }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await transferAPI.start(catalogId, Number(id));
      // Named up front rather than discovered as failures one by one halfway
      // through a multi-gigabyte transfer.
      setNotice(missingNote(r.data?.missing_files));
      await onChanged();
      onShow({ kind: 'transfer', id: r.data.transfer_id });
    } catch (e) {
      // Already running - the list here can be a few seconds stale.
      if (e?.response?.status === 409 && e.response.data?.transfer_id) {
        await onChanged();
        onShow({ kind: 'transfer', id: e.response.data.transfer_id });
        return;
      }
      setError(e?.response?.data?.error || 'Could not start the transfer.');
    } finally {
      setBusy(false);
    }
  };

  useInitialAlbum(albums, initialAlbumId, setAlbumId, autoStart ? start : null);

  return (
    <CCard style={{ maxWidth: 620 }}>
      <CCardBody>
        {error && <CAlert color="danger">{error}</CAlert>}
        {notice && <CAlert color="warning">{notice}</CAlert>}
        <AlbumPicker id="send-album" albums={albums} value={albumId}
                     onChange={(v) => { setAlbumId(v); setError(null); setNotice(null); }} />
        {albums?.length > 0 && (
          <>
            <div className="small text-muted mb-3">
              Sends the album&apos;s original files to one other Airlock. A code
              appears above; whoever receives enters it in their Transfers ▸
              Receiving.
            </div>
            <CButton color="primary" disabled={!albumId || busy} onClick={() => start()}>
              {busy ? <CSpinner size="sm" /> : (
                <>
                  <CIcon icon={cilDataTransferUp} className="me-1" />
                  {running ? 'Show the running transfer' : 'Start sending'}
                </>
              )}
            </CButton>
          </>
        )}
      </CCardBody>
    </CCard>
  );
};

// ─── Sending to multiple: one album, a code per person ───────────────────────
// An album has at most one open group, so once it has one the tab offers that
// group rather than a form for a second (album-mass-transfer-spec.md 3.8).
export const SendToManyTab = ({ catalogId, batches, onShow, initialAlbumId }) => {
  const albums = useAlbums(catalogId);
  const [albumId, setAlbumId] = useState('');
  useInitialAlbum(albums, initialAlbumId, setAlbumId, null);
  const [notice, setNotice] = useState(null);
  const album = albums?.find((a) => String(a.id) === String(albumId)) || null;
  const group = album && batches.find((b) => b.album_id === album.id && b.is_open);

  return (
    <CCard style={{ maxWidth: 720 }}>
      <CCardBody>
        {notice && <CAlert color="warning">{notice}</CAlert>}
        <AlbumPicker id="many-album" albums={albums} value={albumId}
                     onChange={(v) => { setAlbumId(v); setNotice(null); }} />
        {album && (group ? (
          <div className="d-flex align-items-center gap-3">
            <span className="small text-muted">
              &ldquo;{album.name}&rdquo; already has a group of codes.
            </span>
            <CButton size="sm" color="primary" variant="outline"
                     onClick={() => onShow({ kind: 'batch', id: group.id })}>
              Show the group
            </CButton>
          </div>
        ) : (
          <MassTransferForm album={album} catalogId={catalogId}
            onCreated={(batchId, missing) => {
              setNotice(missingNote(missing));
              onShow({ kind: 'batch', id: batchId });
            }} />
        ))}
      </CCardBody>
    </CCard>
  );
};
