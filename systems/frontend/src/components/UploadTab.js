import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { CAlert, CCol, CRow } from '@coreui/react';
import { uploadAPI } from '../services/api';
import uploader from '../services/uploader';
import UploadDropZone from './UploadDropZone';
import UploadPanel, { UPLOAD_ACTIVE_STATUSES } from './UploadPanel';
import UploadHistory, { HISTORY_WIDTH } from './UploadHistory';

// ─── Catalog ▸ Upload ─────────────────────────────────────────────────────────
// documentation/specs/upload-spec.md section 10. Laid out like the Transfers
// page: on the left, the drop zone and the upload that is running; on the
// right, the history. An upload is built in cache/Uploads/, moved into
// transfers/ in one step when complete, and imported by "Import transfers" -
// nothing to set up.
//
// Which upload the panel shows is the Transfers page's rule: the one the user
// clicked while it exists, otherwise the newest active one.

const UploadTab = ({ catalogId, canUpload }) => {
  const [config, setConfig] = useState(null);
  const [snap, setSnap] = useState(() => uploader.snapshot());
  const [shownId, setShownId] = useState(null);
  const [rows, setRows] = useState([]);
  const [refreshKey, setRefreshKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [resumeFor, setResumeFor] = useState(null);

  useEffect(() => {
    uploadAPI.config(catalogId).then((r) => setConfig(r.data))
      .catch(() => setError('Could not load what can be uploaded.'));
  }, [catalogId]);

  useEffect(() => uploader.subscribe(setSnap), []);

  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);
  const onLoaded = useCallback((list) => setRows(list), []);

  // This browser's uploads to this catalog, by id.
  const local = useMemo(() => new Map(snap.batches
    .filter((b) => String(b.catalogId) === String(catalogId))
    .map((b) => [String(b.uploadId), b])), [snap, catalogId]);

  const activeId = useMemo(() => {
    const localActive = [...local.values()].find((b) => b.status === 'uploading' || b.status === 'completing');
    if (localActive) return localActive.uploadId;
    const row = rows.find((r) => UPLOAD_ACTIVE_STATUSES.includes(r.status));
    return row ? row.id : null;
  }, [local, rows]);
  const panelId = shownId ?? activeId;

  const start = async (staged) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (resumeFor) {
        const r = await uploader.resume(catalogId, resumeFor.id, staged.files, config?.chunk_size);
        if (!r.matched) {
          setError('None of those files belong to this upload.');
          return;
        }
        const notes = [];
        if (r.ignored) notes.push(`${r.ignored} of the files you chose are not part of this upload`);
        if (r.missing.length) notes.push(`${r.missing.length} file(s) it waits for were not chosen`);
        if (notes.length) setNotice(`${notes.join('; ')}.`);
        setShownId(resumeFor.id);
        setResumeFor(null);
      } else {
        const data = await uploader.start(catalogId, staged);
        if (data.refused?.length) {
          setNotice(`${data.refused.length} file(s) were not accepted by the server: `
            + `${data.refused.slice(0, 3).map((r) => `${r.path} (${r.reason})`).join(', ')}`
            + `${data.refused.length > 3 ? '…' : ''}`);
        }
        if (data.disk?.severity === 'warning') {
          setNotice((n) => [n, 'The catalog\'s disk is nearly full.'].filter(Boolean).join(' '));
        }
        setShownId(data.upload_id);
      }
      refresh();
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not start the upload.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <CRow className="g-4 align-items-start" data-testid="upload-tab">
      <CCol xs={12} xl style={{ minWidth: 0 }}>
        {error && <CAlert color="danger" dismissible onClose={() => setError(null)}>{error}</CAlert>}
        {notice && <CAlert color="warning" dismissible onClose={() => setNotice(null)}>{notice}</CAlert>}
        {canUpload ? (
          <UploadDropZone config={config} onStart={start} busy={busy}
                          resumeFor={resumeFor} onCancelResume={() => setResumeFor(null)} />
        ) : (
          <div className="text-muted small mb-3">Uploading needs editor access.</div>
        )}
        {panelId ? (
          <UploadPanel key={panelId} catalogId={catalogId} uploadId={panelId}
                       local={local.get(String(panelId))} canUpload={canUpload}
                       onChanged={refresh} onResume={setResumeFor} />
        ) : (
          <div className="text-muted" style={{ fontSize: '0.9rem' }}>
            Nothing is uploading. Uploads are imported by the catalog&apos;s “Import transfers”
            workflow and kept in transfers/consumed/. A photo with no date of its own, in its
            file, file name or folder, is dated by the day it was uploaded.
          </div>
        )}
      </CCol>
      <CCol xs={12} xl="auto" style={{ width: HISTORY_WIDTH }}>
        <UploadHistory catalogId={catalogId} selectedId={panelId} canUpload={canUpload}
                       onSelect={(u) => setShownId(u.id)} onResume={setResumeFor}
                       refreshKey={refreshKey} onLoaded={onLoaded} />
      </CCol>
    </CRow>
  );
};

export default UploadTab;
