import React, { useCallback, useEffect, useState } from 'react';
import {
  CCard, CCardBody, CButton, CAlert, CBadge, CProgress, CSpinner,
} from '@coreui/react';
import { catalogTransferAPI } from '../services/api';
import socketService from '../services/socket';
import { formatBytes } from '../utils/format';

// ─── One transfer between two catalogs ────────────────────────────────────────
// documentation/specs/catalog-transfer-spec.md section 10.2. One line per
// phase, the counts, and the files that need a look (damaged, failed, busy, or
// left on disk). Driven by the socket, with a 3 s poll behind it while the
// transfer is working: a missed event must not freeze the panel.

export const CATALOG_TRANSFER_WORKING = ['planning', 'staging', 'published',
  'import_incomplete', 'applying', 'verifying', 'cleaning'];

const STATUS_COLOR = {
  done: 'success', done_with_problems: 'warning', failed: 'danger', cancelled: 'secondary',
};

export const STATUS_LABEL = {
  planning: 'Planning', staging: 'Staging', published: 'Waiting for the import',
  import_incomplete: 'Import incomplete', applying: 'Applying', verifying: 'Verifying',
  cleaning: 'Cleaning the source', done: 'Done', done_with_problems: 'Done, with problems',
  failed: 'Failed', cancelled: 'Cancelled',
};

// The phases in order, for the step list. Cleaning only for a move.
const PHASES = [
  ['planning', 'Plan'], ['staging', 'Stage'], ['published', 'Import'],
  ['applying', 'Apply'], ['verifying', 'Verify'], ['cleaning', 'Clean'],
];

export const phaseIndex = (status) => {
  if (status === 'import_incomplete') return 2;
  const i = PHASES.findIndex(([s]) => s === status);
  return i === -1 ? PHASES.length : i;
};

const STATE_LABEL = {
  damaged: 'damaged — kept here', failed: 'not moved', skipped_busy: 'kept — catalog busy',
};

const CatalogTransferPanel = ({ catalogId, transferId, onChanged }) => {
  const [t, setT] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await catalogTransferAPI.get(catalogId, transferId);
      setT(r.data);
      setError(null);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not read this transfer.');
    }
  }, [catalogId, transferId]);

  useEffect(() => { setT(null); load(); }, [load]);

  const working = t && CATALOG_TRANSFER_WORKING.includes(t.status);

  useEffect(() => {
    socketService.connect();
    const mine = (d) => d.transfer_id === transferId;
    const offP = socketService.onCatalogTransferProgress((d) => {
      if (mine(d)) setT((prev) => (prev ? { ...prev, ...d } : prev));
    });
    const offD = socketService.onCatalogTransferDone((d) => {
      if (mine(d)) { load(); if (onChanged) onChanged(); }
    });
    return () => { offP(); offD(); };
  }, [transferId, load, onChanged]);

  useEffect(() => {
    if (!working) return undefined;
    const id = setInterval(load, 3000);
    return () => clearInterval(id);
  }, [working, load]);

  const act = async (fn, fallback) => {
    setBusy(true);
    try {
      await fn();
      await load();
      if (onChanged) onChanged();
    } catch (e) {
      setError(e?.response?.data?.error || fallback);
    } finally {
      setBusy(false);
    }
  };

  if (error && !t) return <CAlert color="danger">{error}</CAlert>;
  if (!t) return <div className="text-center p-3"><CSpinner size="sm" /></div>;
  if (t.restricted) {
    return (
      <CAlert color="secondary">
        A transfer to or from a catalog you do not own. Only its owners can see it.
      </CAlert>
    );
  }

  const isMove = t.mode === 'move';
  const phases = isMove ? PHASES : PHASES.slice(0, 5);
  const at = phaseIndex(t.status);
  const finished = !working;
  const total = t.total_files || 0;
  const verified = t.verified_files || 0;
  const progress = (() => {
    if (t.status === 'staging') return total ? (t.staged_files || 0) / total : 0;
    if (t.status === 'cleaning') return verified ? (t.cleaned_files || 0) / verified : 0;
    if (finished) return 1;
    return null;
  })();

  return (
    <CCard className="mb-3">
      <CCardBody>
        <div className="d-flex justify-content-between align-items-start mb-2">
          <div>
            <div className="fw-bold">{t.album_name}</div>
            <div className="small text-muted">
              {isMove ? 'Move' : 'Copy'} from <strong>{t.source_catalog_name}</strong>
              {' '}to <strong>{t.target_catalog_name}</strong>
            </div>
          </div>
          <CBadge color={STATUS_COLOR[t.status] || 'info'}>
            {STATUS_LABEL[t.status] || t.status}
          </CBadge>
        </div>

        <ol className="d-flex flex-wrap gap-3 list-unstyled small mb-2" aria-label="Phases">
          {phases.map(([key, label], i) => (
            <li key={key}
                style={{ color: i < at || finished ? '#198754' : (i === at ? '#0d6efd' : '#adb5bd'),
                         fontWeight: i === at && !finished ? 600 : 400 }}>
              {i < at || (finished && t.status.startsWith('done')) ? '✓ ' : ''}{label}
            </li>
          ))}
        </ol>

        {progress !== null && (
          <CProgress value={Math.round(progress * 100)} className="mb-2" height={8}
                     color={STATUS_COLOR[t.status] || 'primary'} />
        )}
        {t.phase_detail && <div className="small text-muted mb-2">{t.phase_detail}</div>}
        {t.error && <CAlert color="danger" className="py-2 small">{t.error}</CAlert>}
        {error && <CAlert color="danger" className="py-2 small">{error}</CAlert>}

        <div className="small d-flex flex-wrap gap-3 mb-2">
          <span>{total} file(s), {formatBytes(t.total_bytes || 0)}</span>
          {t.staged_files > 0 && (
            <span>staged {t.staged_files}{t.linked_files ? ` (${t.linked_files} linked)` : ''}</span>
          )}
          {t.already_in_target > 0 && <span>{t.already_in_target} already there</span>}
          {t.restored_in_target > 0 && <span>{t.restored_in_target} restored there</span>}
          {verified > 0 && <span>{verified} verified</span>}
          {isMove && t.cleaned_files > 0 && <span>{t.cleaned_files} removed from the source</span>}
          {t.damaged_files > 0 && <span className="text-danger">{t.damaged_files} damaged</span>}
          {t.failed_files > 0 && <span className="text-danger">{t.failed_files} not moved</span>}
        </div>

        {t.problems?.length > 0 && (
          <div className="small mb-2" style={{ maxHeight: 160, overflowY: 'auto' }}>
            {t.problems.map((p) => (
              <div key={p.id} className="text-truncate" title={p.error || ''}>
                <span className="text-muted">{STATE_LABEL[p.state] || p.state || 'left on disk'}:</span>
                {' '}{p.file_name}{p.error ? ` — ${p.error}` : ''}
                {p.leftover_paths ? ' (some files could not be deleted)' : ''}
              </div>
            ))}
          </div>
        )}

        <div className="d-flex gap-2">
          {t.can_cancel && (
            <CButton size="sm" color="secondary" variant="outline" disabled={busy}
                     onClick={() => act(() => catalogTransferAPI.cancel(catalogId, t.id),
                                        'Could not cancel it.')}>
              Cancel
            </CButton>
          )}
          {t.can_stop_before_clean && (
            <CButton size="sm" color="warning" variant="outline" disabled={busy}
                     title="The photos stay in both catalogs"
                     onClick={() => act(() => catalogTransferAPI.cancel(catalogId, t.id),
                                        'Could not stop it.')}>
              Stop before cleaning
            </CButton>
          )}
          {t.status === 'done_with_problems' && (
            <CButton size="sm" color="primary" variant="outline" disabled={busy}
                     title="Delete leftover files again, and clean files skipped while busy"
                     onClick={() => act(() => catalogTransferAPI.retry(catalogId, t.id),
                                        'Could not retry.')}>
              Retry
            </CButton>
          )}
        </div>
      </CCardBody>
    </CCard>
  );
};

export default CatalogTransferPanel;
