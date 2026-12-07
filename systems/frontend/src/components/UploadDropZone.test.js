import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import UploadDropZone, { classify, collectEntries, sortChoice } from './UploadDropZone';

// Choosing what to upload: the server's lists decide, folders are walked past
// readEntries' 100-entry pages, and nothing is sent before Start upload.

global.IS_REACT_ACT_ENVIRONMENT = true;

const CONFIG = {
  extensions: { image: ['.jpg', '.png'], raw: ['.cr3', '.pef'], video: ['.mov'], archive: ['.zip'] },
  ignored: { names: ['.ds_store', 'thumbs.db'], prefixes: ['._', '.'], extensions: ['.xmp'] },
  limits: { max_files: 5 },
};

const fakeFile = (name, size = 3, extra = {}) => Object.assign(new Blob(['x'.repeat(size)]), { name, lastModified: 1, ...extra });

describe('classify and sortChoice', () => {
  it('follows the server lists', () => {
    expect(classify('A.JPG', CONFIG)).toBe('image');
    expect(classify('a.pef', CONFIG)).toBe('raw');
    expect(classify('a.mov', CONFIG)).toBe('video');
    expect(classify('a.zip', CONFIG)).toBe('zip');
    expect(classify('.DS_Store', CONFIG)).toBe('ignored');
    expect(classify('._a.jpg', CONFIG)).toBe('ignored');
    expect(classify('a.xmp', CONFIG)).toBe('ignored');
    expect(classify('a.pdf', CONFIG)).toBeNull();
  });

  it('takes, refuses, counts ignored and drops repeats', () => {
    const f = (path) => ({ path, file: fakeFile(path) });
    const r = sortChoice([f('d/a.jpg'), f('d/a.jpg'), f('notes.pdf'), f('d/.DS_Store'), f('t.zip')], CONFIG);
    expect(r.take.map((t) => [t.path, t.kind, t.unzip])).toEqual([['d/a.jpg', 'image', undefined], ['t.zip', 'zip', true]]);
    expect(r.refused).toEqual(['notes.pdf']);
    expect(r.ignored).toBe(1);
  });
});

describe('collectEntries', () => {
  const fileEntry = (name) => ({ isFile: true, name, file: (ok) => ok(fakeFile(name)) });
  const dirEntry = (name, children) => {
    let served = false;
    return {
      isDirectory: true,
      name,
      // Like a browser: at most 100 per call, then an empty batch.
      createReader: () => {
        let i = 0;
        return { readEntries: (ok) => { const batch = children.slice(i, i + 100); i += 100; served = true; ok(batch); } };
      },
      get served() { return served; },
    };
  };

  it('walks nested folders past 100 entries and keeps their paths', async () => {
    const many = Array.from({ length: 150 }, (_, i) => fileEntry(`IMG_${i}.jpg`));
    const tree = dirEntry('Trip', [dirEntry('May 7, 2016', many), fileEntry('top.jpg')]);
    const out = await collectEntries([tree, fileEntry('loose.mov')]);
    expect(out).toHaveLength(152);
    expect(out[0].path).toBe('Trip/May 7, 2016/IMG_0.jpg');
    expect(out[149].path).toBe('Trip/May 7, 2016/IMG_149.jpg');
    expect(out.map((o) => o.path)).toEqual(expect.arrayContaining(['Trip/top.jpg', 'loose.mov']));
  });
});

describe('UploadDropZone', () => {
  let container;
  let root;
  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => { act(() => root.unmount()); container.remove(); });

  const choose = async (input, files) => {
    Object.defineProperty(input, 'files', { value: files, configurable: true });
    await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })); });
  };
  const button = (re) => [...container.querySelectorAll('button')].find((b) => re.test(b.textContent.trim()));

  it('summarises the choice, offers a switch per ZIP, and sends nothing until Start', async () => {
    const started = [];
    await act(async () => {
      root.render(<UploadDropZone config={CONFIG} onStart={async (s) => { started.push(s); }} />);
    });
    expect(container.querySelector('[data-testid="upload-summary"]')).toBeNull();
    await choose(container.querySelector('[data-testid="upload-folder-input"]'), [
      fakeFile('a.jpg', 10, { webkitRelativePath: 'Scans/a.jpg' }),
      fakeFile('.DS_Store', 1, { webkitRelativePath: 'Scans/.DS_Store' }),
      fakeFile('doc.pdf', 1, { webkitRelativePath: 'Scans/doc.pdf' }),
      fakeFile('t.zip', 20, { webkitRelativePath: 'Scans/t.zip' }),
    ]);
    const summary = container.querySelector('[data-testid="upload-summary"]').textContent;
    expect(summary).toContain('2 files');
    expect(summary).toContain('in 1 folder');
    expect(summary).toContain('1 system file left out');
    expect(summary).toContain('Not photos or videos (1)');
    expect(started).toEqual([]);

    const zipSwitch = container.querySelector('input[type="checkbox"]');
    expect(zipSwitch.checked).toBe(true);
    await act(async () => { zipSwitch.click(); });

    const labelInput = container.querySelector('input[placeholder^="Label"]');
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    await act(async () => { setter.call(labelInput, 'Scans'); labelInput.dispatchEvent(new Event('input', { bubbles: true })); });

    await act(async () => { button(/^Start upload$/).click(); });
    expect(started).toHaveLength(1);
    expect(started[0].label).toBe('Scans');
    expect(started[0].files.map((f) => [f.path, f.unzip])).toEqual([['Scans/a.jpg', undefined], ['Scans/t.zip', false]]);
    expect(container.querySelector('[data-testid="upload-summary"]')).toBeNull();
  });

  it('refuses to start past the file limit', async () => {
    await act(async () => { root.render(<UploadDropZone config={CONFIG} onStart={async () => {}} />); });
    await choose(container.querySelector('[data-testid="upload-file-input"]'),
      Array.from({ length: 6 }, (_, i) => fakeFile(`${i}.jpg`)));
    expect(container.textContent).toContain('At most 5 files');
    expect(button(/^Start upload$/).disabled).toBe(true);
  });

  it('asks for the files again to resume', async () => {
    await act(async () => {
      root.render(<UploadDropZone config={CONFIG} onStart={async () => {}} resumeFor={{ folder: 'upload-007' }} />);
    });
    expect(container.textContent).toContain('upload-007');
    await choose(container.querySelector('[data-testid="upload-file-input"]'), [fakeFile('a.jpg')]);
    expect(button(/^Continue the upload$/)).toBeDefined();
  });
});
