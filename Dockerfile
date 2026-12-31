FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CREW_DATA=/data CREW_BIND=0.0.0.0 CREW_PORT=8874
WORKDIR /srv/crew
COPY requirements.txt ./
RUN python -m pip install --no-deps --only-binary=:all: --require-hashes -r requirements.txt \
 && python -m pip check \
 && groupadd --gid 10021 crew \
 && useradd --no-create-home --home-dir /srv/crew --uid 10021 --gid 10021 --shell /usr/sbin/nologin crew \
 && install -d -m 0700 -o crew -g crew /data
COPY board/ ./board/
COPY agents/ ./agents/
COPY sync/__init__.py sync/model.py sync/schema.py ./sync/
COPY web/ ./web/
USER 10021:10021
VOLUME ["/data"]
EXPOSE 8874
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --start-interval=2s --retries=3 \
  CMD ["python", "-c", "import json,urllib.request as u; assert json.load(u.urlopen('http://127.0.0.1:8874/crew/healthz',timeout=3))['ok']"]
STOPSIGNAL SIGTERM
CMD ["python","-m","board"]
