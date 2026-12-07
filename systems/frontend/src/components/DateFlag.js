import React, { useState } from 'react';
import { CBadge, CFormSwitch, CSpinner } from '@coreui/react';
import { photoAPI } from '../services/api';
import { useCatalog } from '../context/CatalogContext';

// ─── "This date is wrong" ─────────────────────────────────────────────────────
// The bottom of the Date card on Photos and Videos. A person marks a date they
// know is false, so it can be found (Search: "Date is wrong"), gathered into a
// saved search or album, and corrected later. Saving a new date clears the mark
// on the server; so does this switch. See backend/date_flags.py.

// Where a date came from (file_contents.master_datetime_source), in words.
export const SOURCE_LABEL = {
  exif: 'from the camera (EXIF)',
  directory: 'from the folder name',
  filename: 'from the file name',
  filesystem: "guessed from the file's timestamp",
  system: 'the day it was imported',
  manual: 'set by hand',
};

export const describeSource = (source) => SOURCE_LABEL[source] || (source ? `from ${source}` : null);

const DateFlag = ({ fileId, invalid, source, showSource = true, onChange }) => {
  const { activeCatalog } = useCatalog();
  const canEdit = activeCatalog?.role !== 'viewer';
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const described = showSource ? describeSource(source) : null;

  const toggle = async (next) => {
    if (!activeCatalog?.id || !fileId) return;
    setSaving(true);
    setError(null);
    try {
      await photoAPI.setDateInvalid(activeCatalog.id, [fileId], next);
      onChange?.(next);
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save that.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div data-testid="date-flag" className="mt-2" style={{ fontSize: '0.72rem' }}>
      {invalid && (
        <CBadge color="warning" className="text-dark mb-1" data-testid="date-wrong-badge"
                title="Marked as wrong. Change the date to correct it, or turn the mark off.">
          Date is wrong
        </CBadge>
      )}
      {described && (
        <div style={{ color: '#888' }} data-testid="date-source">Date {described}</div>
      )}
      {canEdit && (
        <div className="d-flex align-items-center gap-2 mt-1">
          <CFormSwitch id={`date-wrong-${fileId}`} label="Date is wrong" checked={Boolean(invalid)}
                       disabled={saving} onChange={(e) => toggle(e.target.checked)}
                       style={{ fontSize: '0.72rem' }} />
          {saving && <CSpinner size="sm" />}
        </div>
      )}
      {error && <div style={{ color: '#c00' }}>{error}</div>}
    </div>
  );
};

export default DateFlag;
