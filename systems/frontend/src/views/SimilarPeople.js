import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  CAlert, CButton, CCol, CContainer, CFormSwitch, CModal, CModalBody, CModalHeader,
  CModalTitle, CRow, CSpinner,
} from '@coreui/react';
import FaceThumbnail from '../components/FaceThumbnail';
import { useCatalog } from '../context/CatalogContext';
import { similarPeopleAPI } from '../services/api';
import { FILES_BASE_URL } from '../config';

// ─── Similar people (similar-people-spec.md section 7) ───────────────────────
// Pairs of people whose faces can be confused, and for each pair the faces
// that could be either: tagged faces to check a second time, and unnamed faces
// to decide. Every answer is a person's; nothing here names a face by itself.

const PAIRS_WIDTH = 360;
const PAGE = 40;
export const SIMILAR_TABS = [['tagged', 'Check tags'], ['unnamed', 'Decide']];

const readQuery = (search) => {
  const q = new URLSearchParams(search);
  const a = parseInt(q.get('a'), 10);
  const b = parseInt(q.get('b'), 10);
  const tab = SIMILAR_TABS.some(([k]) => k === q.get('tab')) ? q.get('tab') : 'tagged';
  return { a: Number.isFinite(a) ? a : null, b: Number.isFinite(b) ? b : null, tab };
};

const pairKey = (p) => `${p.a.id}-${p.b.id}`;

// ─── The whole photo, with the face's box ────────────────────────────────────
const PhotoModal = ({ item, onClose }) => {
  const [failed, setFailed] = useState(false);
  if (!item) return null;
  const box = item.image_width && item.image_height ? {
    left: `${(item.x / item.image_width) * 100}%`,
    top: `${(item.y / item.image_height) * 100}%`,
    width: `${(item.w / item.image_width) * 100}%`,
    height: `${(item.h / item.image_height) * 100}%`,
  } : null;
  return (
    <CModal visible size="lg" onClose={onClose}>
      <CModalHeader>
        <CModalTitle style={{ fontSize: '1rem' }}>
          {item.file_name}{item.photo_date ? ` · ${item.photo_date}` : ''}
        </CModalTitle>
      </CModalHeader>
      <CModalBody>
        {failed ? (
          <div className="d-flex flex-column align-items-center gap-2">
            <FaceThumbnail face={item} size={240} />
            <div className="text-muted" style={{ fontSize: '0.85rem' }}>
              This photo cannot be shown in the browser; the face is above.
            </div>
          </div>
        ) : (
          <div style={{ position: 'relative', display: 'inline-block', maxWidth: '100%' }}>
            <img src={`${FILES_BASE_URL}${encodeURIComponent(item.file_path)}`} alt={item.file_name}
                 style={{ maxWidth: '100%', display: 'block' }} onError={() => setFailed(true)} />
            {box && (
              <div data-testid="photo-box" style={{
                position: 'absolute', ...box, border: '3px solid #f0ad4e', borderRadius: 4,
                boxShadow: '0 0 0 2px rgba(0,0,0,0.35)',
              }} />
            )}
          </div>
        )}
        {item.others_in_photo?.length > 0 && (
          <div className="mt-2" style={{ fontSize: '0.85rem' }}>
            Also tagged in this photo: {item.others_in_photo.join(', ')}
          </div>
        )}
      </CModalBody>
    </CModal>
  );
};

// ─── One face to answer ──────────────────────────────────────────────────────
const SimilarCard = ({ item, pair, catalogId, busy, onAnswer, onOpen }) => {
  const { a, b } = pair;
  const name = (id) => (id === a.id ? a.name : b.name);
  const tagged = item.kind === 'tagged';
  const current = item.current_person_id;
  const tip = `${name(item.person_a)} ${item.distance_a == null ? '-' : Number(item.distance_a).toFixed(3)}`
    + ` · ${name(item.person_b)} ${Number(item.distance_b).toFixed(3)}`;
  const hints = [];
  if (item.a_in_photo) hints.push(`${name(item.person_a)} is already tagged in this photo`);
  if (item.b_in_photo) hints.push(`${name(item.person_b)} is already tagged in this photo`);
  if (tagged && item.distance_a == null) hints.push(`the only face of ${name(item.person_a)}`);

  const personButton = (p) => {
    const keep = tagged && current === p.id;
    return (
      <CButton key={p.id} size="sm" color="success" variant={keep ? undefined : 'outline'}
               disabled={busy} style={{ flex: 1, fontSize: '0.75rem', padding: '3px 4px' }}
               onClick={() => onAnswer(item, 'person', p.id)}>
        {keep ? `✓ ${p.name}` : p.name}
      </CButton>
    );
  };

  return (
    <div data-testid="similar-card" style={{
      border: '1px solid #dee2e6', borderRadius: 10, padding: 10, width: 200, background: '#fff',
      display: 'flex', flexDirection: 'column', gap: 6,
    }}>
      {tagged && (
        <div style={{ fontSize: '0.78rem', fontWeight: 600, color: '#495057' }}>
          Tagged as {name(current)}
        </div>
      )}
      <div title={tip} onClick={() => onOpen(item)} style={{ cursor: 'zoom-in', alignSelf: 'center' }}>
        <FaceThumbnail face={item} size={176} />
      </div>
      <div style={{ fontSize: '0.75rem', color: '#495057' }}>
        {item.photo_date || 'no date'}{item.event ? ` · ${item.event.name}` : ''}
        {/* The whole photo in a new tab, as on Identify people (a plain link). */}
        {' · '}
        <a href={`/photos/${catalogId}/${item.file_id}`} target="_blank" rel="noopener noreferrer"
           title="Open the photo in a new tab" data-testid="photo-link">photo ↗</a>
      </div>
      {hints.map((h) => (
        <div key={h} style={{ fontSize: '0.72rem', color: '#8a6d3b' }}>{h}</div>
      ))}
      {item.others_in_photo?.length > 0 && (
        <div style={{ fontSize: '0.7rem', color: '#888' }}>
          With {item.others_in_photo.join(', ')}
        </div>
      )}
      {item.check && (
        <div style={{ fontSize: '0.7rem', color: '#888' }}>Skipped {item.check.checked_at?.slice(0, 10)}</div>
      )}
      <div className="d-flex gap-1">{[a, b].map(personButton)}</div>
      <div className="d-flex gap-1">
        <CButton size="sm" color="danger" variant="ghost" disabled={busy}
                 style={{ flex: 1, fontSize: '0.72rem', padding: '2px 4px' }}
                 onClick={() => onAnswer(item, 'neither')}>Neither</CButton>
        {!item.check && (
          <CButton size="sm" color="secondary" variant="ghost" disabled={busy}
                   style={{ flex: 1, fontSize: '0.72rem', padding: '2px 4px' }}
                   onClick={() => onAnswer(item, 'unsure')}>Not sure</CButton>
        )}
      </div>
    </div>
  );
};

// ─── A pair in the left column ───────────────────────────────────────────────
const PairRow = ({ pair, selected, onSelect }) => (
  <button type="button" data-testid="pair-row" onClick={() => onSelect(pair)}
          className="d-flex align-items-center gap-2 w-100 text-start"
          style={{
            background: selected ? '#e8f1fb' : 'transparent', border: 'none',
            borderLeft: `3px solid ${selected ? '#1976d2' : 'transparent'}`,
            padding: '6px 10px', cursor: 'pointer',
          }}>
    <span className="d-flex" style={{ gap: 2 }}>
      {[pair.a, pair.b].map((p) => (
        p.face ? <FaceThumbnail key={p.id} face={p.face} size={30} />
          : <span key={p.id} style={{ width: 30, height: 30, borderRadius: 6, background: '#e9ecef' }} />
      ))}
    </span>
    <span style={{ flex: 1, fontSize: '0.86rem', fontWeight: selected ? 600 : 500 }}>
      {pair.a.name} / {pair.b.name}
    </span>
    <span style={{ fontSize: '0.75rem', color: '#666', whiteSpace: 'nowrap' }}>
      {pair.open > 0 ? `${pair.tagged} · ${pair.unnamed}` : `✓ ${pair.checked}`}
    </span>
  </button>
);

const SimilarPeople = () => {
  const { activeCatalog } = useCatalog();
  const location = useLocation();
  const navigate = useNavigate();
  const { a: qa, b: qb, tab } = readQuery(location.search);

  const [pairsData, setPairsData] = useState(null);
  const [refs, setRefs] = useState({ a: [], b: [] });
  const [page, setPage] = useState({ items: [], total: 0, offset: 0 });
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(null);
  const [skipped, setSkipped] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [photo, setPhoto] = useState(null);

  const go = useCallback((a, b, t) => navigate(
    { pathname: '/similar-people', search: `?a=${a}&b=${b}&tab=${t}` }, { replace: true }),
  [navigate]);

  const loadPairs = useCallback(async () => {
    if (!activeCatalog) return;
    try {
      const r = await similarPeopleAPI.pairs(activeCatalog.id);
      setPairsData(r.data);
    } catch {
      setError('Could not load the pairs.');
    }
  }, [activeCatalog]);

  useEffect(() => { loadPairs(); }, [loadPairs]);

  const pairs = useMemo(() => pairsData?.pairs || [], [pairsData]);
  const pair = useMemo(() => pairs.find((p) => (p.a.id === qa && p.b.id === qb)
    || (p.a.id === qb && p.b.id === qa)) || null, [pairs, qa, qb]);

  // No pair chosen yet: open the first one with something to look at.
  useEffect(() => {
    if (!pair && pairs.length && qa == null) go(pairs[0].a.id, pairs[0].b.id, 'tagged');
  }, [pair, pairs, qa, go]);

  useEffect(() => {
    if (!activeCatalog || !pair) return;
    similarPeopleAPI.references(activeCatalog.id, pair.a.id, pair.b.id)
      .then((r) => setRefs({ a: r.data.a || [], b: r.data.b || [] }))
      .catch(() => setRefs({ a: [], b: [] }));
  }, [activeCatalog, pair?.a.id, pair?.b.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadPage = useCallback(async (offset = 0) => {
    if (!activeCatalog || !pair) return;
    setLoading(true);
    try {
      const r = await similarPeopleAPI.list(activeCatalog.id, {
        a: pair.a.id, b: pair.b.id, kind: tab, skipped, limit: PAGE, offset });
      setPage({ items: r.data.items || [], total: r.data.total || 0, offset });
    } catch {
      setError('Could not load these faces.');
    } finally {
      setLoading(false);
    }
  }, [activeCatalog, pair?.a.id, pair?.b.id, tab, skipped]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { loadPage(0); }, [loadPage]);

  // Counts move with each answer, without a reload.
  const countAnswer = (kind, verdict, n, wasSkipped) => setPairsData((d) => d && ({
    ...d,
    pairs: d.pairs.map((p) => {
      if (pairKey(p) !== pairKey(pair)) return p;
      const next = { ...p };
      if (!wasSkipped) next[kind] = Math.max(0, p[kind] - n);
      if (wasSkipped) next.skipped = Math.max(0, p.skipped - n);
      if (verdict === 'unsure') next.skipped += n; else next.checked += n;
      next.open = next.tagged + next.unnamed;
      return next;
    }),
  }));

  const drop = (ids) => setPage((p) => ({
    ...p, items: p.items.filter((i) => !ids.includes(i.face_id)),
    total: Math.max(0, p.total - ids.length),
  }));

  const answer = async (item, verdict, personId = null) => {
    const name = (id) => (id === pair.a.id ? pair.a.name : pair.b.name);
    if (verdict === 'neither' && item.kind === 'tagged' && !window.confirm(
      `Remove the tag ${name(item.current_person_id)} from this face?`)) return;
    setBusy(item.face_id);
    setError(null);
    try {
      const r = await similarPeopleAPI.answer(activeCatalog.id, {
        face_id: item.face_id, a: pair.a.id, b: pair.b.id, verdict,
        person_id: personId, face_was: item.current_person_id ?? null });
      drop([item.face_id]);
      countAnswer(item.kind, verdict, 1, !!item.check);
      if (r.data.was_profile_of) {
        setNotice(`That photo was ${name(r.data.was_profile_of)}'s profile photo: pick a new one.`);
      }
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not save that.');
      if (e?.response?.status === 409) loadPage(page.offset);
    } finally {
      setBusy(null);
    }
  };

  const allAs = async (person) => {
    const faces = page.items.map((i) => ({ face_id: i.face_id, face_was: i.current_person_id ?? null }));
    if (!faces.length || !window.confirm(
      `Tag all ${faces.length} faces on this page as ${person.name}?`)) return;
    setBusy('all');
    setError(null);
    try {
      const r = await similarPeopleAPI.answerBulk(activeCatalog.id, pair.a.id, pair.b.id,
                                                  person.id, faces);
      const done = r.data.answered || [];
      drop(done);
      countAnswer(tab, 'person', done.length, skipped);
      if ((r.data.skipped || []).length) {
        setNotice(`${r.data.skipped.length} face(s) had changed and were left out.`);
      }
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not tag them.');
    } finally {
      setBusy(null);
    }
  };

  if (!activeCatalog) {
    return (
      <CContainer fluid className="py-4 px-4">
        <div className="text-center py-5 text-muted"><strong>No catalog selected</strong></div>
      </CContainer>
    );
  }

  const open = pairs.filter((p) => p.open > 0);
  const done = pairs.filter((p) => p.open === 0);

  let empty = null;
  if (pairsData && !pairsData.calibrated) {
    empty = 'Similar people needs a calibrated face model (see AI face tags).';
  } else if (pairsData && !pairsData.built_at && pairs.length === 0) {
    empty = 'Similar people is built by Re-rank Matches by Context. Run it from Workflows.';
  } else if (pairsData && pairs.length === 0) {
    empty = 'No look-alikes: every face that matches two people has been answered.';
  }

  return (
    <CContainer fluid className="py-4 px-4">
      <div className="mb-4">
        <h4 className="mb-0 fw-bold" style={{ color: '#212121' }}>Similar people</h4>
        <div style={{ fontSize: '0.85rem', color: '#888', marginTop: 2 }}>
          Faces that could be either of two people, for a second look
        </div>
      </div>
      {error && <CAlert color="warning" dismissible onClose={() => setError(null)}
                        style={{ fontSize: '0.85rem' }}>{error}</CAlert>}
      {notice && <CAlert color="info" dismissible onClose={() => setNotice(null)}
                         style={{ fontSize: '0.85rem' }}>{notice}</CAlert>}
      {!pairsData && <CSpinner size="sm" />}
      {empty && (
        <div className="text-center py-5 text-muted" data-testid="similar-empty">
          {empty}{' '}
          {empty.includes('Workflows') && <a href="/workflows">Open Workflows</a>}
        </div>
      )}
      {pairs.length > 0 && (
        <CRow className="g-4 align-items-start">
          <CCol xs={12} xl="auto" style={{ width: PAIRS_WIDTH, maxWidth: '100%' }}
                data-testid="pairs-column">
            <div className="bg-white rounded py-2" style={{ border: '1px solid #dee2e6' }}>
              <div className="px-3 pb-1" style={{ fontSize: '0.75rem', color: '#888' }}>
                Pairs · to check · to decide
              </div>
              {open.map((p) => (
                <PairRow key={pairKey(p)} pair={p} selected={pair && pairKey(p) === pairKey(pair)}
                         onSelect={(x) => go(x.a.id, x.b.id, tab)} />
              ))}
              {done.length > 0 && (
                <>
                  <div className="px-3 pt-2 pb-1" style={{ fontSize: '0.75rem', color: '#888' }}>done</div>
                  {done.map((p) => (
                    <PairRow key={pairKey(p)} pair={p} selected={pair && pairKey(p) === pairKey(pair)}
                             onSelect={(x) => go(x.a.id, x.b.id, tab)} />
                  ))}
                </>
              )}
              {pairsData?.built_at && (
                <div className="px-3 pt-2" style={{ fontSize: '0.72rem', color: '#999' }}>
                  Updated by Re-rank {pairsData.built_at.slice(0, 16)}
                </div>
              )}
            </div>
          </CCol>

          <CCol xs={12} xl style={{ minWidth: 0 }}>
            {pair && (
              <div className="bg-white rounded" style={{ border: '1px solid #dee2e6' }}>
                <div className="d-flex flex-wrap gap-4 p-3" data-testid="references"
                     style={{ borderBottom: '1px solid #dee2e6' }}>
                  {[[pair.a, refs.a], [pair.b, refs.b]].map(([p, faces]) => (
                    <div key={p.id}>
                      <div style={{ fontSize: '0.85rem', fontWeight: 600, marginBottom: 4 }}>
                        This is {p.name}
                      </div>
                      <div className="d-flex gap-1">
                        {faces.map((f) => (
                          <div key={f.face_id} title={f.year} style={{ textAlign: 'center' }}>
                            <FaceThumbnail face={f} size={56} />
                            <div style={{ fontSize: '0.62rem', color: '#999' }}>{f.year}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
                <div role="tablist" className="d-flex align-items-center px-3"
                     style={{ borderBottom: '1px solid #dee2e6' }}>
                  {SIMILAR_TABS.map(([key, text]) => {
                    const on = tab === key;
                    return (
                      <button key={key} type="button" role="tab" aria-selected={on}
                              onClick={() => go(pair.a.id, pair.b.id, key)}
                              className="catalog-tab"
                              style={{
                                background: 'none', border: 'none',
                                padding: '0.85rem 1.1rem 0.7rem', marginBottom: -1,
                                borderBottom: `2px solid ${on ? '#1976d2' : 'transparent'}`,
                                color: on ? '#1976d2' : '#5c6873',
                                fontWeight: on ? 600 : 500, fontSize: '0.95rem', cursor: 'pointer',
                              }}>
                        {text} ({pair[key]})
                      </button>
                    );
                  })}
                  <div className="ms-auto">
                    <CFormSwitch id="similar-skipped" label="Show skipped" checked={skipped}
                                 onChange={(e) => setSkipped(e.target.checked)} />
                  </div>
                </div>
                <div className="bg-light rounded-bottom p-3">
                  <div className="d-flex align-items-center gap-2 mb-3 flex-wrap">
                    <span style={{ fontSize: '0.8rem', color: '#666' }}>
                      {tab === 'tagged'
                        ? `Faces tagged ${pair.a.name} or ${pair.b.name} that look as much like the other.`
                        : `Unnamed faces about as close to ${pair.a.name} as to ${pair.b.name}.`}
                      {' '}Closest calls first.
                    </span>
                    {tab === 'unnamed' && page.items.length > 0 && (
                      <span className="ms-auto d-flex gap-2">
                        {[pair.a, pair.b].map((p) => (
                          <CButton key={p.id} size="sm" color="success" variant="outline"
                                   disabled={busy === 'all'} onClick={() => allAs(p)}>
                            These are all {p.name}
                          </CButton>
                        ))}
                      </span>
                    )}
                  </div>
                  {loading ? <CSpinner size="sm" /> : (
                    <>
                      {page.items.length === 0 && (
                        <div className="text-muted py-4 text-center" style={{ fontSize: '0.9rem' }}>
                          Nothing to {tab === 'tagged' ? 'check' : 'decide'}
                          {pair.checked ? ` · ${pair.checked} answered` : ''}.
                        </div>
                      )}
                      <div className="d-flex flex-wrap gap-3">
                        {page.items.map((item) => (
                          <SimilarCard key={item.face_id} item={item} pair={pair} catalogId={activeCatalog.id}
                                       busy={busy === item.face_id || busy === 'all'}
                                       onAnswer={answer} onOpen={setPhoto} />
                        ))}
                      </div>
                      {page.total > PAGE && (
                        <div className="d-flex align-items-center justify-content-center gap-2 mt-3">
                          <CButton size="sm" color="light" disabled={page.offset === 0}
                                   onClick={() => loadPage(Math.max(0, page.offset - PAGE))}>‹ Prev</CButton>
                          <span style={{ fontSize: '0.85rem' }}>
                            {page.offset + 1}–{Math.min(page.offset + PAGE, page.total)} of {page.total}
                          </span>
                          <CButton size="sm" color="light" disabled={page.offset + PAGE >= page.total}
                                   onClick={() => loadPage(page.offset + PAGE)}>Next ›</CButton>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            )}
          </CCol>
        </CRow>
      )}
      <PhotoModal item={photo} onClose={() => setPhoto(null)} />
    </CContainer>
  );
};

export default SimilarPeople;
