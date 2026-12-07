import React, { useState } from 'react';
import { CAlert, CButton, CCard, CCardBody, CCardHeader, CSpinner } from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilWarning } from '@coreui/icons';
import { photoAPI } from '../services/api';

// ─── "Date is wrong", for a selection ─────────────────────────────────────────
// A saved search's tool panel card: mark the selected photos' dates as wrong,
// or clear the mark, in one request (backend date_flags.py). Marking is a
// label, not a change to the photos, so there is no confirmation step - it is
// undone by the other button.

export const MAX_FILES = 10000;      // the server's DATE_FLAG_MAX

const DateFlagTool = ({ catalogId, selectedIds, invalidById, canEdit, onChanged }) => {
  const count = selectedIds.length;
  const marked = selectedIds.filter((id) => invalidById.get(id)).length;
  const [sending, setSending] = useState(null);       // 'mark' | 'clear' | null
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);

  const reason = !canEdit ? 'Marking dates needs editor access.'
    : count > MAX_FILES ? `At most ${MAX_FILES.toLocaleString()} at a time.`
    : null;

  const send = async (invalid) => {
    setSending(invalid ? 'mark' : 'clear');
    setError(null);
    setDone(null);
    try {
      const r = await photoAPI.setDateInvalid(catalogId, selectedIds, invalid);
      const n = r.data.changed;
      setDone(invalid
        ? `Marked ${n.toLocaleString()} as having a wrong date.`
        : `Cleared the mark on ${n.toLocaleString()}.`);
      onChanged?.(r.data.file_ids, invalid);
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save that.');
    } finally {
      setSending(null);
    }
  };

  return (
    <CCard data-testid="date-flag-tool">
      <CCardHeader className="d-flex align-items-center py-2">
        <CIcon icon={cilWarning} className="me-2" />
        <strong>Date is wrong</strong>
      </CCardHeader>
      <CCardBody className="py-2" style={{ fontSize: '0.8rem' }}>
        <div className="text-body-secondary mb-2">
          Mark photos whose date you know is wrong, so Search can find them later
          (Filters → Date is wrong). Changing a date clears its mark.
        </div>
        {count > 0 && (
          <div className="mb-2" data-testid="date-flag-count">
            {marked.toLocaleString()} of {count.toLocaleString()} selected already marked.
          </div>
        )}
        {reason && <div className="text-body-secondary mb-2">{reason}</div>}
        {error && <CAlert color="danger" className="py-1 px-2 mb-2">{error}</CAlert>}
        {done && <div className="text-success mb-2">{done}</div>}
        <div className="d-flex flex-column gap-1">
          <CButton size="sm" color="warning" disabled={Boolean(reason) || !count || marked === count || Boolean(sending)}
                   onClick={() => send(true)}>
            {sending === 'mark' && <CSpinner size="sm" className="me-1" />}
            {count ? `Mark ${count.toLocaleString()} as wrong` : 'Mark as wrong'}
          </CButton>
          <CButton size="sm" color="secondary" variant="outline"
                   disabled={Boolean(reason) || !marked || Boolean(sending)} onClick={() => send(false)}>
            {sending === 'clear' && <CSpinner size="sm" className="me-1" />}
            Clear the mark
          </CButton>
        </div>
      </CCardBody>
    </CCard>
  );
};

export default DateFlagTool;
