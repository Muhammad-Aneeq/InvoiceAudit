# InvoiceAudit development image.
#
# Exists because the target host has no system Python and WeasyPrint needs
# native Pango/Cairo libraries (spec NFR-11). Development-environment only —
# this is not a deployment artifact (spec non-goal #10).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

# WeasyPrint native dependencies + fonts.
#
# The fonts are load-bearing, not cosmetic: WeasyPrint silently falls back to
# whatever is installed, so a missing font changes every template's text
# metrics and makes generated invoices irreproducible across machines. That
# would break FR-9.6 (reproducible eval runs) in a way that is very hard to
# notice after the fact.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz0b \
        libfribidi0 \
        libcairo2 \
        libgdk-pixbuf-2.0-0 \
        shared-mime-info \
        fonts-dejavu \
        fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /workspace

# Dependency layer, cached independently of source edits.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project --extra dataset --extra ui

# Source last, so an edit invalidates only this layer.
COPY src/ ./src/
COPY tests/ ./tests/
RUN uv sync --frozen --extra dataset --extra ui

CMD ["python", "-c", "import invoiceaudit; print('invoiceaudit ready')"]
