import React, { useCallback, useEffect, useState } from 'react';
import {
  CCard, CCardBody, CBadge, CButton, CTable, CTableHead, CTableRow, CTableHeaderCell,
  CTableBody, CTableDataCell,
} from '@coreui/react';
import { catalogTransferAPI } from '../services/api';
import socketService from '../services/socket';
import CatalogTransferPanel, {
  CATALOG_TRANSFER_WORKING, STATUS_LABEL,
} from './CatalogTransferPanel';

// ─── Transfers between catalogs ───────────────────────────────────────────────
// The "Between catalogs" part of Albums > Transfers (catalog-transfer-spec.md
// section 10.4): every transfer this catalog sent or received, newest first,
// and the one picked - or the one running - drawn above the list.

const STATUS_COLOR = {
  done: 'success', done_with_problems: 'warning', failed: 'danger', cancelled: 'secondary',
};

const CatalogTransferHistory = ({ catalogId, initialId }) => {
  const [rows, setRows] = useState([]);
  const [picked, setPicked] = useState(initialId || null);

  const load = useCallback(async () => {
    try {
      const r = await catalogTransferAPI.list(catalogId);
      setRows(r.data?.transfers || []);
    } catch {
      // Keep what was last known.
    }
  }, [catalogId]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    socketService.connect();
    const off = socketService.onCatalogTransferDone(() => load());
    return off;
  }, [load]);

  const running = rows.find((t) => CATALOG_TRANSFER_WORKING.includes(t.status));
  const shown = picked || running?.id || null;

  return (
    <>
      {shown && (
        <CatalogTransferPanel key={shown} catalogId={catalogId} transferId={shown}
                              onChanged={load} />
      )}
      <CCard>
        <CCardBody className="p-0">
          {rows.length === 0 ? (
            <div className="p-3 small text-muted">
              Nothing yet. Send an album with Send to catalog on its card.
            </div>
          ) : (
            <CTable hover responsive className="mb-0 align-middle">
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell>Album</CTableHeaderCell>
                  <CTableHeaderCell>Files</CTableHeaderCell>
                  <CTableHeaderCell />
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {rows.map((t) => (
                  <CTableRow key={t.id} active={t.id === shown}>
                    <CTableDataCell>
                      {t.restricted ? (
                        <div className="small text-muted">
                          to or from a catalog you do not own
                        </div>
                      ) : (
                        <>
                          <div className="text-truncate" style={{ maxWidth: 200 }}>{t.album_name}</div>
                          <div className="small text-muted">
                            {t.mode === 'move' ? 'moved' : 'copied'}
                            {t.source_catalog_id === catalogId
                              ? ` to ${t.target_catalog_name}` : ` from ${t.source_catalog_name}`}
                            {' · '}
                            <CBadge color={STATUS_COLOR[t.status] || 'info'}
                                    style={{ fontSize: '0.65rem' }}>
                              {STATUS_LABEL[t.status] || t.status}
                            </CBadge>
                          </div>
                        </>
                      )}
                    </CTableDataCell>
                    <CTableDataCell className="small text-nowrap">
                      {t.restricted ? '—' : `${t.verified_files} / ${t.total_files}`}
                    </CTableDataCell>
                    <CTableDataCell className="text-end">
                      {!t.restricted && (
                        <CButton size="sm" variant="ghost" color="primary"
                                 onClick={() => setPicked(t.id)}>
                          Open
                        </CButton>
                      )}
                    </CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          )}
        </CCardBody>
      </CCard>
    </>
  );
};

export default CatalogTransferHistory;
