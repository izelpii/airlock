import React, { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  CContainer, CCard, CCardBody, CRow, CCol, CButton, CAlert, CSpinner,
  CModal, CModalHeader, CModalTitle, CModalBody, CModalFooter,
  CForm, CFormLabel, CFormInput, CFormTextarea, CFormSelect,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import {
  cilPlus, cilTrash, cilPencil, cilSync, cilLayers, cilCloudUpload, cilCheckCircle,
  cilCalendar, cilSwapHorizontal, cilDataTransferUp, cilPeople,
} from '@coreui/icons';
import { albumAPI, deploymentAPI } from '../services/api';
import { useCatalog } from '../context/CatalogContext';
import AlbumCard, {
  CARD_WIDTH, CARD_MIN_HEIGHT, getAlbumEditorRoute,
} from '../components/AlbumCard';
import { StatusPill, CARD_KIND_ACCENT } from '../components/CardChrome';
import YearAlbumTemplateModal from '../components/YearAlbumTemplateModal';
import SendToCatalogModal from '../components/SendToCatalogModal';

// ─── Albums ───────────────────────────────────────────────────────────────────
// Every album in the open catalog, as cards, in one place.
//
// The cards used to be drawn on the Deployments page, each row showing a
// deployment and the albums it publishes. That put an album in as many places
// as there were deployments publishing it, and an album in two deployments was
// two cards. Here there is one card per album, whatever publishes it, and
// Deployments is left showing deployments.
//
// What a deployment still owns is its MEMBERSHIP: ticking an album into or out
// of a deployment happens on that deployment's card, on its albums face. This
// page shows the result of that as badges, so an album that nothing publishes
// is visible as such.

// A card that acts as a button, reachable and usable from the keyboard too.
const activate = (onClick) => ({
  role: 'button',
  tabIndex: 0,
  onClick,
  onKeyDown: (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); }
  },
});

const DASHED_CARD_STYLE = {
  width: CARD_WIDTH, minHeight: CARD_MIN_HEIGHT, border: '2px dashed #dee2e6',
  borderRadius: 6, background: 'transparent', cursor: 'pointer', boxShadow: 'none',
};

// The tile that adds one, sitting at the end of the row - so an empty catalog
// still shows something to click, and the next album has somewhere to go.
const AddAlbumCard = ({ onClick }) => (
  <CCol xs="auto">
    <CCard className="h-auto" style={DASHED_CARD_STYLE} {...activate(onClick)}>
      <CCardBody className="d-flex flex-column align-items-center justify-content-center text-center">
        <CIcon icon={cilPlus}
               style={{ width: 26, height: 26, color: '#adb5bd', marginBottom: 8 }} />
        <div style={{ fontSize: '0.88rem', color: '#495057' }}>Create an album</div>
        <div style={{ fontSize: '0.76rem', color: '#adb5bd', marginTop: 4 }}>
          A curated collection of this catalog's photographs
        </div>
      </CCardBody>
    </CCard>
  </CCol>
);

// Its twin, beside it: the same dashed tile, so the two read as two ways to
// start an album, but a calendar and an unmissable TEMPLATE so they are not
// mistaken for each other (template-albums-spec.md §7.1). Shown even in a
// catalog with no events; the window then says why nothing can be made.
const TemplateAlbumCard = ({ onClick }) => (
  <CCol xs="auto">
    <CCard className="h-auto" style={DASHED_CARD_STYLE} {...activate(onClick)}>
      <CCardBody className="d-flex flex-column align-items-center justify-content-center text-center">
        <CIcon icon={cilCalendar}
               style={{ width: 26, height: 26, color: '#adb5bd', marginBottom: 8 }} />
        <div style={{ fontSize: '0.8rem', fontWeight: 700, letterSpacing: '0.12em',
                      color: 'var(--cui-primary, #321fdb)' }}>
          TEMPLATE
        </div>
        <div style={{ fontSize: '0.76rem', color: '#adb5bd', marginTop: 4 }}>
          Create an Album with all events for the Year
        </div>
      </CCardBody>
    </CCard>
  </CCol>
);

// Who publishes this album, on the card itself. A deployment badge each, or the
// one badge that says nothing publishes it - which is the state worth noticing,
// since an album in no deployment has no gallery and no link.
const DeploymentBadges = ({ deployments }) => {
  if (deployments.length === 0) {
    return (
      <StatusPill colour="#b07d00" border="#f0c36d"
                  title="No deployment publishes this album yet">
        not deployed
      </StatusPill>
    );
  }
  return deployments.map((d) => (
    <StatusPill key={d.id} colour={CARD_KIND_ACCENT.deployment} border="#b9bfef"
                title={`Published by the deployment "${d.name}"`}>
      {d.name}
    </StatusPill>
  ));
};

// ─── Publish this album in a deployment ───────────────────────────────────────
// The right-hand half of the card's control row, in one of three states:
//
//   no deployments exist   disabled, with the hint that says what to do first.
//                          A deployment is the thing that HAS a URL, so an
//                          album cannot be published until one exists.
//   not published yet      enabled. One deployment: straight there. Several:
//                          the picker below, because the album has to land in
//                          one of them and only the user knows which.
//   already published      disabled and says so, naming what publishes it.
//                          Adding it to a SECOND deployment is the deployment
//                          card's albums face, where membership lives.
const DeployButton = ({ deployments, publishedBy, busy, onDeploy }) => {
  if (publishedBy.length > 0) {
    return (
      <CButton color="success" variant="outline" size="sm" disabled
               title={`Published by ${publishedBy.map((d) => d.name).join(', ')}`}>
        <CIcon icon={cilCheckCircle} className="me-1" />
        Deployed
      </CButton>
    );
  }

  if (deployments.length === 0) {
    return (
      <CButton color="primary" variant="outline" size="sm" disabled
               title="There is no deployment to publish this album in yet">
        <CIcon icon={cilCloudUpload} className="me-1" />
        Deploy
      </CButton>
    );
  }

  const only = deployments.length === 1 ? deployments[0] : null;
  return (
    <CButton color="primary" variant="outline" size="sm" disabled={busy}
             title={only
               ? `Publish this album in "${only.name}"`
               : 'Choose the deployment to publish this album in'}
             onClick={() => onDeploy(only)}>
      {busy ? <CSpinner size="sm" /> : (
        <>
          <CIcon icon={cilCloudUpload} className="me-1" />
          {only ? `Deploy to ${only.name}` : 'Deploy…'}
        </>
      )}
    </CButton>
  );
};

// ─── Send this album to another machine, or to several people ────────────────
// Shortcuts into the Transfers page, which is where sending lives: Transfer
// opens its Sending tab with this album chosen and the send started, Mass
// transfer opens Sending to multiple with this album chosen. An album already
// sending, or with an open group of codes, is shown there instead of a second.
export const TRANSFER_ROUTE = '/albums/transfers';

const TransferButton = ({ onClick }) => (
  <CButton color="secondary" variant="outline" size="sm" onClick={onClick}
           title="Send this album's original files to another machine">
    <CIcon icon={cilDataTransferUp} className="me-1" />
    Transfer
  </CButton>
);

const MassTransferButton = ({ onClick }) => (
  <CButton color="secondary" variant="outline" size="sm" onClick={onClick}
           title="Send this album to several people, each with their own code">
    <CIcon icon={cilPeople} className="me-1" />
    Mass transfer
  </CButton>
);

// ─── Send this album to another catalog on this installation ──────────────────
// Copy or move (catalog-transfer-spec.md section 10.1). Owner of both catalogs
// only, so it shows only to an owner; the dialog lists the catalogs that can
// receive it, and says so when there are none.
const SendToCatalogButton = ({ onClick }) => (
  <CButton color="secondary" variant="outline" size="sm" onClick={onClick}
           title="Copy or move this album's photos to another catalog you own">
    <CIcon icon={cilSwapHorizontal} className="me-1" />
    Send to catalog
  </CButton>
);

// The card's control row: Transfer and Mass transfer, Send to catalog, then
// Deploy, bottom right. It wraps rather than squeezes: four buttons and a long
// deployment name do not fit CARD_WIDTH, and Deploy dropping to its own line is
// better than a truncated label. The deployment hint is a line UNDER them (3.2).
const CardActions = ({
  deployments, publishedBy, busy, onDeploy, onTransfer, onMassTransfer, onSendToCatalog,
}) => (
  <>
    <div className="d-flex flex-wrap justify-content-end gap-2">
      <TransferButton onClick={onTransfer} />
      <MassTransferButton onClick={onMassTransfer} />
      {onSendToCatalog && <SendToCatalogButton onClick={onSendToCatalog} />}
      <DeployButton deployments={deployments} publishedBy={publishedBy}
                    busy={busy} onDeploy={onDeploy} />
    </div>
    {/* A disabled button does not reliably raise a tooltip, and the reason it
        is dead is the only thing worth saying here. */}
    {publishedBy.length === 0 && deployments.length === 0 && (
      <div className="text-end mt-1" style={{ fontSize: '0.72rem', color: '#adb5bd' }}>
        First create a deployment
      </div>
    )}
  </>
);

const Albums = () => {
  const navigate = useNavigate();
  const { activeCatalog } = useCatalog();
  const catalogId = activeCatalog?.id;
  const isOwner = !activeCatalog?.role || activeCatalog.role === 'owner';
  // The album the "Send to catalog" dialog is open for.
  const [sendAlbum, setSendAlbum] = useState(null);

  const [albums, setAlbums] = useState([]);
  const [deployments, setDeployments] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);

  // The album waiting for a deployment to be chosen, when there is more than
  // one to choose from.
  const [picking, setPicking] = useState(null);
  const [pickId, setPickId] = useState('');

  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: '', description: '', mode: 'tools',
                                     deploymentId: '' });
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState(null);
  const [templateOpen, setTemplateOpen] = useState(false);

  const load = useCallback(async () => {
    if (!catalogId) { setLoading(false); return; }
    try {
      // Deployments come along for what publishes each album and for the
      // optional attach below. Both in one round trip rather than two renders.
      const [alb, dep] = await Promise.all([
        albumAPI.getAll(catalogId),
        deploymentAPI.getAll(catalogId),
      ]);
      setAlbums(alb.data || []);
      setDeployments(dep.data?.deployments || []);
      setError(null);
    } catch (e) {
      setError(e?.response?.data?.error || 'Could not load albums.');
    } finally {
      setLoading(false);
    }
  }, [catalogId]);

  useEffect(() => { load(); }, [load]);

  // albumId -> the deployments publishing it. Built from the deployment list
  // rather than asked of the album endpoint, which does not carry it.
  const deploymentsOf = (albumId) => deployments.filter(
    (d) => (d.albums || []).some((a) => a.id === albumId),
  );

  const run = async (album, fn, fallback) => {
    setBusyId(album.id);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e?.response?.data?.error || fallback);
    } finally {
      setBusyId(null);
    }
  };

  const remove = (album) => {
    if (!window.confirm(
      `Delete the album "${album.name}" and all its filters?\n\n`
      + 'It is removed from every deployment that publishes it. The photographs '
      + 'themselves are not touched.')) return;
    run(album, () => albumAPI.delete(catalogId, album.id),
        'Could not delete that album.');
  };

  const deploy = (album) => run(album, async () => {
    await albumAPI.deploy(catalogId, album.id);
    // A deployment's symlinks and photo counts are written from what is on
    // disk, so every deployment publishing this album is republished after the
    // album folder changes - otherwise the gallery still shows the old
    // contents. Sequential, because they write the same tree.
    for (const d of deploymentsOf(album.id)) {
      await deploymentAPI.publish(catalogId, d.id);
    }
  }, 'Could not deploy that album.');

  // Publish the album in a deployment: BUILD IT, then attach it.
  //
  // In that order deliberately. Attaching republishes the deployment on the
  // backend, and a deployment publish links what is on disk - so an album that
  // has never been built would be linked as "skipped" and the gallery would
  // show an empty album until something rebuilt it.
  const deployTo = (album, deployment) => {
    setPicking(null);
    run(album, async () => {
      await albumAPI.deploy(catalogId, album.id);
      await deploymentAPI.addAlbum(catalogId, deployment.id, album.id);
    }, `Could not publish that album in "${deployment.name}".`);
  };

  const startDeploy = (album, only) => {
    if (only) { deployTo(album, only); return; }
    setPickId(String(deployments[0].id));
    setPicking(album);
  };

  const openNew = () => {
    setForm({ name: '', description: '', mode: 'tools', deploymentId: '' });
    setFormError(null);
    setCreating(true);
  };

  // Create, then attach if a deployment was chosen. The attach republishes on
  // the backend, so an album never exists in a deployment whose published
  // folder does not know about it - and then the editor opens, because a new
  // album is empty and choosing its photos is the next thing to do.
  const create = async () => {
    const name = form.name.trim();
    if (!name) { setFormError('Album name is required'); return; }
    setSaving(true);
    setFormError(null);
    try {
      const res = await albumAPI.create(catalogId, {
        name, description: form.description, mode: form.mode,
      });
      const album = res.data;
      if (form.deploymentId) {
        await deploymentAPI.addAlbum(catalogId, Number(form.deploymentId), album.id);
      }
      setCreating(false);
      navigate(getAlbumEditorRoute(album));
    } catch (e) {
      setFormError(e?.response?.data?.error || 'Could not create that album.');
    } finally {
      setSaving(false);
    }
  };

  // The template made the whole album; open it where it can be edited. A
  // publish that failed after the album was made travels along as a warning.
  const templateCreated = (album, notice) => {
    setTemplateOpen(false);
    navigate(getAlbumEditorRoute(album), notice ? { state: { notice } } : undefined);
  };

  if (!activeCatalog) {
    return (
      <CContainer fluid className="px-4 py-4">
        <CAlert color="info">Select a catalog to see its albums.</CAlert>
      </CContainer>
    );
  }

  return (
    <CContainer fluid className="px-4 py-4">
      <div className="d-flex justify-content-between align-items-center mb-4">
        <div>
          <h4 className="mb-0 fw-bold" style={{ color: '#212121' }}>Albums</h4>
          <div style={{ fontSize: '0.85rem', color: '#888', marginTop: 2 }}>
            Every album in this catalog, and what publishes it
          </div>
        </div>
      </div>

      <CCard className="mb-4" style={{ backgroundColor: 'white' }}>
        <CCardBody className="d-flex justify-content-between align-items-center py-3">
          <CButton color="primary" size="sm" onClick={openNew}>
            <CIcon icon={cilPlus} className="me-2" />
            New Album
          </CButton>
          <div style={{ fontSize: '0.82rem', color: '#666' }}>
            Add or remove an album from a deployment on the
            {' '}
            <span role="link" tabIndex={0}
                  style={{ color: '#0d6efd', cursor: 'pointer' }}
                  onClick={() => navigate('/albums/deployments')}
                  onKeyDown={(e) => e.key === 'Enter' && navigate('/albums/deployments')}>
              Deployments
            </span>
            {' '}
            page.
          </div>
        </CCardBody>
      </CCard>

      {error && <CAlert color="danger" dismissible onClose={() => setError(null)}>{error}</CAlert>}

      {loading ? (
        <div className="text-center"><CSpinner color="primary" /></div>
      ) : (
        <CRow className="g-3 align-items-start">
          {albums.map((album) => {
            const busy = busyId === album.id;
            const publishedBy = deploymentsOf(album.id);
            return (
              <AlbumCard
                key={album.id}
                album={album}
                catalogId={catalogId}
                badges={<DeploymentBadges deployments={publishedBy} />}
                headerActions={(
                  <>
                    <CButton color="danger" variant="ghost" size="sm" className="me-1"
                             disabled={busy} title="Delete this album and all its filters"
                             onClick={() => remove(album)}>
                      <CIcon icon={cilTrash} />
                    </CButton>
                    {/* Rebuild, not publish: the Deploy control at the foot of
                        the card is what puts an album in a deployment for the
                        first time. This one refreshes an album whose contents
                        have moved on, and republishes whatever already shows
                        it. */}
                    <CButton color="success" variant="ghost" size="sm" className="me-1"
                             disabled={busy}
                             title="Rebuild this album and refresh what publishes it"
                             onClick={() => deploy(album)}>
                      {busy ? <CSpinner size="sm" /> : <CIcon icon={cilSync} />}
                    </CButton>
                    <CButton color="info" variant="ghost" size="sm"
                             disabled={busy} title="Open album editor"
                             onClick={() => navigate(getAlbumEditorRoute(album))}>
                      <CIcon icon={cilPencil} />
                    </CButton>
                  </>
                )}
              >
                <CardActions
                  deployments={deployments}
                  publishedBy={publishedBy}
                  busy={busy}
                  onDeploy={(only) => startDeploy(album, only)}
                  onTransfer={() => navigate(`${TRANSFER_ROUTE}?tab=send`,
                    { state: { sendAlbumId: album.id, startSend: true } })}
                  onMassTransfer={() => navigate(`${TRANSFER_ROUTE}?tab=multiple`,
                    { state: { sendAlbumId: album.id } })}
                  onSendToCatalog={isOwner ? () => setSendAlbum(album) : null}
                />
              </AlbumCard>
            );
          })}
          <AddAlbumCard onClick={openNew} />
          <TemplateAlbumCard onClick={() => setTemplateOpen(true)} />
        </CRow>
      )}

      <SendToCatalogModal visible={sendAlbum !== null} album={sendAlbum}
                          catalogId={catalogId} catalogName={activeCatalog?.name}
                          onClose={() => setSendAlbum(null)}
                          onStarted={(t) => {
                            setSendAlbum(null);
                            navigate('/albums/transfers', { state: { catalogTransferId: t.id } });
                          }} />

      {/* Which deployment, when there is more than one. A modal rather than a
          dropdown on the card: the choice decides the album's public URL, and a
          menu that publishes on hover-and-click is too easy to hit by accident. */}
      <CModal visible={picking !== null} onClose={() => setPicking(null)}>
        <CModalHeader>
          <CModalTitle>
            <CIcon icon={cilCloudUpload} className="me-2" />
            Publish {picking?.name}
          </CModalTitle>
        </CModalHeader>
        <CModalBody>
          <CFormLabel>Deployment</CFormLabel>
          <CFormSelect value={pickId} onChange={(e) => setPickId(e.target.value)}>
            {deployments.map((d) => (
              <option key={d.id} value={d.id}>{d.name}</option>
            ))}
          </CFormSelect>
          <small className="text-muted d-block mt-2">
            The album is built and the deployment republished straight away.
          </small>
        </CModalBody>
        <CModalFooter>
          <CButton color="secondary" variant="outline" onClick={() => setPicking(null)}>
            Cancel
          </CButton>
          <CButton
            color="primary"
            onClick={() => deployTo(picking,
              deployments.find((d) => String(d.id) === pickId))}
            disabled={!deployments.some((d) => String(d.id) === pickId)}
          >
            Deploy
          </CButton>
        </CModalFooter>
      </CModal>

      <CModal visible={creating} onClose={() => setCreating(false)}>
        <CModalHeader>
          <CModalTitle>
            <CIcon icon={cilLayers} className="me-2" />
            Create an album
          </CModalTitle>
        </CModalHeader>
        <CModalBody>
          {formError && <CAlert color="danger" style={{ fontSize: '0.85rem' }}>{formError}</CAlert>}
          <CForm>
            <div className="mb-3">
              <CFormLabel>Name <span className="text-danger">*</span></CFormLabel>
              <CFormInput
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="e.g. Summer 2024"
                onKeyDown={(e) => e.key === 'Enter' && create()}
              />
            </div>
            {/* Albums are made with tools. Building one with words (natural-
                language filters) is moving to Search; existing word-built
                albums still open in their own editor. */}
            {/* Optional, and off by default: an album exists on its own, and
                what publishes it is a separate decision that can be made later
                on the deployment card. Offered here because making one for a
                deployment is still the common case. */}
            <div className="mb-3">
              <CFormLabel>Publish it in</CFormLabel>
              <CFormSelect
                value={form.deploymentId}
                onChange={(e) => setForm({ ...form, deploymentId: e.target.value })}
                disabled={deployments.length === 0}
              >
                <option value="">No deployment for now</option>
                {deployments.map((d) => (
                  <option key={d.id} value={d.id}>{d.name}</option>
                ))}
              </CFormSelect>
              {deployments.length === 0 && (
                <small className="text-muted">
                  This catalog has no deployments yet.
                </small>
              )}
            </div>
            <div className="mb-1">
              <CFormLabel>Description</CFormLabel>
              <CFormTextarea
                rows={3}
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder="Optional description"
              />
            </div>
          </CForm>
        </CModalBody>
        <CModalFooter>
          <CButton color="secondary" variant="outline" onClick={() => setCreating(false)}>
            Cancel
          </CButton>
          <CButton color="primary" onClick={create} disabled={saving || !form.name.trim()}>
            {saving ? <CSpinner size="sm" /> : 'Create'}
          </CButton>
        </CModalFooter>
      </CModal>

      <YearAlbumTemplateModal
        visible={templateOpen}
        catalogId={catalogId}
        deployments={deployments}
        onClose={() => setTemplateOpen(false)}
        onCreated={templateCreated}
      />
    </CContainer>
  );
};

export default Albums;
