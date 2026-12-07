import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import {
  CAlert, CBadge, CButton, CCard, CCardBody, CCol, CContainer, CFormCheck, CFormInput, CFormLabel,
  CFormSelect, CFormSwitch, CModal, CModalBody, CModalFooter, CModalHeader, CModalTitle, CRow, CSpinner,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilImage, cilVideo } from '@coreui/icons';
import { savedSearchAPI, similarAPI } from '../services/api';
import { useCatalog } from '../context/CatalogContext';
import { API_HOST } from '../config';

// ─── Search · Reverse image search ────────────────────────────────────────────
// documentation/specs/reverseImageSearch-spec.md section 9.
//
// Drop a picture, or come here from a photo's "Find similar" (?file=<id>), and
// see the photos and videos that look like it, best first, as the saved
// search's grid. The search runs on the server against the catalog's image
// index; this page only prepares the picture, shows the answer and keeps it as
// a saved search when asked.

export const PAGE = 60;
export const MAX_MB = 25;
const MAX_BYTES = MAX_MB * 1024 * 1024;
// The browser shrinks a picture to this long side before sending it: the model
// sees 224 px, so a 12 MB phone photo needs to travel as about 200 KB.
const SHRINK_TO = 1024;
// "Show looser matches" (section 9.2), when the server's bands lack `loose`.
const LOOSE_MIN_SCORE = 0.4;
// Status is polled this often while indexing runs (section 9.6).
const POLL_MS = 15000;

export const BAND_LABELS = {
  same: 'Same picture',
  very: 'Very similar',
  similar: 'Similar',
  loose: 'Loosely similar',
};
const BAND_COLOURS = { same: 'success', very: 'primary', similar: 'info', loose: 'secondary' };

/** The band of a score, from the server's thresholds - used only when a result carries none. */
export const bandFor = (score, bands) => {
  if (!bands || score == null) return null;
  if (score >= bands.same) return 'same';
  if (score >= bands.very) return 'very';
  if (score >= bands.similar) return 'similar';
  return 'loose';
};

const TOO_LARGE = `This picture is over ${MAX_MB} MB. Choose a smaller one.`;

const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');

/**
 * What to send for a chosen file: a shrunk JPEG plus the SHA-256 of the
 * ORIGINAL bytes (the exact-match check needs those, section 9.3), or the file
 * itself when the browser cannot draw it (HEIC in Chrome) - the server decodes
 * those.
 */
export async function prepareUpload(file) {
  if (typeof createImageBitmap !== 'function') return { blob: file, sha256: null };
  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch (e) {
    return { blob: file, sha256: null };
  }
  try {
    const scale = Math.min(1, SHRINK_TO / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext('2d');
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.9));
    if (!blob || !window.crypto?.subtle) return { blob: file, sha256: null };
    const sha256 = hex(await window.crypto.subtle.digest('SHA-256', await file.arrayBuffer()));
    return { blob: new File([blob], 'query.jpg', { type: 'image/jpeg' }), sha256 };
  } catch (e) {
    return { blob: file, sha256: null };
  } finally {
    if (bitmap.close) bitmap.close();
  }
}

const formatSize = (n) => (n >= 1024 * 1024 ? `${(n / (1024 * 1024)).toFixed(1)} MB` : `${Math.round(n / 1024)} KB`);

// The page-wide states that replace the results (section 9.6).
const BLOCKING = new Set(['image_search_off', 'not_indexed', 'model_mismatch']);

const ReverseImageSearch = () => {
  const { activeCatalog } = useCatalog();
  const catalogId = activeCatalog?.id;
  const canEdit = activeCatalog?.role !== 'viewer';
  const isOwner = !activeCatalog?.role || activeCatalog.role === 'owner';
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const fileParam = params.get('file');

  const [status, setStatus] = useState(null);
  const [upload, setUpload] = useState(null);     // {name, size, previewUrl, drawable}
  const prepared = useRef(null);                   // {blob, sha256} of the current upload
  const [type, setType] = useState('all');
  const [closeOnly, setCloseOnly] = useState(false);
  const [loose, setLoose] = useState(false);
  const [data, setData] = useState(null);
  const [searching, setSearching] = useState(false);
  const [problem, setProblem] = useState(null);   // {code, text}
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(new Set());
  const [nameModal, setNameModal] = useState(false);
  const [newName, setNewName] = useState('');
  const [notice, setNotice] = useState(null);
  const [dragOver, setDragOver] = useState(false);
  const controller = useRef(null);
  const inputRef = useRef(null);

  // ── Status: on mount, then every 15 s while indexing is running ──────────
  const loadStatus = useCallback(async () => {
    if (!catalogId) return;
    try {
      const r = await similarAPI.status(catalogId);
      setStatus(r.data);
    } catch (e) {
      setStatus(null);
    }
  }, [catalogId]);
  useEffect(() => { loadStatus(); }, [loadStatus]);
  const indexed = status?.index?.indexed ?? 0;
  const indexable = status?.index?.indexable ?? 0;
  const complete = indexable > 0 && indexed >= indexable;
  const indexing = !!status?.workflow?.running && !complete;
  useEffect(() => {
    if (!indexing) return undefined;
    const t = setInterval(loadStatus, POLL_MS);
    return () => clearInterval(t);
  }, [indexing, loadStatus]);

  // ── The search ────────────────────────────────────────────────────────────
  const bands = data?.bands || null;
  const minScore = loose ? (bands?.loose ?? LOOSE_MIN_SCORE)
    : (closeOnly ? (bands?.similar ?? 0.6) : undefined);

  const run = useCallback(async () => {
    if (!catalogId) return;
    if (!fileParam && !prepared.current) return;
    if (controller.current) controller.current.abort();
    const ac = new AbortController();
    controller.current = ac;
    const query = { type };
    if (minScore != null) query.min_score = minScore;
    setSearching(true);
    setProblem(null);
    try {
      const r = fileParam
        ? await similarAPI.byFile(catalogId, fileParam, query, { signal: ac.signal })
        : await similarAPI.byImage(catalogId, prepared.current.blob,
          { ...query, sha256: prepared.current.sha256 || undefined }, { signal: ac.signal });
      if (ac.signal.aborted) return;
      setData(r.data);
      setOffset(0);
      setSelected(new Set());
      // The first search loads the index; the status now says it is loaded.
      if (status && !status.index?.loaded) loadStatus();
    } catch (e) {
      if (ac.signal.aborted || e?.code === 'ERR_CANCELED' || e?.name === 'CanceledError') return;
      const body = e?.response?.data || {};
      const code = body.code || (e?.response?.status === 413 ? 'too_large' : null);
      const text = code === 'too_large' ? TOO_LARGE
        : code === 'unreadable_image'
          ? (body.error || 'This picture could not be read. For a RAW photo, upload its JPEG.')
          : code === 'service_unavailable'
            ? "The image search service isn't running."
            : (body.error || 'The search failed.');
      setProblem({ code, text });
      setData(null);
    } finally {
      if (controller.current === ac) {
        setSearching(false);
        controller.current = null;
      }
    }
  }, [catalogId, fileParam, type, minScore, status, loadStatus]);

  // Re-run when the query or a filter changes. `run` changes with them.
  const runRef = useRef(run);
  runRef.current = run;
  useEffect(() => { runRef.current(); }, [catalogId, fileParam, type, minScore]);
  useEffect(() => () => { if (controller.current) controller.current.abort(); }, []);

  // A new photo query clears the "looser" request of the previous one.
  useEffect(() => { setLoose(false); }, [fileParam]);

  // ── Choosing a picture ────────────────────────────────────────────────────
  useEffect(() => () => { if (upload?.previewUrl) URL.revokeObjectURL(upload.previewUrl); }, [upload]);

  const choose = async (file) => {
    if (!file) return;
    setNotice(null);
    if (file.size > MAX_BYTES) {
      setProblem({ code: 'too_large', text: TOO_LARGE });
      return;
    }
    const previewUrl = typeof URL.createObjectURL === 'function' ? URL.createObjectURL(file) : null;
    setUpload({ name: file.name, size: file.size, previewUrl, drawable: true });
    setLoose(false);
    prepared.current = await prepareUpload(file);
    if (fileParam) {
      // An upload replaces a search by photo; the effect runs it once the URL changes.
      setParams({}, { replace: true });
    } else {
      runRef.current();
    }
  };

  const onDrop = (e) => {
    e.preventDefault();
    setDragOver(false);
    choose(e.dataTransfer?.files?.[0]);
  };

  // ── Results ───────────────────────────────────────────────────────────────
  const results = useMemo(() => data?.results || [], [data]);
  const pageRows = results.slice(offset, offset + PAGE);
  const pageIds = pageRows.map((r) => r.file_id);
  const pageAllSelected = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const toggle = (id) => setSelected((cur) => {
    const n = new Set(cur);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });
  const open = (r) => navigate(`/${r.type === 'Video' ? 'videos' : 'photos'}/${catalogId}/${r.file_id}`);

  const savedQuery = fileParam ? `similar_to=${fileParam}` : 'similar=upload';
  const save = async () => {
    const name = newName.trim();
    if (!name) return;
    try {
      const r = await savedSearchAPI.create(catalogId, { name, query: savedQuery, file_ids: [...selected] });
      const count = r.data?.file_count ?? selected.size;
      setNotice({ color: 'success', id: r.data?.id, text: `Saved "${name}" with ${count.toLocaleString()} photos and videos.` });
      setNameModal(false);
      setNewName('');
      setSelected(new Set());
    } catch (e) {
      setNotice({ color: 'danger', text: e.response?.data?.error || 'Could not save it.' });
    }
  };

  // ── Page states ───────────────────────────────────────────────────────────
  if (!activeCatalog) {
    return (
      <CContainer fluid className="py-4 px-4">
        <div className="text-center py-5 text-muted">
          <strong>No catalog selected</strong>
          <div style={{ marginTop: 8, fontSize: '0.9rem' }}>
            Select a catalog from the dropdown in the top menu to get started.
          </div>
        </div>
      </CContainer>
    );
  }

  const off = status?.enabled === false || problem?.code === 'image_search_off';
  const notIndexed = !off && ((status && status.enabled && indexed === 0) || problem?.code === 'not_indexed');
  const mismatch = problem?.code === 'model_mismatch';
  const serviceDown = status?.service && status.service.reachable === false;

  const header = (
    <div className="mb-3">
      <h4 className="mb-0 fw-bold" style={{ color: '#212121' }}>
        <CIcon icon={cilImage} className="me-2" style={{ width: 22, height: 22 }} />Reverse image search
      </h4>
      <div style={{ fontSize: '0.85rem', color: '#888', marginTop: 2 }}>
        Find photos and videos that look like a picture you give it
      </div>
    </div>
  );

  if (off) {
    return (
      <CContainer fluid className="py-4 px-4">
        {header}
        <CAlert color="info" data-testid="state-off">
          Reverse image search is off for this catalog.{' '}
          {isOwner
            ? <>Turn it on in the <Link to="/catalogs">catalog settings</Link>.</>
            : 'Ask the catalog\'s owner to turn it on.'}
        </CAlert>
      </CContainer>
    );
  }

  const queryCard = (
    <CCard className="mb-3">
      <CCardBody>
        <div data-testid="drop-zone"
             onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
             onDragLeave={() => setDragOver(false)}
             onDrop={onDrop}
             onClick={() => inputRef.current?.click()}
             style={{ border: `2px dashed ${dragOver ? '#0d6efd' : '#ced4da'}`, borderRadius: 6,
                      padding: '18px 10px', textAlign: 'center', cursor: 'pointer',
                      background: dragOver ? 'rgba(13,110,253,0.06)' : 'transparent', fontSize: '0.85rem' }}>
          Drop a picture here, or <span className="text-primary fw-semibold">choose a file</span>
          <input ref={inputRef} type="file" accept="image/*,.heic,.heif" hidden data-testid="file-input"
                 onClick={(e) => e.stopPropagation()}
                 onChange={(e) => { choose(e.target.files?.[0]); e.target.value = ''; }} />
        </div>

        {fileParam && data?.query?.kind === 'file' && (
          <div className="mt-3 text-center" data-testid="query-photo">
            <Link to={`/photos/${catalogId}/${fileParam}`}>
              {data.query.thumbnail_url && (
                <img src={`${API_HOST}${data.query.thumbnail_url}`} alt=""
                     style={{ maxWidth: '100%', maxHeight: 200, borderRadius: 4 }} />
              )}
              <div style={{ fontSize: '0.8rem' }}>{data.query.name || `Photo #${fileParam}`}</div>
            </Link>
          </div>
        )}
        {!fileParam && upload && (
          <div className="mt-3 text-center" data-testid="query-upload">
            {upload.previewUrl && upload.drawable ? (
              <img src={upload.previewUrl} alt="" style={{ maxWidth: '100%', maxHeight: 200, borderRadius: 4 }}
                   onError={() => setUpload((u) => (u ? { ...u, drawable: false } : u))} />
            ) : null}
            <div style={{ fontSize: '0.8rem' }} className="text-body-secondary">
              {upload.name} · {formatSize(upload.size)}
            </div>
          </div>
        )}

        <div className="mt-3">
          <CFormLabel htmlFor="ris-type" style={{ fontSize: '0.8rem' }}>Show</CFormLabel>
          <CFormSelect id="ris-type" size="sm" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="all">Photos and videos</option>
            <option value="photo">Photos</option>
            <option value="video">Videos</option>
          </CFormSelect>
        </div>
        <CFormSwitch className="mt-2" id="ris-close" label="Only close matches" checked={closeOnly}
                     onChange={(e) => { setCloseOnly(e.target.checked); setLoose(false); }} />

        {status?.enabled && indexable > 0 && !complete && (
          <div className="mt-2 text-body-secondary" style={{ fontSize: '0.78rem' }} data-testid="coverage">
            Searching {indexed.toLocaleString()} of {indexable.toLocaleString()} photos and videos.
            {indexing ? ' Indexing is still running.' : ''}
          </div>
        )}
      </CCardBody>
    </CCard>
  );

  const busyText = status && status.index && !status.index.loaded ? 'Preparing the search…' : 'Searching…';
  const range = results.length
    ? `${offset + 1}–${Math.min(results.length, offset + PAGE)} of ${results.length.toLocaleString()}` : '';

  return (
    <CContainer fluid className="py-4 px-4">
      {header}
      <CRow className="g-3">
        <CCol md={3}>{queryCard}</CCol>
        <CCol md={9}>
          {serviceDown && (
            <CAlert color="warning" data-testid="state-service-down">
              The image search service isn&apos;t running. Searching from a photo already in the
              catalog still works when that photo has been indexed.
            </CAlert>
          )}
          {mismatch && (
            <CAlert color="warning" data-testid="state-mismatch">
              The index was built with a different model. Delete and rebuild it from the catalog settings.
            </CAlert>
          )}
          {notIndexed && !mismatch && (
            <CAlert color="info" data-testid="state-not-indexed">
              This catalog is being indexed. Searches work once the first photos are done.
              {status?.workflow?.total ? (
                <> ({(status.workflow.processed || 0).toLocaleString()} of {status.workflow.total.toLocaleString()})</>
              ) : null}
            </CAlert>
          )}
          {problem && !BLOCKING.has(problem.code) && (
            <CAlert color="danger" dismissible onClose={() => setProblem(null)} data-testid="search-error">
              {problem.text}
            </CAlert>
          )}
          {notice && (
            <CAlert color={notice.color} dismissible onClose={() => setNotice(null)}>
              {notice.text}
              {notice.id && <> <Link to={`/saved-searches/${notice.id}`}>Open it</Link></>}
            </CAlert>
          )}

          {data?.exact?.length > 0 && (
            <CAlert color="success" className="d-flex align-items-center gap-3" data-testid="exact-match">
              {data.exact[0].thumbnail_url && (
                <img src={`${API_HOST}${data.exact[0].thumbnail_url}`} alt=""
                     style={{ width: 64, height: 64, objectFit: 'cover', borderRadius: 4 }} />
              )}
              <div>
                This exact file is already in the catalog
                {data.exact[0].name ? <>: <strong>{data.exact[0].name}</strong></> : ''}.{' '}
                <Link to={`/photos/${catalogId}/${data.exact[0].file_id}`}>Open</Link>
              </div>
            </CAlert>
          )}

          {searching && (
            <div className="text-center py-4" data-testid="searching">
              <CSpinner color="primary" />
              <div className="text-body-secondary mt-2" style={{ fontSize: '0.85rem' }}>{busyText}</div>
            </div>
          )}

          {!searching && !data && !problem && !notIndexed && (
            <div className="text-center text-body-secondary py-5" style={{ fontSize: '0.9rem' }}>
              Give it a picture to see the photos and videos that look like it.
            </div>
          )}

          {!searching && data && results.length === 0 && (
            <div className="text-center text-body-secondary py-5" data-testid="no-results">
              No photos look like this one.{' '}
              {!loose && (
                <CButton color="link" className="p-0 align-baseline" onClick={() => { setLoose(true); }}>
                  Show looser matches
                </CButton>
              )}
            </div>
          )}

          {!searching && results.length > 0 && (
            <>
              <div className="d-flex align-items-center gap-2 mb-2 flex-wrap" style={{ fontSize: '0.85rem' }}>
                <CButton size="sm" color="secondary" variant="outline"
                         onClick={() => setSelected((cur) => {
                           const n = new Set(cur);
                           pageIds.forEach((id) => (pageAllSelected ? n.delete(id) : n.add(id)));
                           return n;
                         })}>
                  {pageAllSelected ? 'Unselect page' : 'Select page'}
                </CButton>
                {selected.size > 0 && (
                  <CButton size="sm" color="secondary" variant="ghost" onClick={() => setSelected(new Set())}>
                    Unselect
                  </CButton>
                )}
                <span title={!canEdit ? 'Saving needs editor access.' : undefined}>
                  <CButton size="sm" color="primary" variant="outline" data-testid="save-button"
                           disabled={!canEdit || selected.size === 0}
                           onClick={() => setNameModal(true)}>
                    Save {selected.size || ''} as a saved search
                  </CButton>
                </span>
                <span className="ms-auto text-body-secondary" data-testid="range">{range}</span>
                <CButton size="sm" color="secondary" variant="outline" disabled={offset === 0}
                         onClick={() => setOffset(Math.max(0, offset - PAGE))}>←</CButton>
                <CButton size="sm" color="secondary" variant="outline" disabled={offset + PAGE >= results.length}
                         onClick={() => setOffset(offset + PAGE)}>→</CButton>
              </div>

              <div data-testid="results-grid" style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {pageRows.map((r) => {
                  const band = r.band || bandFor(r.score, bands);
                  const checked = selected.has(r.file_id);
                  return (
                    <div key={r.file_id} style={{ width: 150 }} data-testid="result-tile">
                      <div style={{ position: 'relative', width: 150, height: 150, cursor: 'pointer',
                                    outline: checked ? '3px solid #0d6efd' : 'none', borderRadius: 4 }}
                           title={r.name} onClick={() => open(r)}>
                        <img src={`${API_HOST}${r.thumbnail_url}`} alt="" loading="lazy" draggable={false}
                             style={{ width: '100%', height: '100%', objectFit: 'cover', borderRadius: 4,
                                      background: '#f1f3f5' }} />
                        {band && (
                          <CBadge color={BAND_COLOURS[band] || 'secondary'} data-testid="band"
                                  title={r.score != null ? `Similarity ${r.score.toFixed(3)}` : undefined}
                                  style={{ position: 'absolute', top: 4, right: 4, fontSize: '0.6rem' }}>
                            {BAND_LABELS[band] || band}
                          </CBadge>
                        )}
                        {r.type === 'Video' && (
                          <CIcon icon={cilVideo} data-testid="video-icon"
                                 style={{ position: 'absolute', bottom: 4, right: 4, width: 18, height: 18,
                                          color: '#fff', filter: 'drop-shadow(0 0 2px rgba(0,0,0,0.8))' }} />
                        )}
                        <div style={{ position: 'absolute', top: 4, left: 6 }} onClick={(e) => e.stopPropagation()}>
                          <CFormCheck checked={checked} onChange={() => toggle(r.file_id)}
                                      aria-label={`Select ${r.name || r.file_id}`} />
                        </div>
                      </div>
                      <div className="text-body-secondary text-truncate" style={{ fontSize: '0.72rem' }}>
                        {r.taken ? String(r.taken).slice(0, 10) : ''}
                      </div>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </CCol>
      </CRow>

      <CModal visible={nameModal} onClose={() => setNameModal(false)}>
        <CModalHeader><CModalTitle>Save as a saved search</CModalTitle></CModalHeader>
        <CModalBody>
          <CFormLabel>Name</CFormLabel>
          <CFormInput value={newName} onChange={(e) => setNewName(e.target.value)} autoFocus
                      data-testid="save-name"
                      onKeyDown={(e) => { if (e.key === 'Enter') save(); }} />
          <div className="text-body-secondary mt-2" style={{ fontSize: '0.82rem' }}>
            Keeps the {selected.size.toLocaleString()} selected photos and videos.
            {fileParam ? ' It can be run again from this photo.'
              : ' The uploaded picture is not kept, so this search cannot be run again.'}
          </div>
        </CModalBody>
        <CModalFooter>
          <CButton color="secondary" variant="outline" onClick={() => setNameModal(false)}>Cancel</CButton>
          <CButton color="primary" disabled={!newName.trim()} onClick={save} data-testid="save-confirm">Save</CButton>
        </CModalFooter>
      </CModal>
    </CContainer>
  );
};

export default ReverseImageSearch;
