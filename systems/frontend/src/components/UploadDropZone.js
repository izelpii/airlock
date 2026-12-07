import React, { useMemo, useRef, useState } from 'react';
import {
  CAlert, CButton, CCard, CCardBody, CFormInput, CFormSwitch, CSpinner,
} from '@coreui/react';
import CIcon from '@coreui/icons-react';
import { cilCloudUpload, cilFolderOpen, cilFile } from '@coreui/icons';
import { formatBytes } from '../utils/format';

// ─── Choosing what to upload ──────────────────────────────────────────────────
// upload-spec.md section 10.3. Files or whole folders, dropped from the OS or
// chosen with the two buttons. Nothing is sent until "Start upload": first the
// choice is shown as a summary - what will go, what was left out and why, and
// a switch per ZIP for whether the server unpacks it.
//
// What counts as a photo, a video, a ZIP or a system file comes from the
// server (GET /uploads/config), so the page and the server cannot disagree.
//
//   config     the server's lists and limits
//   onStart    async ({label, files: [{file, path, unzip}]}) => void
//   busy       a start is in flight
//   resumeFor  when set, the zone asks for an upload's files again to resume it
//   onCancelResume

export const classify = (name, config) => {
  const lower = String(name || '').toLowerCase();
  const ig = config?.ignored || {};
  const ext = lower.includes('.') ? lower.slice(lower.lastIndexOf('.')) : '';
  if ((ig.names || []).includes(lower)
      || (ig.prefixes || []).some((p) => lower.startsWith(p))
      || (ig.extensions || []).includes(ext)) return 'ignored';
  const ex = config?.extensions || {};
  if ((ex.raw || []).includes(ext)) return 'raw';
  if ((ex.image || []).includes(ext)) return 'image';
  if ((ex.video || []).includes(ext)) return 'video';
  if ((ex.archive || []).includes(ext)) return 'zip';
  return null;
};

// readEntries() returns at most 100 entries a call: keep calling until it
// returns none, or a big folder is silently cut at 100.
export const readAllEntries = (reader) => new Promise((resolve, reject) => {
  const all = [];
  const next = () => reader.readEntries((batch) => {
    if (!batch.length) { resolve(all); return; }
    all.push(...batch);
    next();
  }, reject);
  next();
});

const entryFile = (entry) => new Promise((resolve, reject) => entry.file(resolve, reject));

// Walk what was dropped: files keep their path from the dropped folder down,
// so "May 7, 2016/IMG_1.jpg" still dates its photo on import.
export const collectEntries = async (entries) => {
  const out = [];
  const walk = async (entry, prefix) => {
    if (!entry) return;
    if (entry.isFile) {
      const file = await entryFile(entry);
      out.push({ file, path: prefix + entry.name });
    } else if (entry.isDirectory) {
      const children = await readAllEntries(entry.createReader());
      for (const child of children) {
        // eslint-disable-next-line no-await-in-loop
        await walk(child, `${prefix}${entry.name}/`);
      }
    }
  };
  for (const entry of entries) {
    // eslint-disable-next-line no-await-in-loop
    await walk(entry, '');
  }
  return out;
};

const fromFileList = (list) => [...(list || [])].map((file) => ({
  file, path: file.webkitRelativePath || file.name,
}));

export const sortChoice = (picked, config) => {
  const take = [];
  const refused = [];
  let ignored = 0;
  const seen = new Set();
  picked.forEach((p) => {
    const kind = classify(p.path.split('/').pop(), config);
    if (kind === 'ignored') { ignored += 1; return; }
    if (!kind) { refused.push(p.path); return; }
    if (seen.has(p.path)) return;
    seen.add(p.path);
    take.push({ ...p, kind, unzip: kind === 'zip' ? true : undefined });
  });
  return { take, refused, ignored };
};

const UploadDropZone = ({ config, onStart, busy, resumeFor, onCancelResume }) => {
  const [choice, setChoice] = useState(null);       // {take, refused, ignored}
  const [label, setLabel] = useState('');
  const [over, setOver] = useState(false);
  const [showRefused, setShowRefused] = useState(false);
  const [reading, setReading] = useState(false);
  const fileInput = useRef(null);
  const folderInput = useRef(null);

  const accept = useMemo(() => {
    const ex = config?.extensions || {};
    return [...(ex.image || []), ...(ex.raw || []), ...(ex.video || []), ...(ex.archive || [])].join(',');
  }, [config]);

  const add = (picked) => {
    setChoice((prev) => {
      const merged = [...(prev ? prev.take : []), ...picked];
      const next = sortChoice(merged, config);
      if (prev) {
        next.refused = [...prev.refused, ...next.refused];
        next.ignored += prev.ignored;
        const unzip = new Map(prev.take.map((t) => [t.path, t.unzip]));
        next.take = next.take.map((t) => (unzip.has(t.path) ? { ...t, unzip: unzip.get(t.path) } : t));
      }
      return next;
    });
  };

  const onDrop = async (e) => {
    e.preventDefault();
    setOver(false);
    const items = [...(e.dataTransfer?.items || [])];
    const entries = items.map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
    if (entries.length) {
      setReading(true);
      try { add(await collectEntries(entries)); } finally { setReading(false); }
    } else {
      add(fromFileList(e.dataTransfer?.files));
    }
  };

  const clear = () => { setChoice(null); setLabel(''); setShowRefused(false); };

  const start = async () => {
    await onStart({
      label: label.trim() || null,
      files: choice.take.map(({ file, path, unzip }) => ({ file, path, unzip })),
    });
    clear();
  };

  const totalBytes = choice ? choice.take.reduce((a, t) => a + t.file.size, 0) : 0;
  const folders = choice ? new Set(choice.take.map((t) => t.path.split('/').slice(0, -1).join('/'))
    .filter(Boolean)).size : 0;
  const zips = choice ? choice.take.filter((t) => t.kind === 'zip') : [];
  const tooMany = choice && config?.limits?.max_files && choice.take.length > config.limits.max_files;

  return (
    <CCard className="mb-4" data-testid="upload-drop-zone">
      <CCardBody>
        {resumeFor && (
          <CAlert color="info" className="d-flex justify-content-between align-items-center py-2">
            <span>Choose or drop the files of <strong>{resumeFor.label || resumeFor.folder}</strong> again
              to continue where it stopped.</span>
            <CButton size="sm" color="secondary" variant="ghost" onClick={onCancelResume}>Never mind</CButton>
          </CAlert>
        )}
        <div
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={onDrop}
          data-testid="upload-drop-target"
          className="text-center rounded"
          style={{
            border: `2px dashed ${over ? '#1976d2' : '#ced4da'}`,
            background: over ? '#e8f1fb' : '#f8f9fa',
            padding: choice ? '1rem' : '2.5rem 1rem',
            transition: 'background 0.15s, border-color 0.15s',
          }}
        >
          <CIcon icon={cilCloudUpload} style={{ width: 36, height: 36, color: '#90a4ae' }} />
          <div className="mt-2" style={{ color: '#495057' }}>
            Drop photos, videos, folders or ZIP files here
          </div>
          <div className="d-flex justify-content-center gap-2 mt-3">
            <CButton size="sm" color="primary" variant="outline" onClick={() => fileInput.current?.click()}>
              <CIcon icon={cilFile} className="me-1" />Choose files
            </CButton>
            <CButton size="sm" color="primary" variant="outline" onClick={() => folderInput.current?.click()}>
              <CIcon icon={cilFolderOpen} className="me-1" />Choose a folder
            </CButton>
          </div>
          {reading && <div className="small text-muted mt-2"><CSpinner size="sm" className="me-1" />Reading the folder…</div>}
          <input ref={fileInput} type="file" multiple accept={accept} hidden data-testid="upload-file-input"
                 onChange={(e) => { add(fromFileList(e.target.files)); e.target.value = ''; }} />
          <input ref={folderInput} type="file" multiple hidden data-testid="upload-folder-input"
                 webkitdirectory="" directory=""
                 onChange={(e) => { add(fromFileList(e.target.files)); e.target.value = ''; }} />
        </div>

        {choice && (
          <div className="mt-3" data-testid="upload-summary">
            <div style={{ fontSize: '0.95rem' }}>
              <strong>{choice.take.length.toLocaleString()}</strong> file{choice.take.length === 1 ? '' : 's'}
              {' · '}{formatBytes(totalBytes)}
              {folders > 0 && <>, in {folders.toLocaleString()} folder{folders === 1 ? '' : 's'}</>}
            </div>
            {choice.ignored > 0 && (
              <div className="small text-muted">
                {choice.ignored.toLocaleString()} system file{choice.ignored === 1 ? '' : 's'} left out
              </div>
            )}
            {choice.refused.length > 0 && (
              <div className="small mt-1">
                <CButton color="link" size="sm" className="p-0" onClick={() => setShowRefused((v) => !v)}>
                  Not photos or videos ({choice.refused.length}) {showRefused ? '▾' : '▸'}
                </CButton>
                {showRefused && (
                  <ul className="mb-0 mt-1 text-muted" data-testid="upload-refused">
                    {choice.refused.slice(0, 50).map((p) => <li key={p}>{p}</li>)}
                    {choice.refused.length > 50 && <li>…and {choice.refused.length - 50} more</li>}
                  </ul>
                )}
              </div>
            )}
            {zips.length > 0 && !resumeFor && (
              <div className="mt-2">
                {zips.map((z) => (
                  <div key={z.path} className="d-flex align-items-center gap-2 small">
                    <strong className="text-truncate" style={{ maxWidth: 260 }}>{z.path}</strong>
                    <span className="text-muted">{formatBytes(z.file.size)}</span>
                    <CFormSwitch
                      id={`unzip-${z.path}`}
                      label="Unpack on the server (the photos inside are imported)"
                      checked={z.unzip !== false}
                      onChange={(e) => setChoice((c) => ({
                        ...c, take: c.take.map((t) => (t.path === z.path ? { ...t, unzip: e.target.checked } : t)),
                      }))}
                    />
                  </div>
                ))}
              </div>
            )}
            {!resumeFor && (
              <CFormInput className="mt-3" size="sm" maxLength={60} placeholder="Label (optional) — what is this?"
                          value={label} onChange={(e) => setLabel(e.target.value)} />
            )}
            {tooMany && (
              <div className="small text-danger mt-2">
                At most {config.limits.max_files.toLocaleString()} files in one upload.
              </div>
            )}
            <div className="d-flex gap-2 mt-3">
              <CButton color="primary" disabled={busy || !choice.take.length || tooMany} onClick={start}>
                {busy && <CSpinner size="sm" className="me-1" />}
                {resumeFor ? 'Continue the upload' : 'Start upload'}
              </CButton>
              <CButton color="secondary" variant="outline" disabled={busy} onClick={clear}>Clear</CButton>
            </div>
          </div>
        )}
      </CCardBody>
    </CCard>
  );
};

export default UploadDropZone;
