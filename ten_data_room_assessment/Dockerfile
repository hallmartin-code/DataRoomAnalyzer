# TEN Capital — Data Room Assessment (Streamlit) container for Railway or any Docker host.
FROM python:3.13-slim

# LibreOffice is only used to convert legacy .ppt and .doc uploads. It adds ~450 MB to the image.
# Build with --build-arg INSTALL_LIBREOFFICE=false to leave it out; .ppt/.doc uploads are then rejected
# with a message asking for PDF, PPTX or DOCX. (.xls is read without LibreOffice.)
ARG INSTALL_LIBREOFFICE=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOSTED=true \
    HOME=/home/app

RUN if [ "$INSTALL_LIBREOFFICE" = "true" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends libreoffice-impress libreoffice-writer fonts-dejavu-core \
        && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# Branded title, favicon and loading screen in Streamlit's page shell (replaces the blank "Streamlit" page
# shown while the app's JavaScript loads). Never fails the build.
RUN python scripts/brand_loading_screen.py
RUN useradd --create-home --uid 1000 app && mkdir -p output && chown -R app:app /app
USER app

EXPOSE 8501
# Railway injects PORT; default to 8501 elsewhere.
CMD streamlit run app.py \
    --server.port="${PORT:-8501}" \
    --server.address=0.0.0.0 \
    --server.headless=true \
    --browser.gatherUsageStats=false
