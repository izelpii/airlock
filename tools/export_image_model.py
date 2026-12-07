#!/usr/bin/env python3
"""
Export DINOv2 ViT-S/14 to the ONNX file backend-clip loads.

    python3 tools/export_image_model.py [--out-dir <dir>] [--fp16] [--check]

documentation/specs/reverseImageSearch-spec.md section 4.3.

backend-clip runs onnxruntime and nothing else, so the conversion happens ONCE,
here, on a machine with torch and transformers:

    python3 -m venv /tmp/imgexport
    /tmp/imgexport/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
    /tmp/imgexport/bin/pip install transformers onnx onnxruntime
    /tmp/imgexport/bin/python tools/export_image_model.py

It writes, into systems/backend-clip/weights/ by default:

    dinov2_vits14.onnx    the model, opset 17, dynamic batch axis, 224 x 224 in,
                          the class token after the final layer norm out (384)
    dinov2_vits14.json    model id and revision, dims, resize/crop sizes,
                          mean/std, the SHA-256 of the ONNX file, versions

The service reads the JSON, so the model name it reports and the preprocessing
it applies come from this export rather than from constants that could drift.

WHY DINOv2 AND NOT CLIP: measured on 1,500 family photos (spec status block).
DINOv2 has no text tower, so search by words (spec section 13) needs another
model.

LICENCE: DINOv2 code and weights are Apache 2.0 (facebookresearch/dinov2
README, checked 2026-11-29). Ship the licence text with any copy of the ONNX
file. Record changes in documentation/specs/commercial-licensing-audit.md.
"""

import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.normpath(os.path.join(HERE, os.pardir, 'systems', 'backend-clip', 'weights'))

MODEL = 'facebook/dinov2-small'
IMAGE_FILE = 'dinov2_vits14.onnx'
META_FILE = 'dinov2_vits14.json'
RESIZE, SIDE = 256, 224                         # DINOv2's own evaluation transform
MEAN, STD = [0.485, 0.456, 0.406], [0.229, 0.224, 0.225]   # ImageNet


def _die(msg, code=2):
    print(f'error: {msg}', file=sys.stderr)
    sys.exit(code)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def export(out_dir, opset=17, fp16=False):
    try:
        import torch
        import transformers
        from transformers import AutoModel
    except ImportError as e:
        _die(f'{e}.\n\n  This needs torch and transformers; see the docstring.')

    print(f'loading {MODEL}')
    model = AutoModel.from_pretrained(MODEL).eval()
    revision = getattr(model.config, '_commit_hash', None)
    if not revision:
        try:
            from huggingface_hub import HfApi
            revision = HfApi().model_info(MODEL).sha
        except Exception:                      # offline: the SHA-256 still pins the file
            revision = 'unknown'

    class Tower(torch.nn.Module):
        """One input, one output: the class token after the final layer norm
        (pooler_output), NOT normalised - backend-clip normalises, so the graph
        stays the model's own."""

        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, pixel_values):
            return self.inner(pixel_values=pixel_values).pooler_output

    wrapped = Tower(model).eval()
    dummy = torch.randn(2, 3, SIDE, SIDE, dtype=torch.float32)
    with torch.no_grad():
        reference = wrapped(dummy).numpy()
    dims = int(reference.shape[-1])

    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, IMAGE_FILE)
    tmp = out + '.part'
    print(f'exporting opset {opset} -> {out}')
    kwargs = dict(
        input_names=['pixel_values'], output_names=['image_embeds'],
        # Batch only: the spatial size stays fixed at 224, so the position
        # embeddings are traced once at that size and never interpolated.
        dynamic_axes={'pixel_values': {0: 'batch'}, 'image_embeds': {0: 'batch'}},
        opset_version=opset, do_constant_folding=True)
    with torch.no_grad():
        # dynamo=False: the TorchScript exporter. torch 2.9+ defaults to the
        # dynamo one, which (measured 2026-11-29, torch 2.15) wrote the weights
        # to a second .data file and an opset-18 Split into an opset-17 graph
        # that onnxruntime refuses to load.
        try:
            torch.onnx.export(wrapped, dummy, tmp, dynamo=False, **kwargs)
        except TypeError:                      # torch before the dynamo flag
            torch.onnx.export(wrapped, dummy, tmp, **kwargs)
    # One self-contained file, whatever the exporter did.
    try:
        import onnx
        m = onnx.load(tmp)
        onnx.save(m, tmp, save_as_external_data=False)
        if os.path.exists(tmp + '.data'):
            os.remove(tmp + '.data')
    except ImportError:
        pass
    if fp16:
        try:
            import onnx
            from onnxconverter_common import float16
        except ImportError as e:
            _die(f'{e}: --fp16 needs onnx and onnxconverter-common')
        m = float16.convert_float_to_float16(onnx.load(tmp), keep_io_types=True)
        onnx.save(m, tmp)
    os.replace(tmp, out)

    diff = None
    try:
        import onnxruntime as ort
        got = ort.InferenceSession(out, providers=['CPUExecutionProvider']).run(
            None, {'pixel_values': dummy.numpy()})[0]
        diff = float(abs(got - reference).max())
        print(f'  ONNX against torch: max difference {diff:.2e}')
    except ImportError:
        pass

    meta = {
        'model': MODEL, 'pretrained': '', 'revision': revision, 'dims': dims,
        'resize': RESIZE, 'image_size': SIDE, 'mean': MEAN, 'std': STD,
        'precision': 'fp16' if fp16 else 'fp32', 'opset': opset,
        'files': {'image': {'name': IMAGE_FILE, 'sha256': _sha256(out),
                            'bytes': os.path.getsize(out)}},
        'licence': 'Apache-2.0',
        'onnx_vs_torch_max_diff': diff,
        'transformers_version': transformers.__version__,
        'torch_version': torch.__version__,
    }
    with open(os.path.join(out_dir, META_FILE), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print(f'wrote {out} ({os.path.getsize(out) / 1048576:.0f} MB) and {META_FILE}')
    return out


def check(out_dir):
    """The file loads, takes a batch, gives `dims` numbers, and is not a constant."""
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError as e:
        print(f'skipping check: {e}')
        return True
    path = os.path.join(out_dir, IMAGE_FILE)
    with open(os.path.join(out_dir, META_FILE), encoding='utf-8') as f:
        meta = json.load(f)
    s = ort.InferenceSession(path, providers=['CPUExecutionProvider'])
    inp = s.get_inputs()[0]
    side = meta['image_size']
    rng = np.random.default_rng(0)
    batch = rng.standard_normal((3, 3, side, side)).astype(np.float32)
    out = s.run(None, {inp.name: batch})[0]
    ok = out.shape == (3, meta['dims'])
    print(f'  input {inp.name} {inp.shape}; batch of 3 -> {out.shape}')
    if ok:
        v = out / np.linalg.norm(out, axis=1, keepdims=True)
        cos = float(v[0] @ v[1])
        print(f'  two random inputs: cosine {cos:+.4f}')
        ok = cos < 0.99999
    if meta['files']['image']['sha256'] != _sha256(path):
        print('  FAIL: the ONNX file does not match the SHA-256 in the JSON')
        ok = False
    print('  OK' if ok else '  NOT USABLE')
    return ok


def main():
    ap = argparse.ArgumentParser(description='Export DINOv2 ViT-S/14 for backend-clip.')
    ap.add_argument('--out-dir', default=DEFAULT_DIR)
    ap.add_argument('--opset', type=int, default=17)
    ap.add_argument('--fp16', action='store_true', help='half-size weights (measure first, §12)')
    ap.add_argument('--check', action='store_true', help='only check an existing export')
    args = ap.parse_args()
    if not args.check:
        export(args.out_dir, opset=args.opset, fp16=args.fp16)
    sys.exit(0 if check(args.out_dir) else 1)


if __name__ == '__main__':
    main()
