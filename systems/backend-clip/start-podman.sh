#!/usr/bin/env bash
# Build and run the backend-clip container with podman.
#
# Usage:
#   ./start-podman.sh          # build (if needed) and run
#   ./start-podman.sh --build  # force rebuild before running
#
# documentation/specs/reverseImageSearch-spec.md section 4.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# shellcheck disable=SC1091
source "$SCRIPT_DIR/../../deploy/airlock-env.sh"

if [[ "${1:-}" == "--build" ]] || ! podman image exists backend-clip 2>/dev/null; then
  echo "Building backend-clip image..."
  airlock_prepare_build
  podman build \
    --ignorefile "$SCRIPT_DIR/.dockerignore" \
    -f "$SCRIPT_DIR/Dockerfile" \
    -t backend-clip \
    "$SCRIPT_DIR"
fi

mkdir -p "$SCRIPT_DIR/weights"

# How many inferences at once and how many cores each uses. Defaults are in
# app.py; deploy/airlock.env is where a host overrides them. Passed explicitly
# so `podman play kube` and this script agree - test_pod_manifests.py checks.
CONCURRENCY="${CLIP_CONCURRENCY:-2}"
ORT_THREADS="${CLIP_ORT_THREADS:-4}"

echo "Starting backend-clip on http://localhost:5007 (${CONCURRENCY} at once, ${ORT_THREADS} threads each)"
for m in dinov2_vits14.onnx dinov2_vits14.json; do
  [[ -s "$SCRIPT_DIR/weights/$m" ]] || \
    echo "  ! weights/$m is missing - /embed will answer 503. tools/export_image_model.py" >&2
done

podman run ${AIRLOCK_DETACH_FLAG} --rm --replace --name backend-clip -p 5007:5007 \
  ${AIRLOCK_USERNS} \
  -v "${SCRIPT_DIR}/weights":/app/weights:z \
  -e CLIP_CONCURRENCY="$CONCURRENCY" \
  -e CLIP_ORT_THREADS="$ORT_THREADS" \
  backend-clip
