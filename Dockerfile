# The hub: `docker run -e A2A_HUB_URL=https://hub.example -v a2a-data:/data -p 8080:8080 IMAGE`
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN uv venv /opt/a2a && uv pip install --python /opt/a2a/bin/python ".[postgresql]"

FROM python:3.12-slim
RUN useradd --system --uid 10001 --home-dir /data a2a && mkdir /data && chown a2a /data
COPY --from=build /opt/a2a /opt/a2a
ENV PATH=/opt/a2a/bin:$PATH A2A_DATA_DIR=/data A2A_HOST=0.0.0.0 A2A_PORT=8080
USER a2a
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"]
ENTRYPOINT ["a2a-hub"]
CMD ["serve"]
