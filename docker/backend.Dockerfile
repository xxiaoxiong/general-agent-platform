# 构建上下文为仓库根目录（compose: context: ..），docker/ 目录集中存放部署文件
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    default-libmysqlclient-dev \
    pkg-config \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt backend/requirements-evaluation.txt .
# PIP_INDEX_URL 可在构建时覆盖（compose 构建参数默认使用国内镜像加速）
ARG PIP_INDEX_URL=https://pypi.org/simple
# Evaluation Runtime：在 Backend 依赖之上固定 DeepEval 4.3.7；
# requirements-evaluation.txt 内含兼容性锁定（huggingface-hub / click），
# 避免升级 LangGraph / LangChain / Pydantic / OpenTelemetry / Langfuse。
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} -r requirements-evaluation.txt \
    && pip check

# Knowledge RAG：预下载中文 Embedding 模型（运行时不再依赖外网；离线部署必需）
ARG HF_ENDPOINT=https://huggingface.co
ENV HF_ENDPOINT=${HF_ENDPOINT}
ENV FASTEMBED_CACHE_PATH=/opt/fastembed
RUN mkdir -p /opt/fastembed \
    && python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='BAAI/bge-small-zh-v1.5'); print('embedding model cached')"

# 语音转写网关使用 CPU 解码校验录音时长。
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Word 预览按原版式渲染并提供中文字体回退。
RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends libreoffice-writer fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# 工程验收使用 Node 解析 JavaScript 源码，不运行生成的项目。
RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

COPY backend/ /app/
COPY docker/backend-entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh \
    && mkdir -p /app/data/uploads /app/data/chroma

EXPOSE 8000

# 启动入口 entrypoint.sh：先执行 alembic upgrade head（失败即退出），再启动
# Uvicorn 多 Worker。多 Worker 必须共享 PostgreSQL Checkpointer
# （AGENT_CHECKPOINT_DSN=postgresql://...，由 compose 注入，禁止 memory）。
CMD ["/app/entrypoint.sh"]
