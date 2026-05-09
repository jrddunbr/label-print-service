FROM python:3.12-slim AS ptouch-build

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    gettext \
    git \
    libgd-dev \
    libusb-1.0-0-dev \
    pkg-config \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY ptouch-print ./ptouch-print

RUN cmake -S ptouch-print -B ptouch-print/build-docker \
 && cmake --build ptouch-print/build-docker


FROM python:3.12-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PTOUCH_PRINT_BIN=/app/ptouch-print/build-docker/ptouch-print

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgd3 \
    libusb-1.0-0 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md app.py gunicorn.conf.py ./
COPY service ./service
COPY tests ./tests
COPY ptouch-print/labels ./ptouch-print/labels
COPY --from=ptouch-build /build/ptouch-print/build-docker ./ptouch-print/build-docker

RUN pip install --no-cache-dir .

EXPOSE 18763

CMD ["gunicorn", "--config", "gunicorn.conf.py", "app:app"]
