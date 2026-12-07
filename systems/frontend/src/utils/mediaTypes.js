// ─── Media types, browser side ────────────────────────────────────────────────
// The frontend's copy of systems/backend/media_types.py, for the two questions
// the browser answers itself (fix-raw-import-spec.md section 7.2, D5). A
// backend test, test_one_list_of_image_types.py, reads this file and fails when
// either set stops matching the server's. Nowhere else in src may list them.

// media_types.RAW_EXTENSIONS: camera RAW originals.
export const RAW_EXTENSIONS = new Set([
  '.cr3', '.cr2', '.crw', '.nef', '.nrw', '.arw', '.srf', '.sr2', '.raf', '.orf',
  '.rw2', '.pef', '.dng', '.raw', '.rwl', '.srw', '.x3f', '.3fr', '.fff', '.iiq',
  '.mos', '.mrw', '.erf', '.kdc', '.dcr', '.mef', '.gpr',
]);

// media_types.NEEDS_RENDERED_COPY: what a browser cannot show, so the rendered
// copy stands in for the original.
export const NEEDS_RENDERED_COPY = new Set([...RAW_EXTENSIONS, '.heic', '.heif']);

export const extOf = (name) => {
  const n = String(name || '').toLowerCase();
  const i = n.lastIndexOf('.');
  return i >= 0 ? n.slice(i) : '';
};

export const isRaw = (name) => RAW_EXTENSIONS.has(extOf(name));
export const needsRenderedCopy = (name) => NEEDS_RENDERED_COPY.has(extOf(name));
