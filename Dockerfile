FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 formats \
    && useradd --uid 10001 --gid formats --no-create-home formats \
    && mkdir /data && chown formats:formats /data
COPY formats ./formats
COPY public/formats ./public/formats
USER 10001:10001
CMD ["uvicorn", "formats.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
ARG FORMATS_REVISION=development
LABEL org.opencontainers.image.revision=$FORMATS_REVISION

FROM runtime AS test
USER root
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
USER 10001:10001
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
