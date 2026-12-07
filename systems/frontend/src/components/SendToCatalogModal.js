import React, { useEffect, useState } from 'react';
import {
  CModal, CModalHeader, CModalTitle, CModalBody, CModalFooter, CButton, CAlert,
  CSpinner, CFormSelect, CFormLabel, CFormCheck, CFormInput,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilSwapHorizontal } from '@coreui/icons';
import { catalogTransferAPI } from '../services/api';
import { formatBytes } from '../utils/format';

// ─── Send an album to another catalog ─────────────────────────────────────────
// documentation/specs/catalog-transfer-spec.md section 10.1. Pick the catalog
// and Copy or Move; the preview below is the server's own plan, refreshed on
// every change, so what the dialog promises is what the transfer will do. A
// move is confirmed by typing the album's name: it deletes the originals from
// this catalog once the other one holds a verified copy.

const SendToCatalogModal = ({ visible, album, catalogId, catalogName, onClose, onStarted }) => {
  const [targets, setTargets] = useState(null);
  const [targetId, setTargetId] = useState('');
  const [mode, setMode] = useState('copy');
  const [confirmPublished, setConfirmPublished] = useState(false);
  const [typed, setTyped] = useState('');
  const [preview, setPreview] = useState(null);
  const [refusal, setRefusal] = useState(null);
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!visible) return;
    setTargetId('');
    setMode('copy');
    setConfirmPublished(false);
    setTyped('');
    setPreview(null);
    setRefusal(null);
    setError(null);
    setTargets(null);
    catalogTransferAPI.targets(catalogId)
      .then((r) => {
        setTargets(r.data || []);
        if (r.data?.length === 1) setTargetId(String(r.data[0].id));
      })
      .catch(() => setTargets([]));
  }, [visible, catalogId, album?.id]);

  useEffect(() => {
    if (!visible || !targetId || !album) return undefined;
    let live = true;
    setLoading(true);
    setRefusal(null);
    catalogTransferAPI.preview(catalogId, album.id, Number(targetId), mode, confirmPublished)
      .then((r) => { if (live) setPreview(r.data); })
      .catch((e) => {
        if (!live) return;
        setPreview(null);
        setRefusal(e?.response?.data || { error: 'Could not plan this transfer.' });
      })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [visible, targetId, mode, confirmPublished, catalogId, album]);

  const target = (targets || []).find((t) => String(t.id) === targetId);
  const needsName = mode === 'move';
  const nameOk = !needsName || typed.trim() === (album?.name || '').trim();
  const canSend = preview && !refusal && nameOk && !sending && !loading;

  const send = async () => {
    setSending(true);
    setError(null);
    try {
      const r = await catalogTransferAPI.send(catalogId, album.id, Number(targetId), mode,
        confirmPublished);
      onStarted(r.data);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not start the transfer.');
    } finally {
      setSending(false);
    }
  };

  const publishedWarning = refusal?.code === 'in_published_albums';

  return (
    <CModal visible={visible} onClose={onClose} size="lg">
      <CModalHeader>
        <CModalTitle>
          <CIcon icon={cilSwapHorizontal} className="me-2" />
          Send “{album?.name}” to another catalog
        </CModalTitle>
      </CModalHeader>
      <CModalBody>
        {targets === null ? (
          <div className="text-center"><CSpinner size="sm" /></div>
        ) : targets.length === 0 ? (
          <CAlert color="info">
            You need to own another catalog to send this album to. Albums can only be
            sent between catalogs you own.
          </CAlert>
        ) : (
          <>
            <div className="mb-3">
              <CFormLabel htmlFor="ct-target">To catalog</CFormLabel>
              <CFormSelect id="ct-target" value={targetId}
                           onChange={(e) => setTargetId(e.target.value)}>
                <option value="">Choose a catalog…</option>
                {targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </CFormSelect>
            </div>

            <div className="mb-3">
              <CFormCheck type="radio" name="ct-mode" id="ct-copy" label="Copy"
                          checked={mode === 'copy'} onChange={() => setMode('copy')} />
              <CFormCheck type="radio" name="ct-mode" id="ct-move" label="Move"
                          checked={mode === 'move'} onChange={() => setMode('move')} />
              {mode === 'move' && (
                <CAlert color="warning" className="mt-2 mb-0 small">
                  The originals will be deleted from <strong>{catalogName}</strong> once
                  {' '}<strong>{target?.name || 'the other catalog'}</strong> holds a verified
                  copy. This cannot be undone from {catalogName}. The album itself is deleted
                  here once it is empty, and recreated there.
                </CAlert>
              )}
            </div>

            {loading && <div className="small text-muted"><CSpinner size="sm" /> Planning…</div>}

            {refusal && (
              <CAlert color={publishedWarning ? 'warning' : 'danger'} className="small">
                {refusal.error}
                {publishedWarning && (
                  <CFormCheck className="mt-2" id="ct-confirm-published"
                              label="Move them anyway, out of those albums too"
                              checked={confirmPublished}
                              onChange={(e) => setConfirmPublished(e.target.checked)} />
                )}
              </CAlert>
            )}

            {preview && !loading && (
              <ul className="small mb-3" aria-label="What will happen">
                <li>
                  {preview.listed_photos} photo(s) and video(s)
                  {preview.total_files !== preview.listed_photos
                    && ` — ${preview.total_files} files with RAW and Live Photo partners`},
                  {' '}{formatBytes(preview.total_bytes)}
                </li>
                {preview.already_in_target > 0 && (
                  <li>{preview.already_in_target} already in {target?.name}: not sent again
                    {mode === 'move' ? ', removed from here' : ''}</li>
                )}
                {preview.restore_in_target > 0 && (
                  <li>{preview.restore_in_target} removed in {target?.name}: will be restored there</li>
                )}
                {preview.send_again > 0 && (
                  <li>{preview.send_again} removed in {target?.name} and missing from its disk:
                    will be sent again</li>
                )}
                {preview.damaged > 0 && (
                  <li className="text-danger">{preview.damaged} original(s) missing or damaged:
                    will not be sent, and will be kept here</li>
                )}
                <li>
                  Space needed in {target?.name}: {formatBytes(preview.disk?.need || 0)}
                  {preview.copied_bytes === 0 && preview.linked_bytes > 0 && ' (same disk)'}
                </li>
                {preview.warnings?.map((w) => (
                  <li key={w.code} className="text-warning">
                    Also in published albums: {(w.albums || []).map((a) => a.name).join(', ')}
                  </li>
                ))}
              </ul>
            )}

            {needsName && preview && (
              <div className="mb-2">
                <CFormLabel htmlFor="ct-name" className="small">
                  Type the album’s name to move it
                </CFormLabel>
                <CFormInput id="ct-name" value={typed} placeholder={album?.name}
                            onChange={(e) => setTyped(e.target.value)} />
              </div>
            )}
          </>
        )}
        {error && <CAlert color="danger" className="small mt-2">{error}</CAlert>}
      </CModalBody>
      <CModalFooter>
        <CButton color="secondary" variant="outline" onClick={onClose}>Close</CButton>
        <CButton color={mode === 'move' ? 'danger' : 'primary'} disabled={!canSend}
                 onClick={send}>
          {sending ? <CSpinner size="sm" /> : (mode === 'move' ? 'Move' : 'Copy')}
        </CButton>
      </CModalFooter>
    </CModal>
  );
};

export default SendToCatalogModal;
