FROM python:3.12-slim

LABEL io.modelcontextprotocol.server.name="io.github.ase-128/relevance-searcher"
LABEL org.opencontainers.image.source="https://github.com/ASE-128/Relevance-Searcher"

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_TRANSPORT=streamable-http \
    MCP_HTTP_HOST=0.0.0.0 \
    MCP_HTTP_PORT=8000 \
    SEARXNG_AUTOSTART=0 \
    SEARXNG_URL=http://host.docker.internal:8888

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 仅复制服务运行所需源码与 Web 静态资源；容器内通过 SEARXNG_URL 连接外部 SearXNG
# 默认启动 MCP streamable-http；运行 Web 页面服务时覆盖命令为：python web_server.py（建议配 -e WEB_PORT=8000 复用健康检查）
COPY *.py /app/
COPY web_static/ /app/web_static/
COPY scripts/check_entry.py /app/scripts/check_entry.py

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)" || exit 1

CMD ["python", "server.py"]
