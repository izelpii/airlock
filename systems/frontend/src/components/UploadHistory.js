import React, { useCallback, useEffect, useState } from 'react';
import {
  CBadge, CButton, CTable, CTableBody, CTableDataCell, CTableRow,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilReload } from '@coreui/icons';
import { uploadAPI } from '../services/api';
import { timeAgo } from './AlertsBell';
import { UPLOAD_STATUS } from './UploadPanel';

// ─── Recent uploads ───────────────────────────────────────────────────────────
// upload-spec.md section 10.5: the right-hand column, 340 px like Recent
// transfers. Paged at 20 - unlike Transfers, which renders every row, because
// uploads pile up faster than album transfers do.
//
//   catalogId
//   selectedId   the upload the panel shows
//   onSelect     (batch) => void
//   onResume     (batch) => void, for a paused upload
//   refreshKey   bump to reload
//   canUpload

export const HISTORY_WIDTH = 340;

const UploadHistory = ({ catalogId, selectedId, onSelect, onResume, refreshKey, canUpload, onLoaded }) => {
  const [rows, setRows] = useState(null);
  const [total, setTotal] = useState(0);
  const [perPage, setPerPage] = useState(20);
  const [page, setPage] = useState(1);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      const { data } = await uploadAPI.list(catalogId, page);
      setRows(data.uploads);
      setTotal(data.total);
      setPerPage(data.per_page || 20);
      setError(null);
      onLoaded?.(data.uploads);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not load the uploads.');
    }
  }, [catalogId, page, onLoaded]);

  useEffect(() => { load(); }, [load, refreshKey]);

  const pages = Math.max(1, Math.ceil(total / perPage));

  return (
    <div data-testid="upload-history">
      <div className="d-flex justify-content-between align-items-center mb-2">
        <h5 className="mb-0 fw-bold" style={{ color: '#212121' }}>Recent uploads</h5>
        <CButton color="secondary" variant="ghost" size="sm" onClick={load} title="Refresh">
          <CIcon icon={cilReload} />
        </CButton>
      </div>
      {error && <div className="small text-danger mb-2">{error}</div>}
      {rows && rows.length === 0 && <div className="text-muted small">Nothing uploaded yet.</div>}
      {rows && rows.length > 0 && (
        <CTable hover responsive className="mb-2 align-middle bg-white">
          <CTableBody>
            {rows.map((u) => {
              const meta = UPLOAD_STATUS[u.status] || { label: u.status, color: 'info' };
              return (
                <CTableRow key={u.id} data-testid="upload-history-row" style={{ cursor: 'pointer' }}
                           active={String(u.id) === String(selectedId)} onClick={() => onSelect?.(u)}>
                  <CTableDataCell style={{ maxWidth: 150 }}>
                    <div className="text-truncate" title={u.label || u.folder}>{u.label || u.folder}</div>
                    <CBadge color={meta.color} style={{ fontSize: '0.65rem' }}>{meta.label}</CBadge>
                  </CTableDataCell>
                  <CTableDataCell className="small text-end">
                    {(u.total_files || 0).toLocaleString()}
                    {u.imported_files != null && (
                      <div className="text-muted">{u.imported_files.toLocaleString()} new</div>
                    )}
                  </CTableDataCell>
                  <CTableDataCell className="small text-muted text-end">
                    {timeAgo(u.created_at)}
                    {u.status === 'paused' && canUpload && (
                      <div>
                        <CButton color="link" size="sm" className="p-0"
                                 onClick={(e) => { e.stopPropagation(); onResume?.(u); }}>Resume</CButton>
                      </div>
                    )}
                  </CTableDataCell>
                </CTableRow>
              );
            })}
          </CTableBody>
        </CTable>
      )}
      {pages > 1 && (
        <div className="d-flex justify-content-end align-items-center gap-2">
          <CButton size="sm" variant="outline" color="secondary" disabled={page <= 1}
                   onClick={() => setPage((p) => p - 1)}>‹</CButton>
          <span className="small text-muted">{page} / {pages}</span>
          <CButton size="sm" variant="outline" color="secondary" disabled={page >= pages}
                   onClick={() => setPage((p) => p + 1)}>›</CButton>
        </div>
      )}
    </div>
  );
};

export default UploadHistory;
