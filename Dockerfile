# ─────────────────────────────────────────────────────────────────────────────
# tecnobot — Dockerfile
#
# Build:  docker build -t tecnobot .
# Run:    docker run -p 5000:5000 -v tecnobot_data:/app/instance tecnobot
# ─────────────────────────────────────────────────────────────────────────────

FROM python:3.12-slim

# ── System dependencies ───────────────────────────────────────────────────────
# WeasyPrint requires cairo/pango; Playwright requires Chromium deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    # WeasyPrint
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf2.0-0 \
    libffi-dev \
    shared-mime-info \
    # Playwright / Chromium
    libnss3 \
    libnspr4 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libcups2 \
    libdrm2 \
    libxkbcommon0 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxrandr2 \
    libgbm1 \
    libasound2 \
    libpangoft2-1.0-0 \
    fonts-liberation \
    # curl_cffi build deps
    curl \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Python dependencies ───────────────────────────────────────────────────────
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright Chromium (needed for LinkedIn Easy Apply / Tecnoempleo apply)
RUN playwright install chromium --with-deps 2>/dev/null || playwright install chromium

# ── Application code ──────────────────────────────────────────────────────────
COPY . .

# SQLite DB lives in /app/instance — mount a volume here for persistence
VOLUME ["/app/instance"]

EXPOSE 5000

# Use run.py to avoid the double-import issue documented in run.py itself
CMD ["python", "run.py"]
