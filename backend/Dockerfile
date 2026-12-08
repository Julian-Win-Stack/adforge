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
RUN uv sync --frozen --no-install-project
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
COPY backend/ .
COPY docs/h3-limits.md docs/h3-limits.md
COPY docs/limitations.md docs/limitations.md
COPY docs/playbooks/ docs/playbooks/
