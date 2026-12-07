import React, { useCallback, useEffect, useState } from 'react';
import {
  CCard, CCardBody, CButton, CAlert, CSpinner, CFormInput,
  CTable, CTableHead, CTableRow, CTableHeaderCell, CTableBody, CTableDataCell,
} from '@coreui/react';
import { catalogTransferAPI } from '../services/api';

// ─── Moved to other catalogs ──────────────────────────────────────────────────
// What a catalog transfer moved OUT of this catalog (catalog-transfer-spec.md
// sections 5.3 and 10.4). The photos are gone from here; these rows are the
// record of where each went, and what keeps an import from bringing it back.
// Forget takes one off the list, and the next import may take it again.

const PER_PAGE = 50;

function formatWhen(value) {
  if (!value) return '—';
  const d = new Date(`${value.replace(' ', 'T')}Z`);
  return isNaN(d.getTime()) ? value : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

const MovedAssets = ({ catalogId }) => {
  const [rows, setRows] = useState([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await catalogTransferAPI.moved(catalogId, q, offset, PER_PAGE);
      setRows(r.data?.moved || []);
      setTotal(r.data?.total || 0);
      setError(null);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not load the moved files.');
    } finally {
      setLoading(false);
    }
  }, [catalogId, q, offset]);

  useEffect(() => { load(); }, [load]);

  const forget = async (row) => {
    if (!window.confirm(`Forget that ${row.file_name} was moved to ${row.target_catalog_name}? `
      + 'The next import that finds it will bring it back into this catalog.')) return;
    try {
      await catalogTransferAPI.forgetMoved(catalogId, row.id);
      await load();
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not forget it.');
    }
  };

  if (!total && !q && !loading) return null;

  return (
    <div className="mt-4">
      <div className="d-flex justify-content-between align-items-center mb-2">
        <h5 className="fw-bold mb-0" style={{ color: '#212121' }}>Moved to other catalogs</h5>
        <CFormInput size="sm" style={{ maxWidth: 240 }} placeholder="Search file names"
                    value={q} onChange={(e) => { setOffset(0); setQ(e.target.value); }} />
      </div>
      {error && <CAlert color="danger">{error}</CAlert>}
      <CCard>
        <CCardBody className="p-0">
          {loading && !rows.length ? (
            <div className="text-center py-4"><CSpinner size="sm" /></div>
          ) : (
            <CTable hover responsive className="mb-0" style={{ fontSize: '0.85rem' }}>
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell>File</CTableHeaderCell>
                  <CTableHeaderCell>Moved to</CTableHeaderCell>
                  <CTableHeaderCell>Album</CTableHeaderCell>
                  <CTableHeaderCell>When</CTableHeaderCell>
                  <CTableHeaderCell />
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {rows.map((r) => (
                  <CTableRow key={r.id}>
                    <CTableDataCell style={{ wordBreak: 'break-all' }}>{r.file_name}</CTableDataCell>
                    <CTableDataCell>{r.target_catalog_name}</CTableDataCell>
                    <CTableDataCell>{r.album_name || '—'}</CTableDataCell>
                    <CTableDataCell style={{ whiteSpace: 'nowrap' }}>{formatWhen(r.moved_at)}</CTableDataCell>
                    <CTableDataCell className="text-end">
                      <CButton size="sm" color="secondary" variant="outline"
                               title="Let an import bring it back into this catalog"
                               onClick={() => forget(r)}>
                        Forget
                      </CButton>
                    </CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          )}
        </CCardBody>
      </CCard>
      {total > PER_PAGE && (
        <div className="d-flex justify-content-end align-items-center gap-2 mt-2 small">
          <CButton size="sm" variant="ghost" disabled={offset === 0}
                   onClick={() => setOffset(Math.max(0, offset - PER_PAGE))}>Previous</CButton>
          <span>{offset + 1}–{Math.min(offset + PER_PAGE, total)} of {total}</span>
          <CButton size="sm" variant="ghost" disabled={offset + PER_PAGE >= total}
                   onClick={() => setOffset(offset + PER_PAGE)}>Next</CButton>
        </div>
      )}
    </div>
  );
};

export default MovedAssets;
