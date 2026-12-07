import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  CAlert, CBadge, CButton, CCard, CCardBody, CCardHeader, CProgress, CProgressBar,
  CTable, CTableBody, CTableDataCell, CTableHead, CTableHeaderCell, CTableRow,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilReload, cilX } from '@coreui/icons';
import { uploadAPI } from '../services/api';
import socketService from '../services/socket';
import { TRANSFER_ROW_HEIGHT } from './TransferPanel';
import { formatBytes, formatDuration, formatSpeed, pct } from '../utils/format';

// ─── One upload, live ─────────────────────────────────────────────────────────
// upload-spec.md section 10.4, drawn like TransferPanel in compact mode so the
// two pages read alike: an overall bar, a current-file bar, and a paged file
// table - then, once the upload is handed to "Import transfers", what the
// import did with it.
//
// This browser's own upload is drawn from the upload engine (`local`, from
// services/uploader.js), which knows the bytes actually leaving and the speed.
// Anyone else's - another tab, another person - comes from the server: its
// socket events, and a 3 s poll behind them, because the socket is
// polling-only and can lag.
//
//   catalogId, uploadId
//   local      the engine's summary of this upload, when this browser sends it
//   canUpload  editor or owner
//   onChanged  the upload reached a final state; the history refreshes
//   onResume   (batch) => void

// The authority is upload_batches.ACTIVE_STATUSES.
export const UPLOAD_ACTIVE_STATUSES = ['uploading', 'paused', 'unpacking', 'queued'];
export const PER_PAGE = 8;

export const UPLOAD_STATUS = {
  uploading: { label: 'Uploading', color: 'info' },
  paused: { label: 'Paused', color: 'warning' },
  unpacking: { label: 'Unpacking', color: 'info' },
  queued: { label: 'Importing', color: 'info' },
  imported: { label: 'Imported', color: 'success' },
  import_incomplete: { label: 'Partly imported', color: 'warning' },
  failed: { label: 'Failed', color: 'danger' },
  cancelled: { label: 'Cancelled', color: 'secondary' },
  abandoned: { label: 'Abandoned', color: 'secondary' },
};

const FILE_STATUS = {
  pending: { label: 'waiting', color: 'secondary' },
  uploading: { label: 'uploading', color: 'info' },
  received: { label: 'uploaded', color: 'success' },
  unpacking: { label: 'unpacking…', color: 'info' },
  unpacked: { label: 'unpacked', color: 'success' },
  kept: { label: 'kept as ZIP', color: 'success' },
  failed: { label: 'failed', color: 'danger' },
  cancelled: { label: 'cancelled', color: 'secondary' },
};

const fileLabel = (f) => {
  if (f.status === 'unpacked') {
    const n = f.unpacked_files || 0;
    return `unpacked · ${n.toLocaleString()} file${n === 1 ? '' : 's'}`
      + (f.left_out_files ? ` (${f.left_out_files} left out)` : '');
  }
  return (FILE_STATUS[f.status] || FILE_STATUS.pending).label;
};

const UploadPanel = ({ catalogId, uploadId, local, canUpload, onChanged, onResume }) => {
  const [batch, setBatch] = useState(null);
  const [files, setFiles] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [serverCurrent, setServerCurrent] = useState(null);
  const [unpacking, setUnpacking] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const statusRef = useRef('uploading');
  const pageRef = useRef(page);
  const changedRef = useRef(onChanged);
  changedRef.current = onChanged;
  pageRef.current = page;

  const loadBatch = useCallback(async () => {
    try {
      const { data } = await uploadAPI.get(catalogId, uploadId);
      const was = statusRef.current;
      statusRef.current = data.status;
      setBatch(data);
      if (UPLOAD_ACTIVE_STATUSES.includes(was) && !UPLOAD_ACTIVE_STATUSES.includes(data.status)) {
        changedRef.current?.(data);
      }
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not load this upload.');
    }
  }, [catalogId, uploadId]);

  const loadFiles = useCallback(async () => {
    try {
      const { data } = await uploadAPI.files(catalogId, uploadId, pageRef.current, PER_PAGE);
      setFiles(data.files);
      setTotal(data.total);
    } catch (_) { /* the batch load reports errors */ }
  }, [catalogId, uploadId]);

  useEffect(() => { setPage(1); setBatch(null); setFiles([]); setServerCurrent(null); setUnpacking(null); },
    [uploadId]);
  useEffect(() => { loadBatch(); }, [loadBatch]);
  useEffect(() => { loadFiles(); }, [loadFiles, page]);

  // Sockets: everything is broadcast, so filter on both ids.
  useEffect(() => {
    socketService.connect();
    const mine = (d) => String(d?.catalog_id) === String(catalogId)
      && String(d?.upload_id) === String(uploadId);
    const offProgress = socketService.onUploadProgress((d) => {
      if (!mine(d)) return;
      if (d.phase === 'unpacking' && d.zip) setUnpacking(d.zip);
      if (d.current) setServerCurrent(d.current);
      setBatch((b) => (b ? {
        ...b,
        status: d.status ?? b.status,
        received_files: d.received_files ?? b.received_files,
        received_bytes: d.received_bytes ?? b.received_bytes,
      } : b));
      if (d.status && d.status !== statusRef.current) loadBatch();
    });
    const offFile = socketService.onUploadFile((d) => {
      if (!mine(d)) return;
      setFiles((fs) => fs.map((f) => (f.id === d.file_id ? {
        ...f, status: d.status, error: d.error ?? f.error,
        received_bytes: d.received_bytes ?? f.received_bytes,
        unpacked_files: d.unpacked_files ?? f.unpacked_files,
        left_out_files: d.left_out_files ?? f.left_out_files,
      } : f)));
    });
    const offDone = socketService.onUploadDone((d) => {
      if (!mine(d)) return;
      loadBatch();
      loadFiles();
    });
    return () => { offProgress(); offFile(); offDone(); };
  }, [catalogId, uploadId, loadBatch, loadFiles]);

  // The poll behind the sockets, only while the upload can still move.
  useEffect(() => {
    const t = setInterval(() => {
      if (UPLOAD_ACTIVE_STATUSES.includes(statusRef.current)) { loadBatch(); loadFiles(); }
    }, 3000);
    return () => clearInterval(t);
  }, [loadBatch, loadFiles]);

  // When this browser finishes sending, read the server's state at once.
  const localStatus = local?.status;
  useEffect(() => {
    if (localStatus === 'sent' || localStatus === 'failed' || localStatus === 'cancelled') {
      loadBatch();
      loadFiles();
    }
  }, [localStatus, loadBatch, loadFiles]);

  if (!batch) {
    return error ? <CAlert color="danger">{error}</CAlert> : null;
  }

  const sendingHere = local && (local.status === 'uploading' || local.status === 'completing');
  const status = batch.status;
  const meta = UPLOAD_STATUS[status] || { label: status, color: 'secondary' };
  const sentBytes = sendingHere ? local.sentBytes : batch.received_bytes;
  const doneFiles = sendingHere ? local.doneFiles : batch.received_files;
  const overall = pct(sentBytes, batch.total_bytes);
  const cur = sendingHere ? (local.current[0] || null)
    : (status === 'uploading' && serverCurrent
      ? { name: serverCurrent.name, sent: serverCurrent.received_bytes, size: serverCurrent.size_bytes }
      : null);
  const curPct = cur ? pct(cur.sent, cur.size) : 0;
  const pages = Math.max(1, Math.ceil(total / PER_PAGE));
  const handedOver = ['queued', 'imported', 'import_incomplete'].includes(status);

  const act = async (fn) => {
    setBusy(true);
    setError(null);
    try { await fn(); await loadBatch(); await loadFiles(); } catch (e) {
      setError(e?.response?.data?.error || 'That did not work.');
    } finally { setBusy(false); }
  };

  const fileRow = (f) => {
    const l = sendingHere ? local.files[f.id] : null;
    const st = l?.status || f.status;
    const sent = l ? l.sent : f.received_bytes;
    return { ...f, status: st, sent, error: l?.error || f.error };
  };

  return (
    <CCard data-testid="upload-panel">
      <CCardHeader className="d-flex justify-content-between align-items-start">
        <div>
          <strong style={{ color: '#212121' }}>{batch.label || batch.folder}</strong>
          <div className="small text-muted">
            <CBadge color={meta.color} className="me-1">{meta.label}</CBadge>
            {batch.label && <span>{batch.folder}</span>}
          </div>
        </div>
        {canUpload && (
          <div className="d-flex gap-2">
            {['uploading', 'paused'].includes(status) && (
              <CButton color="danger" variant="outline" size="sm" disabled={busy}
                       onClick={() => act(() => uploadAPI.cancel(catalogId, uploadId))}>
                <CIcon icon={cilX} className="me-1" />Cancel
              </CButton>
            )}
            {status === 'paused' && !sendingHere && (
              <CButton color="primary" size="sm" disabled={busy} onClick={() => onResume?.(batch)}>
                <CIcon icon={cilReload} className="me-1" />Resume
              </CButton>
            )}
          </div>
        )}
      </CCardHeader>
      <CCardBody>
        {error && <CAlert color="danger">{error}</CAlert>}
        {batch.error_message && <CAlert color="danger">{batch.error_message}</CAlert>}
        {local?.error && <CAlert color="danger">{local.error}</CAlert>}

        {handedOver ? (
          <div className="mb-3" data-testid="upload-import-state">
            {status === 'queued' && (
              <div><strong>Waiting for the import</strong>
                <span className="text-muted small"> — “Import transfers” takes it next.{' '}
                  <Link to="/workflows?tab=executions">See the workflow runs</Link></span></div>
            )}
            {status !== 'queued' && (
              <div>
                <strong>Imported {(batch.imported_files || 0).toLocaleString()}</strong>
                {batch.duplicate_files > 0 && ` · ${batch.duplicate_files.toLocaleString()} already in the catalog`}
                {batch.import_failed_files > 0 && (
                  <span className="text-danger"> · {batch.import_failed_files.toLocaleString()} failed</span>
                )}
                <div className="small mt-1 d-flex gap-3">
                  <Link to="/photos">Open the photos</Link>
                  {batch.import_failed_files > 0 && <Link to="/workflows?tab=executions">See what failed</Link>}
                </div>
                {status === 'import_incomplete' && (
                  <div className="small text-muted mt-1">
                    The files that failed stay in transfers/ and are tried again on the next import.
                  </div>
                )}
              </div>
            )}
          </div>
        ) : (
          <div className="mb-3">
            <div className="d-flex justify-content-between small mb-1">
              <strong>Overall</strong>
              <span className="text-muted" data-testid="upload-overall">
                {doneFiles} of {batch.total_files} files · {formatBytes(sentBytes)} of {formatBytes(batch.total_bytes)}
                {sendingHere && local.speed ? ` · ${formatSpeed(local.speed)}` : ''}
                {sendingHere && local.secondsLeft ? ` · about ${formatDuration(local.secondsLeft)} left` : ''}
              </span>
            </div>
            <CProgress height={18} className="mb-3">
              <CProgressBar value={overall} color="success">{overall}%</CProgressBar>
            </CProgress>
            <div className="d-flex justify-content-between small mb-1">
              <strong>{status === 'unpacking' ? 'Unpacking' : 'Current file'}</strong>
              <span className="text-muted">
                {status === 'unpacking' && unpacking
                  ? `${unpacking.name} · ${unpacking.done_members} of ${unpacking.total_members} files`
                  : cur ? `${cur.name} · ${formatBytes(cur.sent)} of ${formatBytes(cur.size)}`
                    : (status === 'uploading' ? 'waiting…' : '—')}
              </span>
            </div>
            <CProgress height={18}>
              <CProgressBar value={status === 'unpacking' && unpacking
                ? pct(unpacking.done_members, unpacking.total_members) : curPct} color="info">
                {cur ? `${curPct}%` : ''}
              </CProgressBar>
            </CProgress>
            {status === 'paused' && !sendingHere && (
              <div className="small text-muted mt-2">
                Paused: this browser stopped sending. Resume and choose the same files to continue.
              </div>
            )}
          </div>
        )}

        <CCard>
          <CCardHeader className="d-flex justify-content-between align-items-center">
            <strong>Files</strong>
            {pages > 1 && (
              <div className="d-flex align-items-center gap-2">
                <CButton size="sm" variant="outline" color="secondary" disabled={page <= 1}
                         onClick={() => setPage((p) => p - 1)}>‹</CButton>
                <span className="small text-muted">{page} / {pages}</span>
                <CButton size="sm" variant="outline" color="secondary" disabled={page >= pages}
                         onClick={() => setPage((p) => p + 1)}>›</CButton>
              </div>
            )}
          </CCardHeader>
          <CCardBody className="p-0" style={{ minHeight: PER_PAGE * TRANSFER_ROW_HEIGHT }}>
            {files.length === 0 ? (
              <div className="p-3 text-muted small">No files in this upload.</div>
            ) : (
              <CTable hover responsive className="mb-0 align-middle">
                <CTableHead>
                  <CTableRow>
                    <CTableHeaderCell>File</CTableHeaderCell>
                    <CTableHeaderCell className="text-end">Size</CTableHeaderCell>
                    <CTableHeaderCell style={{ width: '30%' }}>Status</CTableHeaderCell>
                  </CTableRow>
                </CTableHead>
                <CTableBody>
                  {files.map(fileRow).map((f) => {
                    const m = FILE_STATUS[f.status] || FILE_STATUS.pending;
                    const p = pct(f.sent, f.size_bytes);
                    return (
                      <CTableRow key={f.id} data-testid="upload-file-row">
                        <CTableDataCell className="text-truncate" style={{ maxWidth: 340 }}
                                        title={f.original_path}>{f.original_path}</CTableDataCell>
                        <CTableDataCell className="text-end small text-muted">{formatBytes(f.size_bytes)}</CTableDataCell>
                        <CTableDataCell>
                          {f.status === 'uploading' ? (
                            <CProgress height={14}><CProgressBar value={p} color="info">{p}%</CProgressBar></CProgress>
                          ) : (
                            <>
                              <CBadge color={m.color}>{fileLabel(f)}</CBadge>
                              {f.error && <div className="small text-danger mt-1">{f.error}</div>}
                            </>
                          )}
                        </CTableDataCell>
                      </CTableRow>
                    );
                  })}
                </CTableBody>
              </CTable>
            )}
          </CCardBody>
        </CCard>
      </CCardBody>
    </CCard>
  );
};

export default UploadPanel;
