import React, { useEffect, useState, useCallback } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  CCard, CCardBody, CCardHeader, CRow, CCol, CButton, CAlert, CForm,
  CFormLabel, CFormInput, CSpinner, CBadge, CTable, CTableHead, CTableRow,
  CTableHeaderCell, CTableBody, CTableDataCell, CTabContent, CTabPane,
} from '@coreui/react';
import { transferAPI } from '../services/api';
import { useCatalog } from '../context/CatalogContext';
import TransferPanel, { TRANSFER_ACTIVE_STATUSES } from '../components/TransferPanel';
import TransferBatch from '../components/TransferBatch';
import CatalogTransferHistory from '../components/CatalogTransferHistory';
import { SendAlbumTab, SendToManyTab } from '../components/TransferSendTabs';

// ─── The transfers area ───────────────────────────────────────────────────────
//
// Both directions in one place:
//
//   left column   Recent transfers — the history, either direction, in a card
//                 the width of a deployment card
//   right column  row 1 — whatever is transferring RIGHT NOW: its code, its
//                 progress and its files. Empty when nothing is.
//                 row 2 — four tabs, as on the Catalogs page: Sending (an album
//                 to one machine), Sending to multiple (a code per person),
//                 Receiving (a code from another machine) and Between catalogs
//                 (owners only)
//
// A send starts here too: the Sending tabs ask for the album first, then do
// what the album card's Transfer and Mass transfer buttons did. Those buttons
// are gone - everything about a transfer is on this page.
//
// An album sent to several people is a GROUP of transfers. It is one chip and
// one history entry here, never one per person, and selecting it draws the
// group view in row one (album-mass-transfer-spec.md 7.4).
//
// See documentation/specs/transfer-spec.md, and
// wormhole-album-transfer-spec.md section 8 for the machinery underneath.

// The tabs under the live transfer. The tab follows the URL
// (/albums/transfers?tab=receive), as the Catalogs page's tabs do; the first is
// the one with no ?tab.
export const TRANSFER_TABS = [
  ['send', 'Sending'], ['multiple', 'Sending to multiple'],
  ['receive', 'Receiving'], ['catalogs', 'Between catalogs'],
];

// The history column, matching a deployment card (Deployments.js CARD_WIDTH).
// Fixed rather than a percentage: it holds one table of short rows, so it needs
// a readable width, not a share of the window. The live panel beside it takes
// whatever is left.
const HISTORY_WIDTH = 340;

const STATUS_COLOR = {
  completed: 'success', failed: 'danger', cancelled: 'secondary', expired: 'warning',
};

// Newest first across both kinds of entry. Both timestamps are SQLite's
// CURRENT_TIMESTAMP, so they compare as text.
const startedOf = (e) => (e.kind === 'batch' ? e.item.created_at : e.item.started_at) || '';
const newestFirst = (a, b) => (startedOf(b).localeCompare(startedOf(a))
  || (b.item.id - a.item.id));

// "sent to 10 · 7 done · 2 expired"
const groupCaption = (b) => {
  const c = b.counts || {};
  const parts = [`sent to ${b.people}`];
  if (c.completed) parts.push(`${c.completed} done`);
  const waiting = (c.waiting_peer || 0) + (c.pending || 0);
  if (waiting) parts.push(`${waiting} waiting`);
  const moving = (c.connected || 0) + (c.transferring || 0);
  if (moving) parts.push(`${moving} sending`);
  if (c.expired) parts.push(`${c.expired} expired`);
  if (c.failed) parts.push(`${c.failed} failed`);
  return parts.join(' · ');
};

// Eight rows of files in the panel, against 25 on the full-page transfer view.
// This is the number that keeps Receiving on screen underneath: the table's box
// is locked at eight rows' height, so the first row is the same height for a
// four-file transfer and a four-thousand-file one, and only the pager's
// "page / pages" changes (transfer-spec.md 3.7).
const PANEL_PER_PAGE = 8;

const AlbumTransfers = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { activeCatalog } = useCatalog();
  // Transfers between catalogs need owner (catalog-transfer-spec.md 9.1).
  const isOwner = !activeCatalog?.role || activeCatalog.role === 'owner';
  const [transfers, setTransfers] = useState([]);
  const [batches, setBatches] = useState([]);
  const [code, setCode] = useState('');
  const [label, setLabel] = useState('');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // Which entry the first row is showing - {kind: 'transfer' | 'batch', id}.
  // Null means "whichever is newest", which is what the user wants every time
  // but the one time they picked another from the chips.
  const [shown, setShown] = useState(null);

  // Between catalogs only for an owner. Arriving with a catalog transfer to
  // show (the album card's link) opens that tab.
  const tabs = TRANSFER_TABS.filter(([key]) => key !== 'catalogs' || isOwner);
  const tabFromSearch = (search) => {
    const t = new URLSearchParams(search).get('tab');
    if (tabs.some(([key]) => key === t)) return t;
    return location.state?.catalogTransferId && isOwner ? 'catalogs' : 'send';
  };
  const [tab, setTabState] = useState(() => tabFromSearch(location.search));

  // An album card's Transfer or Mass transfer button: the album to choose, and
  // for Transfer, the send to start. Read once, then taken out of the history
  // entry, so reloading the page or coming back to it starts nothing again.
  const [albumRequest] = useState(() => (location.state?.sendAlbumId
    ? { albumId: location.state.sendAlbumId, start: !!location.state.startSend }
    : null));
  useEffect(() => {
    if (!albumRequest) return;
    const { sendAlbumId, startSend, ...rest } = location.state || {};
    navigate({ search: location.search },
      { replace: true, state: Object.keys(rest).length ? rest : null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => { setTabState(tabFromSearch(location.search)); },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [location.search, isOwner]);
  const setTab = (key) => {
    setTabState(key);
    navigate({ search: key === 'send' ? '' : `?tab=${key}` },
      { replace: true, state: location.state });
  };

  const catalogId = activeCatalog?.id;

  const load = useCallback(async () => {
    if (!catalogId) return;
    try {
      const t = await transferAPI.list(catalogId);
      setTransfers(t.data?.transfers || []);
      setBatches(t.data?.batches || []);
    } catch {
      // Keep whatever was last known. Emptying the list here would draw the
      // "nothing is running" line, which would be a guess rather than news.
      setError('Could not read the transfer list.');
    }
  }, [catalogId]);

  useEffect(() => { load(); }, [load]);

  // A send started from a tab: shown in the live row, once the list has it.
  const show = async (entry) => { await load(); setShown(entry); };

  // What is moving right now, newest first. Both directions: a receive has no
  // code to show but has the same progress and the same files, and "what is
  // moving" is the question this row answers either way (spec 3.4).
  // A group's members are not entries of their own: the group is.
  const singles = transfers.filter((t) => !t.batch_id);
  const active = [
    ...singles.filter((t) => TRANSFER_ACTIVE_STATUSES.includes(t.status))
      .map((item) => ({ kind: 'transfer', item })),
    ...batches.filter((b) => b.is_active).map((item) => ({ kind: 'batch', item })),
  ].sort(newestFirst);

  // The one the panel draws. An entry the user picked stays picked until it
  // leaves the list entirely - INCLUDING once it finishes, because a panel that
  // vanishes the instant a transfer completes hides the completion, which is the
  // one moment the user was waiting for.
  const pickedItem = shown && (shown.kind === 'batch'
    ? batches.find((b) => b.id === shown.id)
    : transfers.find((t) => t.id === shown.id));
  const panel = (pickedItem && { kind: shown.kind, item: pickedItem }) || active[0] || null;
  const sameEntry = (a, b) => a && b && a.kind === b.kind && a.item.id === b.item.id;

  const history = [
    ...singles.map((item) => ({ kind: 'transfer', item })),
    ...batches.map((item) => ({ kind: 'batch', item })),
  ].sort(newestFirst);

  const submitReceive = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await transferAPI.receive(catalogId, {
        code: code.trim(), label: label.trim(),
      });
      // Shown in row one, on this page, rather than navigated to. Starting a
      // receive used to jump to the full-page view; row one is now where a live
      // transfer lives, and it is directly above the form that was just
      // submitted - so leaving the page would be walking away from the answer.
      setCode('');
      setLabel('');
      await load();
      setShown({ kind: 'transfer', id: r.data.transfer_id });
    } catch (err) {
      setError(err?.response?.data?.error || 'Could not start receiving.');
    } finally {
      setBusy(false);
    }
  };

  const labelSlug = label.trim()
    .toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

  if (!catalogId) {
    return <div className="p-4"><CAlert color="warning">Open a catalog first.</CAlert></div>;
  }

  return (
    <div className="p-4">
      {error && <CAlert color="danger">{error}</CAlert>}

      <CRow className="g-4 align-items-start">
        {/* ── Left: what has already happened ──────────────────────────────
            A card of its own, apart from either action, because it lists
            whichever direction a transfer went. Spans the width on a narrow
            window (xs={12}) instead of squeezing the right column. */}
        <CCol xs={12} xl="auto" style={{ width: HISTORY_WIDTH, maxWidth: '100%' }}>
          <CCard data-testid="recent-transfers">
            <CCardHeader className="d-flex justify-content-between align-items-center py-2">
              <strong>Recent transfers</strong>
              <CButton size="sm" variant="ghost" color="secondary" onClick={load}>
                Refresh
              </CButton>
            </CCardHeader>
            <CCardBody className="p-0">
              {history.length === 0 ? (
                <div className="p-3 small text-muted">Nothing yet.</div>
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
                    {history.map(({ kind, item: t }) => (kind === 'batch' ? (
                      <CTableRow key={`batch-${t.id}`}>
                        <CTableDataCell>
                          <div className="text-truncate" style={{ maxWidth: 150 }}>
                            {t.album_name || '—'}
                          </div>
                          <div className="small text-muted">{groupCaption(t)}</div>
                        </CTableDataCell>
                        <CTableDataCell className="small text-nowrap">
                          {(t.counts?.completed || 0)} / {t.people}
                        </CTableDataCell>
                        <CTableDataCell className="text-end">
                          <CButton size="sm" variant="ghost" color="primary"
                            onClick={() => navigate(`/albums/transfers/batches/${t.id}`)}>
                            Open
                          </CButton>
                        </CTableDataCell>
                      </CTableRow>
                    ) : (
                      <CTableRow key={t.id}>
                        <CTableDataCell>
                          <div className="text-truncate" style={{ maxWidth: 150 }}>
                            {t.album_name || '—'}
                          </div>
                          {/* Direction and status are a caption here rather
                              than two more columns: the panel is one card wide
                              and a five-column table would truncate the one
                              thing that identifies the row. */}
                          <div className="small text-muted">
                            {t.direction === 'send' ? 'sent' : 'received'}
                            {' · '}
                            <CBadge color={STATUS_COLOR[t.status] || 'info'}
                              style={{ fontSize: '0.65rem' }}>
                              {t.status}
                            </CBadge>
                          </div>
                        </CTableDataCell>
                        <CTableDataCell className="small text-nowrap">
                          {t.done_files} / {t.total_files}
                        </CTableDataCell>
                        <CTableDataCell className="text-end">
                          <CButton size="sm" variant="ghost" color="primary"
                            onClick={() => navigate(`/albums/transfers/${t.id}`)}>
                            Open
                          </CButton>
                        </CTableDataCell>
                      </CTableRow>
                    )))}
                  </CTableBody>
                </CTable>
              )}
            </CCardBody>
          </CCard>
        </CCol>

        {/* ── Right: what is moving now, then the two ways in ─────────── */}
        <CCol xs={12} xl style={{ minWidth: 0 }}>
          {/* ── Row one: the live transfer ──
              Empty when nothing is running - one line rather than nothing at
              all, because a blank half-page reads as broken and says nothing
              about where transfers now begin, at the moment the reader is
              asking (spec 3.5). */}
          {panel ? (
            <>
              {/* Chips only when there is a choice to make. Two albums can send
                  at once, and a receive can run beside either - the backend
                  refuses only a SECOND single send of the SAME album. A group
                  is one chip, however many people it reaches. */}
              {active.length > 1 && (
                <div className="d-flex flex-wrap gap-2 mb-3">
                  {active.map((e) => {
                    const on = sameEntry(e, panel);
                    const t = e.item;
                    return (
                      <CButton
                        key={`${e.kind}-${t.id}`}
                        size="sm"
                        color={on ? 'primary' : 'secondary'}
                        variant={on ? undefined : 'outline'}
                        onClick={() => setShown({ kind: e.kind, id: t.id })}
                      >
                        {t.album_name || '—'}
                        <span className="ms-1 small">
                          · {e.kind === 'batch' ? `${t.people} people`
                            : (t.direction === 'send' ? 'sent' : 'received')}
                        </span>
                      </CButton>
                    );
                  })}
                </div>
              )}
              {panel.kind === 'batch' ? (
                <TransferBatch key={`batch-${panel.item.id}`} batchId={panel.item.id}
                  onChanged={load} />
              ) : (
                <TransferPanel
                  key={panel.item.id}
                  transferId={panel.item.id}
                  perPage={PANEL_PER_PAGE}
                  compact
                  onFinished={load}
                />
              )}
            </>
          ) : (
            <div className="text-muted" style={{ fontSize: '0.9rem' }}>
              No transfer is running. Send an album from the Sending tabs below,
              or receive one with a code.
            </div>
          )}


          {/* ── The tabs: Receiving and Between catalogs, drawn as the
              Catalogs page draws its tabs (CatalogList.js) - the labels on one
              white panel, the selected one underlined in the menu's blue, and
              the light page grey beneath. */}
          <div className="bg-white rounded mt-4" style={{ border: '1px solid #dee2e6' }}>
            <div role="tablist" className="d-flex px-3"
                 style={{ borderBottom: '1px solid #dee2e6' }}>
              {tabs.map(([key, text]) => {
                const on = tab === key;
                return (
                  <button key={key} type="button" role="tab" aria-selected={on}
                          onClick={() => setTab(key)}
                          className="catalog-tab"
                          style={{
                            background: 'none', border: 'none',
                            padding: '0.85rem 1.1rem 0.7rem',
                            marginBottom: -1,
                            borderBottom: `2px solid ${on ? '#1976d2' : 'transparent'}`,
                            color: on ? '#1976d2' : '#5c6873',
                            fontWeight: on ? 600 : 500,
                            fontSize: '0.95rem',
                            cursor: 'pointer',
                          }}>
                    {text}
                  </button>
                );
              })}
            </div>
            <CTabContent className="bg-light rounded-bottom p-3">
              <CTabPane role="tabpanel" visible={tab === 'send'}>
                {tab === 'send' && (
                  <SendAlbumTab catalogId={catalogId} transfers={transfers}
                                onShow={show} onChanged={load}
                                initialAlbumId={albumRequest?.albumId}
                                autoStart={!!albumRequest?.start} />
                )}
              </CTabPane>
              <CTabPane role="tabpanel" visible={tab === 'multiple'}>
                {tab === 'multiple' && (
                  <SendToManyTab catalogId={catalogId} batches={batches} onShow={show}
                                 initialAlbumId={albumRequest?.albumId} />
                )}
              </CTabPane>
              <CTabPane role="tabpanel" visible={tab === 'receive'}>
                <CCard style={{ maxWidth: 620 }}>
                  <CCardBody>
                    <CForm onSubmit={submitReceive}>
                      <div className="mb-3">
                        <CFormLabel htmlFor="wh-code">Wormhole code</CFormLabel>
                        <CFormInput
                          id="wh-code" value={code} required
                          placeholder="7-revenue-bookseller"
                          onChange={(e) => setCode(e.target.value)}
                          style={{ fontFamily: 'monospace', fontSize: '1.1rem' }}
                        />
                        <small className="text-muted">
                          Three parts, separated by dashes, exactly as the sending
                          machine shows it.
                        </small>
                      </div>

                      <div className="mb-3">
                        <CFormLabel htmlFor="wh-label">Label (optional)</CFormLabel>
                        <CFormInput id="wh-label" value={label} placeholder="summer 2019"
                          onChange={(e) => setLabel(e.target.value)} />
                        <small className="text-muted d-block">
                          Every transfer gets its own numbered folder under{' '}
                          <code>{activeCatalog?.target_directory || '<catalog>'}/transfers/</code>
                          {labelSlug && <> — this one would be <code>…-{labelSlug}</code>.</>}
                        </small>
                        <small className="text-muted">
                          The folder appears only when every photo has arrived and been
                          checked, so a half-finished transfer never looks complete.
                        </small>
                      </div>

                      <CButton color="primary" type="submit" disabled={busy || !code.trim()}>
                        {busy ? <><CSpinner size="sm" className="me-2" />Connecting…</>
                          : 'Start receiving'}
                      </CButton>
                    </CForm>
                  </CCardBody>
                </CCard>
              </CTabPane>
              {/* An album sent to another catalog on this installation
                  (catalog-transfer-spec.md section 10.4). Separate from
                  wormhole: nothing leaves the machine, and it can be a move.
                  Mounted only once opened. */}
              {isOwner && (
                <CTabPane role="tabpanel" visible={tab === 'catalogs'}>
                  {tab === 'catalogs' && (
                    <div style={{ maxWidth: 720 }}>
                      <CatalogTransferHistory catalogId={catalogId}
                        initialId={location.state?.catalogTransferId} />
                    </div>
                  )}
                </CTabPane>
              )}
            </CTabContent>
          </div>
        </CCol>
      </CRow>
    </div>
  );
};

export default AlbumTransfers;
