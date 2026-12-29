FROM python:3.12-slim-bookworm

ARG INSTALL_EPSONSCAN2=1
ARG EPSONSCAN2_URL="https://download3.ebz.epson.net/dsc/f/03/00/17/08/12/9f3fec0ae80aa5c36f5170377ebcc38c93251e23/epsonscan2-bundle-6.7.80.0.x86_64.deb.tar.gz"
ARG INSTALL_ORIENT_MODEL=1
ARG ORIENT_MODEL_URL="https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection/resolve/main/orientation_model_v2_0.9882.onnx"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STYKOWKA_HOST=0.0.0.0 \
    STYKOWKA_PORT=8080 \
    STYKOWKA_DATA_DIR=/data \
    STYKOWKA_ORIENT_MODEL_PATH=/app/models/orientation_model_v2_0.9882.onnx

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libglib2.0-0 \
        libjpeg62-turbo \
        libpng16-16 \
        libqt5core5a \
        libqt5gui5 \
        libqt5network5 \
        libqt5widgets5 \
        libtiff6 \
        libudev1 \
        libusb-1.0-0 \
        sane-utils \
        udev \
        zlib1g \
    && if [ "$INSTALL_EPSONSCAN2" = "1" ]; then \
        mkdir -p /tmp/epson && \
        curl -fsSL -o /tmp/epson/bundle.tar.gz "$EPSONSCAN2_URL" && \
        tar -xzf /tmp/epson/bundle.tar.gz -C /tmp/epson && \
        apt-get install -y --no-install-recommends \
            /tmp/epson/epsonscan2-bundle-*/core/*.deb \
            /tmp/epson/epsonscan2-bundle-*/plugins/*.deb && \
        rm -rf /tmp/epson; \
    fi \
    && if [ "$INSTALL_ORIENT_MODEL" = "1" ]; then \
        mkdir -p /app/models && \
        curl -fsSL -o /app/models/orientation_model_v2_0.9882.onnx "$ORIENT_MODEL_URL"; \
    fi \
    && sed -i 's/^v4l$/#v4l/' /etc/sane.d/dll.conf \
    && rm -rf /var/lib/apt/lists/*

# Keep only epsonscan2 enabled in SANE when bundled, cutting `scanimage -L` from ~6s to ~0.24s.
RUN if [ "$INSTALL_EPSONSCAN2" = "1" ]; then \
        printf '# Disabled unused backends so SANE only probes epsonscan2 (via /etc/sane.d/dll.d/epsonscan2)\n' > /etc/sane.d/dll.conf; \
    fi

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir .

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/api/status >/dev/null || exit 1

CMD ["stykowka"]
