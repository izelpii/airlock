import React, { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  CContainer, CCard, CCardHeader, CCardBody, CButton, CAlert, CSpinner, CFormSelect, CFormLabel,
  CFormCheck, CRow, CCol,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilArrowLeft } from '@coreui/icons';
import { catalogTransferAPI } from '../services/api';
import socketService from '../services/socket';
import { useCatalog } from '../context/CatalogContext';

// ─── Compare this catalog with another ────────────────────────────────────────
// The page /catalogs/compare, opened from the open catalog's card. It compares
// the open catalog. documentation/specs/catalog-transfer-spec.md section 12. The counts come first
// (exact matches, by SHA-256); the albums are made in THIS catalog only for the
// buckets ticked. Moving the Duplicates album to the other catalog is how the
// copies here are removed - that is deduplication, and it is a separate step.

export const BUCKETS = [
  ['duplicates', 'Duplicates', 'Every file of the photo is in the other catalog'],
  ['partly', 'Partly there', 'The other catalog has some of its files, e.g. the JPG but not the RAW'],
  ['removed', 'Removed there', 'The other catalog has it only as a removed file'],
  ['only_here', 'Only in this catalog', 'Not in the other catalog at all'],
];

const CompareCatalogs = () => {
  const { activeCatalog } = useCatalog();
  const catalogId = activeCatalog?.id;
  const isOwner = !activeCatalog?.role || activeCatalog.role === 'owner';
  const navigate = useNavigate();
  const [targets, setTargets] = useState(null);
  const [otherId, setOtherId] = useState('');
  const [preview, setPreview] = useState(null);
  const [ticked, setTicked] = useState({ duplicates: true, partly: true, removed: false,
                                         only_here: false });
  const [near, setNear] = useState(false);
  const [job, setJob] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const poll = useRef(null);

  useEffect(() => {
    if (!catalogId || !isOwner) return undefined;
    setOtherId('');
    setPreview(null);
    setJob(null);
    setError(null);
    setNear(false);
    setTargets(null);
    catalogTransferAPI.targets(catalogId).then((r) => setTargets(r.data || []))
      .catch(() => setTargets([]));
    return () => clearInterval(poll.current);
  }, [catalogId, isOwner]);

  useEffect(() => {
    if (!otherId) return;
    setLoading(true);
    setPreview(null);
    setError(null);
    catalogTransferAPI.comparePreview(catalogId, Number(otherId))
      .then((r) => setPreview(r.data))
      .catch((e) => setError(e?.response?.data?.error || 'Could not compare.'))
      .finally(() => setLoading(false));
  }, [otherId, catalogId]);

  useEffect(() => {
    if (!job || job.status !== 'running') return undefined;
    const refresh = () => catalogTransferAPI.getCompare(catalogId, job.id)
      .then((r) => setJob(r.data)).catch(() => {});
    socketService.connect();
    const off = socketService.onCatalogCompareProgress((d) => {
      if (d.compare_id === job.id) refresh();
    });
    poll.current = setInterval(refresh, 3000);
    return () => { off(); clearInterval(poll.current); };
  }, [job, catalogId]);

  const start = async () => {
    setError(null);
    try {
      const albums = Object.keys(ticked).filter((k) => ticked[k]);
      if (near) albums.push('similar');
      const r = await catalogTransferAPI.compare(catalogId, Number(otherId), albums, near);
      setJob(r.data);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not start the comparison.');
    }
  };

  const other = (targets || []).find((t) => String(t.id) === otherId);
  const chosen = Object.values(ticked).some(Boolean) || near;

  if (!catalogId) {
    return (
      <CContainer fluid className="px-4 py-4">
        <CAlert color="info">Open a catalog to compare it with another.</CAlert>
      </CContainer>
    );
  }

  if (!isOwner) {
    return (
      <CContainer fluid className="px-4 py-4">
        <CAlert color="info">Only the owner of {activeCatalog.name} can compare it.</CAlert>
      </CContainer>
    );
  }

  return (
    <CContainer fluid className="px-4 py-4">
      {/* Back to the catalog card this page was opened from. */}
      <div className="mb-3">
        <CButton color="secondary" variant="ghost" size="sm"
                 onClick={() => navigate('/catalogs')}>
          <CIcon icon={cilArrowLeft} className="me-1" />
          Catalogs
        </CButton>
      </div>

      <CCard className="mb-4">
        <CCardHeader><strong>Compare with another catalog</strong></CCardHeader>
        <CCardBody>
          <div className="small text-muted mb-3">
            Find the photos and videos of {activeCatalog.name} that another catalog already has,
            and put them in albums here.
          </div>
          {targets === null ? <CSpinner size="sm" /> : targets.length === 0 ? (
            <CAlert color="info">You need to own another catalog to compare this one with.</CAlert>
          ) : job ? (
            <div>
              {job.status === 'running' && (
                <div><CSpinner size="sm" className="me-2" />{job.phase_detail || 'Comparing…'}</div>
              )}
              {job.status === 'failed' && <CAlert color="danger">{job.error}</CAlert>}
              {job.status === 'done' && (
                <>
                  <p>Albums made in this catalog:</p>
                  <ul>
                    {Object.entries(job.albums || {}).map(([bucket, id]) => (
                      <li key={bucket}>
                        {(BUCKETS.find((b) => b[0] === bucket) || [null, 'Similar'])[1]}
                        {' '}({job.counts?.[bucket] ?? 0}) — album #{id}
                      </li>
                    ))}
                    {Object.keys(job.albums || {}).length === 0 && <li>None: nothing matched.</li>}
                  </ul>
                  <div className="small text-muted">
                    To remove the copies here, move the Duplicates album to {other?.name || 'the other catalog'}
                    {' '}with Send to catalog: nothing is copied, what was entered here is kept
                    there, and the copies here are removed.
                  </div>
                </>
              )}
            </div>
          ) : (
            <>
              <CRow className="mb-3">
                <CCol md={8}>
                  <CFormLabel htmlFor="cc-other">Compare with</CFormLabel>
                  <CFormSelect id="cc-other" value={otherId} onChange={(e) => setOtherId(e.target.value)}>
                    <option value="">Choose a catalog…</option>
                    {targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                  </CFormSelect>
                </CCol>
              </CRow>
              {loading && <div className="small text-muted"><CSpinner size="sm" /> Matching…</div>}
              {preview && (
                <>
                  <div className="small text-muted mb-2">
                    {preview.totals.images.toLocaleString()} photos and videos here
                    ({preview.totals.files.toLocaleString()} files). Make an album for:
                  </div>
                  {BUCKETS.map(([key, label, help]) => (
                    <CFormCheck key={key} id={`cc-${key}`}
                                label={`${label} — ${preview.counts[key].toLocaleString()}`}
                                title={help} disabled={!preview.counts[key]}
                                checked={!!ticked[key] && preview.counts[key] > 0}
                                onChange={(e) => setTicked({ ...ticked, [key]: e.target.checked })} />
                  ))}
                  <CFormCheck id="cc-near" className="mt-2"
                              label="Also look for near-duplicates (resized or re-saved copies)"
                              disabled={!preview.near_duplicates_possible}
                              title={preview.near_duplicates_reason || ''}
                              checked={near} onChange={(e) => setNear(e.target.checked)} />
                  {!preview.near_duplicates_possible && (
                    <div className="small text-muted ms-4">{preview.near_duplicates_reason}</div>
                  )}
                </>
              )}
            </>
          )}
          {error && <CAlert color="danger" className="small mt-2">{error}</CAlert>}
          {!job && targets?.length > 0 && (
            <div className="d-flex justify-content-end mt-3">
              <CButton color="primary" disabled={!preview || !chosen} onClick={start}>
                Create albums
              </CButton>
            </div>
          )}
          {job?.status === 'done' && (
            <div className="d-flex justify-content-end mt-3">
              <CButton color="primary" variant="outline" onClick={() => navigate('/albums')}>
                Go to Albums
              </CButton>
            </div>
          )}
        </CCardBody>
      </CCard>
    </CContainer>
  );
};

export default CompareCatalogs;
