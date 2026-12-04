FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

WORKDIR /app

# card d77bc90f item (a) / PR200 F-1: browser-use 0.13 telemetry defaults ON
# (PostHog egress + cloud sync) — disable for production.
ENV ANONYMIZED_TELEMETRY=false
ENV BROWSER_USE_CLOUD_SYNC=false

# Install system dependencies; upgrade base packages first to pick up
# security patches (perl-base CVE-2026-13221 / CVE-2026-42496 / CVE-2026-8376)
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies (as root, before switching user)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Create non-root user and set up permissions
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --ingroup appgroup appuser && \
    chown -R appuser:appgroup /app

ENV HOME=/app

USER appuser

# Copy the rest of the application
COPY --chown=appuser:appgroup . .

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]