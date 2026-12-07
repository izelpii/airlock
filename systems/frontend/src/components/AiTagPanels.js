import React, { useCallback, useEffect, useState } from 'react';
import {
  CAlert, CBadge, CButton, CCard, CCardBody, CSpinner,
} from '@coreui/react';
import FaceThumbnail from './FaceThumbnail';
import { aiTagAPI, catalogAPI } from '../services/api';
import { aiConfidence } from '../utils/aiTags';

// ─── AI tags in Identify people (ai-face-tags-spec.md section 8) ─────────────
// An AI tag is the model's best guess, kept apart from human tags. Here a
// person turns guesses into human tags (Yes) or says no in a way that lasts.
//
//   shadow  AiSampleCard: "Check a sample" - measure how often the AI is right
//           on THIS catalog, strangers included, before anything is shown.
//   on      AiTagStrip: the selected person's AI tags, to confirm or reject.

export const SAMPLE_SIZE = 50;
export const SWITCH_ON_AFTER = 100;        // checked faces before switching on (spec D2)
export const RECOMMENDED_PRECISION = 0.97;
const STRIP_PAGE = 60;

const pct = (x) => `${Math.round(x * 100)}%`;

const Tally = ({ stats }) => {
  if (!stats || !stats.checked) return null;
  const decided = stats.yes + stats.no;
  return (
    <span data-testid="ai-tally">
      Right {stats.yes} of {decided}
      {stats.precision != null && (
        <> ({pct(stats.precision)}; between {pct(stats.low)} and {pct(stats.high)})</>
      )}
      {stats.unsure > 0 && <> · {stats.unsure} can&apos;t tell</>}
    </span>
  );
};

const AiFace = ({ tag, catalogId, children }) => (
  <div data-testid="ai-face" style={{
    border: '1px dashed #6f42c1', borderRadius: 8, padding: 8, width: 168,
    display: 'flex', flexDirection: 'column', gap: 6,
  }}>
    <FaceThumbnail face={tag} size={150} />
    <div style={{ fontSize: '0.82rem' }}>
      <strong>{tag.person_name}?</strong>{' '}
      <CBadge color="light" textColor="dark" style={{ border: '1px solid #ccc' }}>
        {aiConfidence(tag.confidence)}
      </CBadge>
    </div>
    <div style={{ fontSize: '0.7rem', color: '#666' }}>
      {tag.master_datetime ? tag.master_datetime.slice(0, 10) : ''}
      {/* The whole photo, in a new tab (a plain link: nothing loads until opened). */}
      {catalogId != null && tag.file_id != null && (
        <>
          {tag.master_datetime ? ' · ' : ''}
          <a href={`/photos/${catalogId}/${tag.file_id}`} target="_blank" rel="noopener noreferrer"
             title="Open the photo in a new tab" data-testid="photo-link">photo ↗</a>
        </>
      )}
    </div>
    {tag.runner_up_name && (
      <div style={{ fontSize: '0.7rem', color: '#888' }}
           title={`Distance ${Number(tag.distance).toFixed(3)}, margin ${Number(tag.margin).toFixed(3)}`}>
        next most like {tag.runner_up_name}
      </div>
    )}
    {children}
  </div>
);

// ─── Mode shadow: check a sample ─────────────────────────────────────────────
export const AiSampleCard = ({ catalog, isOwner, onModeChanged }) => {
  const [summary, setSummary] = useState(null);
  const [stats, setStats] = useState(null);
  const [open, setOpen] = useState(false);
  const [sample, setSample] = useState([]);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      const [s, r] = await Promise.all([aiTagAPI.summary(catalog.id),
                                        aiTagAPI.reviewStats(catalog.id)]);
      setSummary(s.data);
      setStats(r.data);
    } catch {
      setError('Could not load the AI tags.');
    }
  }, [catalog.id]);

  useEffect(() => { refresh(); }, [refresh]);

  const loadSample = async () => {
    setError(null);
    try {
      const r = await aiTagAPI.list(catalog.id, { order: 'random', unreviewed: true, limit: SAMPLE_SIZE });
      setSample(r.data.tags || []);
      setOpen(true);
    } catch {
      setError('Could not load a sample.');
    }
  };

  const verdict = async (tag, kind) => {
    setBusy(tag.face_id);
    setError(null);
    try {
      if (kind === 'yes') await aiTagAPI.accept(catalog.id, tag.face_id, tag.person_id, true);
      else if (kind === 'no') await aiTagAPI.reject(catalog.id, tag.face_id, tag.person_id, true);
      else await aiTagAPI.unsure(catalog.id, tag.face_id);
      setSample((prev) => prev.filter((t) => t.face_id !== tag.face_id));
      const r = await aiTagAPI.reviewStats(catalog.id);
      setStats(r.data);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not record that.');
      setSample((prev) => prev.filter((t) => t.face_id !== tag.face_id));
    } finally {
      setBusy(null);
    }
  };

  const switchOn = async () => {
    if (!window.confirm('Switch AI tags on? They will show on photos, in search and on '
                        + 'people pages, always marked as AI.')) return;
    try {
      await catalogAPI.update(catalog.id, { ai_tags_mode: 'on' });
      onModeChanged('on');
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not switch AI tags on.');
    }
  };

  const checked = stats?.checked || 0;
  const low = stats?.precision != null && stats.precision < RECOMMENDED_PRECISION;

  return (
    <CCard className="mb-3" style={{ borderLeft: '4px solid #6f42c1' }} data-testid="ai-sample">
      <CCardBody className="py-3">
        <div className="d-flex align-items-start justify-content-between gap-3 flex-wrap">
          <div>
            <strong style={{ fontSize: '0.9rem' }}>AI tags are being checked</strong>
            <div style={{ fontSize: '0.8rem', color: '#666', marginTop: 2 }}>
              {summary ? `${summary.total.toLocaleString()} faces would be tagged. ` : ''}
              Check a sample to see how often the AI is right. Nothing is shown on
              photos or in search until AI tags are switched on.
            </div>
            <div style={{ fontSize: '0.8rem', marginTop: 4 }}><Tally stats={stats} /></div>
            {low && checked >= SAMPLE_SIZE && (
              <div style={{ fontSize: '0.78rem', color: '#b02a37', marginTop: 4 }}>
                Below {pct(RECOMMENDED_PRECISION)}: stricter gates are recommended before
                switching on.
              </div>
            )}
          </div>
          <div className="d-flex gap-2">
            <CButton size="sm" color="primary" variant="outline" onClick={loadSample}>
              {checked ? `Check ${SAMPLE_SIZE} more` : 'Check a sample'}
            </CButton>
            {isOwner && (
              <CButton size="sm" color="primary" disabled={checked < SWITCH_ON_AFTER}
                       title={checked < SWITCH_ON_AFTER
                         ? `Check at least ${SWITCH_ON_AFTER} faces first` : undefined}
                       onClick={switchOn}>
                Switch AI tags on
              </CButton>
            )}
          </div>
        </div>
        {error && <CAlert color="warning" className="mt-2 mb-0 py-2">{error}</CAlert>}
        {open && (
          <div className="mt-3 d-flex flex-wrap gap-3">
            {sample.length === 0 && (
              <div className="text-muted" style={{ fontSize: '0.85rem' }}>
                Nothing left in this sample.
              </div>
            )}
            {sample.map((tag) => (
              <AiFace key={tag.face_id} tag={tag} catalogId={catalog.id}>
                <div className="d-flex gap-1">
                  <CButton size="sm" color="success" disabled={busy === tag.face_id}
                           onClick={() => verdict(tag, 'yes')}>Right</CButton>
                  <CButton size="sm" color="danger" variant="outline" disabled={busy === tag.face_id}
                           onClick={() => verdict(tag, 'no')}>Wrong</CButton>
                  <CButton size="sm" color="secondary" variant="ghost" disabled={busy === tag.face_id}
                           onClick={() => verdict(tag, 'unsure')}>Can&apos;t tell</CButton>
                </div>
              </AiFace>
            ))}
          </div>
        )}
      </CCardBody>
    </CCard>
  );
};

// ─── Mode on: the selected person's AI tags ──────────────────────────────────
// inTab: drawn inside Identify people's "AI tagged as" tab - no card of its own,
// and an empty tab says so instead of disappearing.
export const AiTagStrip = ({ catalogId, person, onChanged, inTab = false }) => {
  const [page, setPage] = useState({ tags: [], total: 0, offset: 0 });
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async (offset = 0) => {
    setLoading(true);
    try {
      const r = await aiTagAPI.list(catalogId, { personId: person.id, order: 'confidence',
                                                 limit: STRIP_PAGE, offset });
      setPage({ tags: r.data.tags || [], total: r.data.total || 0, offset });
    } catch {
      setError('Could not load the AI tags.');
    } finally {
      setLoading(false);
    }
  }, [catalogId, person.id]);

  useEffect(() => { load(0); }, [load]);

  const drop = (ids) => setPage((p) => ({
    ...p, tags: p.tags.filter((t) => !ids.includes(t.face_id)), total: Math.max(0, p.total - ids.length),
  }));

  const act = async (tag, yes) => {
    setBusy(tag.face_id);
    setError(null);
    try {
      if (yes) await aiTagAPI.accept(catalogId, tag.face_id, person.id);
      else await aiTagAPI.reject(catalogId, tag.face_id, person.id);
      drop([tag.face_id]);
      if (onChanged) onChanged(yes ? 'accepted' : 'rejected', 1);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not save that.');
    } finally {
      setBusy(null);
    }
  };

  const yesToAll = async () => {
    const ids = page.tags.map((t) => t.face_id);
    if (!ids.length || !window.confirm(
      `Tag all ${ids.length} faces on this page as ${person.name}? Each becomes a tag you gave.`)) return;
    setBusy('all');
    try {
      const r = await aiTagAPI.acceptBulk(catalogId, person.id, ids);
      drop(r.data.accepted || []);
      if (onChanged) onChanged('accepted', (r.data.accepted || []).length);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not save them.');
    } finally {
      setBusy(null);
    }
  };

  if (!loading && page.total === 0 && !error) {
    return inTab ? (
      <div className="text-center py-5 text-muted" data-testid="ai-strip-empty">
        No AI tags to confirm for <strong>{person.name}</strong>.
      </div>
    ) : null;
  }

  // A function, not a component: a component defined here would be a new
  // type on every render, remounting the faces each time.
  const frame = (children) => (inTab
    ? <div data-testid="ai-strip">{children}</div>
    : (
      <CCard className="mb-3" style={{ borderLeft: '4px solid #6f42c1' }} data-testid="ai-strip">
        <CCardBody className="py-3">{children}</CCardBody>
      </CCard>
    ));

  return frame(
    <>
        <div className="d-flex align-items-center justify-content-between mb-2">
          <div>
            {!inTab && (
              <strong style={{ fontSize: '0.9rem' }}>
                AI tagged as {person.name} ({page.total.toLocaleString()})
              </strong>
            )}
            <div style={{ fontSize: '0.78rem', color: '#888' }}>
              The model&apos;s best guesses. Yes makes it a tag you gave, which teaches the
              model; Not {person.name} keeps it from guessing that again.
            </div>
          </div>
          <div className="d-flex gap-2 align-items-center">
            {page.total > STRIP_PAGE && (
              <>
                <CButton size="sm" color="secondary" variant="ghost" disabled={page.offset === 0}
                         onClick={() => load(Math.max(0, page.offset - STRIP_PAGE))}>←</CButton>
                <span style={{ fontSize: '0.78rem' }}>
                  {page.offset + 1}–{Math.min(page.offset + STRIP_PAGE, page.total)}
                </span>
                <CButton size="sm" color="secondary" variant="ghost"
                         disabled={page.offset + STRIP_PAGE >= page.total}
                         onClick={() => load(page.offset + STRIP_PAGE)}>→</CButton>
              </>
            )}
            <CButton size="sm" color="success" variant="outline" disabled={busy === 'all' || !page.tags.length}
                     onClick={yesToAll}>
              Yes to all on this page
            </CButton>
          </div>
        </div>
        {error && <CAlert color="warning" className="py-2">{error}</CAlert>}
        {loading ? <CSpinner size="sm" /> : (
          <div className="d-flex flex-wrap gap-3">
            {page.tags.map((tag) => (
              <AiFace key={tag.face_id} tag={tag} catalogId={catalogId}>
                <div className="d-flex gap-1">
                  <CButton size="sm" color="success" disabled={busy === tag.face_id}
                           onClick={() => act(tag, true)}>Yes</CButton>
                  <CButton size="sm" color="danger" variant="outline" disabled={busy === tag.face_id}
                           onClick={() => act(tag, false)}>Not {person.name}</CButton>
                </div>
              </AiFace>
            ))}
          </div>
        )}
    </>,
  );
};
