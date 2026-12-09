FROM python:3.12.16-slim
WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir "pydantic>=2.7" "duckdb>=1.0" "pyarrow>=15" "pyyaml>=6" "fastapi>=0.110" \
    "httpx>=0.27" "uvicorn>=0.29" "temporalio>=1.7"
COPY . .
RUN useradd --no-create-home --uid 10001 app && chown -R app /app
USER app
