# The backend image for the cloud machine: backend/Dockerfile, plus gunicorn to serve the API
# and the cloud settings. Built from the repo root (deploy/compose.yml). Keep the first part
# in step with backend/Dockerfile.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
# Debian's ffmpeg can draw text and subtitles (drawtext, subtitles); DejaVu is the font it
# draws them in.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
ENV UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers WORDS_PAGE_CHROMIUM=/usr/local/bin/words-page-chromium
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev
RUN playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --user-group --create-home words-page
COPY --chmod=755 backend/chromium-sandbox.sh /usr/local/bin/words-page-chromium
# The sharpening model's weights (backend/jobs/sharpen.py): Real-ESRGAN's RealESRGAN_x2plus,
# BSD 3-Clause. The build fails if the file is not the one we chose.
RUN python -c "import hashlib, pathlib, urllib.request; \
url = 'https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth'; \
data = urllib.request.urlopen(url, timeout=300).read(); \
digest = hashlib.sha256(data).hexdigest(); \
assert digest == '49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb', digest; \
path = pathlib.Path('/opt/models/RealESRGAN_x2plus.pth'); \
path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)"
# The cut-out model's weights (backend/jobs/product_cut_out.py): BiRefNet general lite, MIT,
# from rembg's releases. The build fails if the file is not the one we chose.
RUN python -c "import hashlib, pathlib, urllib.request; \
url = 'https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx'; \
data = urllib.request.urlopen(url, timeout=300).read(); \
digest = hashlib.sha256(data).hexdigest(); \
assert digest == '5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333', digest; \
pathlib.Path('/opt/models/birefnet-general-lite.onnx').write_bytes(data)"
RUN uv pip install gunicorn==23.0.0
# Compile librosa's beat tracking once here, so worker processes only read its cache:
# processes compiling it at once can write a broken cache that crashes them (jobs/beat_tracking.py).
# Only the files it imports come first, so a code change elsewhere doesn't compile it again
# (about 18 s of every deploy).
COPY backend/jobs/__init__.py backend/jobs/music_audio.py backend/jobs/beat_tracking.py jobs/
RUN python -m jobs.beat_tracking

# Python's compiled files, for everything installed. Without them every new container compiles all
# it loads, and on a quiet deploy requests wait for that twice (the database changes, the new
# backend). A package may hold a file that doesn't compile and is never loaded.
RUN python -m compileall -q -j 0 .venv /usr/local/lib/python3.14 > /dev/null 2>&1 || true
COPY backend/ .
COPY deploy/cloud_settings.py adforge/cloud_settings.py
RUN python -m compileall -q -j 0 -x '\.venv' .

COPY docs/h3-limits.md docs/h3-limits.md
COPY docs/limitations.md docs/limitations.md
COPY docs/playbooks/ docs/playbooks/
