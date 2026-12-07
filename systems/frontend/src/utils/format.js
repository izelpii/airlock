// ─── Shared formatting ────────────────────────────────────────────────────────
// Bytes, percentages, durations and speeds, for the transfer and upload panels
// (upload-spec.md section 10.7). Base 1024, as TransferPanel always used.

export const formatBytes = (n) => {
  const bytes = Number(n) || 0;
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
};

export const pct = (done, total) => {
  const t = Number(total) || 0;
  if (!t) return 0;
  return Math.min(100, Math.round((Number(done) || 0) * 100 / t));
};

// "1h05m", "3m07s", "12s" - as the import progress page has always shown it.
export const formatDuration = (secs) => {
  if (secs == null || !Number.isFinite(Number(secs))) return '';
  const s = Math.max(0, Math.round(Number(secs)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h) return `${h}h${String(m).padStart(2, '0')}m`;
  if (m) return `${m}m${String(r).padStart(2, '0')}s`;
  return `${r}s`;
};

export const formatSpeed = (bytesPerSec) => `${formatBytes(bytesPerSec)}/s`;
