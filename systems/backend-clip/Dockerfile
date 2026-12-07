FROM docker.io/library/python:3.12-slim

WORKDIR /app

# ── Python dependencies ───────────────────────────────────────────────────────
# No torch: the image model (DINOv2 ViT-S/14) is ONNX, exported once by
# tools/export_image_model.py, and runs under onnxruntime - the backend-pets pattern.
# See documentation/specs/reverseImageSearch-spec.md section 4.
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r ./requirements.txt

# ── Application source ────────────────────────────────────────────────────────
COPY app.py ./

EXPOSE 5007

# The weights are NOT baked in: start-podman.sh bind-mounts them at
# /app/weights, so an 88 MB model is not in every image layer.
RUN addgroup --gid 1000 appgroup && \
    adduser --uid 1000 --gid 1000 --disabled-password --gecos "" appuser && \
    mkdir -p /app/weights && \
    chown -R appuser:appgroup /app

USER appuser

ENV PYTHONUNBUFFERED=1
ENV CLIP_WEIGHTS_DIR=/app/weights

# One worker, threads: each worker would hold its own copy of the model, and
# CLIP_CONCURRENCY already bounds how many inferences run at once.
CMD ["sh", "-c", "exec gunicorn --workers=1 --threads=${CLIP_THREADS_HTTP:-4} \
     --timeout=180 --graceful-timeout=30 --bind=0.0.0.0:5007 app:app"]
