FROM python:3.12.16-slim
WORKDIR /app
# Dependencies come from the hash-pinned lock file (P9.2 review M7): pip refuses any file whose hash differs.
# Regenerate with `make lock`. The project itself is installed without dependencies so `services` is importable
# in isolated mode (the PDF parser child runs `python -I`).
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock
COPY . .
RUN pip install --no-cache-dir --no-deps . && mkdir -p /app/var/docs /app/var/snapshots && useradd --no-create-home --uid 10001 app && chown -R app /app
USER app
