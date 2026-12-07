import { formatBytes, pct, formatDuration, formatSpeed } from './format';

describe('format', () => {
  it('bytes, base 1024', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(20 * 1024 * 1024)).toBe('20 MB');
    expect(formatBytes(3 * 1024 ** 4)).toBe('3.0 TB');
  });
  it('percent, capped and safe on zero', () => {
    expect(pct(1, 3)).toBe(33);
    expect(pct(5, 0)).toBe(0);
    expect(pct(9, 4)).toBe(100);
  });
  it('durations', () => {
    expect(formatDuration(12)).toBe('12s');
    expect(formatDuration(187)).toBe('3m07s');
    expect(formatDuration(3900)).toBe('1h05m');
    expect(formatDuration(null)).toBe('');
  });
  it('speed', () => { expect(formatSpeed(2048)).toBe('2.0 KB/s'); });
});
