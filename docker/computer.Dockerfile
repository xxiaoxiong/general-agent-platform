# 平台定制 Computer Sandbox（AIO Daemon + workspace-agent）
#
# 设计：
# - 以 AIO 官方镜像为基座，保留其 Daemon / Chromium / 桌面组件；
# - 追加平台 workspace-agent，第一阶段继续承载命令 / 文件 / Service；
# - 构建期创建 gem(1000)，最终以非 root 运行；不引入 privileged / seccomp=unconfined；
# - 原始 ENTRYPOINT / CMD 由 docker/build-computer.sh 从基础镜像读取后以 Build Arg 注入，
#   由 /opt/gap/entrypoint.py 先启动 workspace-agent，再 exec 原进程。
# 构建上下文必须是 ``docker/sandbox/``（不是 ``docker/sandbox/computer/``）：
#   docker build -f docker/computer.Dockerfile -t <tag> docker/sandbox
# 或直接使用 docker/build-computer.sh（自动注入原始 Entrypoint / CMD）。
ARG AIO_IMAGE=ghcr.io/agent-infra/sandbox:1.11.0
FROM ${AIO_IMAGE}

USER root
ARG AIO_ENTRYPOINT='["/opt/gem/run.sh"]'
ARG AIO_CMD="[]"
ARG AIO_USER="1000"
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
ENV GAP_AIO_ENTRYPOINT=${AIO_ENTRYPOINT} \
    GAP_AIO_CMD=${AIO_CMD} \
    COMPUTER_BROWSER_CDP_URL=http://127.0.0.1:9222 \
    BROWSER_SERVICE_PORT=9300 \
    BROWSER_DOWNLOAD_DIR=/workspace/browser-downloads \
    BROWSER_UPLOAD_DIR=/workspace/uploads \
    BROWSER_KEEP_DOWNLOADS=1

COPY workspace_agent.py /opt/workspace-agent/workspace_agent.py
COPY computer/entrypoint.py /opt/gap/entrypoint.py
COPY computer/healthcheck.sh /opt/gap/healthcheck.sh
COPY computer/browser_service_run.py /opt/gap/browser_service/run.py
# 由 docker/build-computer.sh 在构建前从 backend/app/browser_service 同步（避免复制源码进仓库）
COPY computer/_browser_service /opt/gap/browser_service/browser_service

# 浏览器自动化服务：只安装 Playwright Python 驱动，不下载它自带的浏览器；
# 运行时通过 CDP 连接 AIO 在容器内启动的 Chromium。
RUN python3 -m pip install --no-cache-dir -i "${PIP_INDEX_URL}" playwright==1.65.2

# PoC 结论：官方 entrypoint 在运行时执行 groupadd/useradd 会因 CapDrop=ALL 失败，
# 且 root 运行不满足平台非 root 基线。在构建期预创建 gem 用户与可写目录，
# 使运行期不再需要组/用户管理能力；仍由 build.sh 决定最终 USER。
#
# 此外 AIO 1.11.0 的 gem.sh / supervisord 假定以 root 完成若干 chown 与降权：
# 运行期以 gem(1000) 启动时这些步骤必然失败，因此在镜像内做最小化适配：
# - 需要写入的目录（/opt/gem 配置生成、/var/lib/aio-sandbox、nginx 日志/temp）预置为 gem 所有；
# - 仅将“chown 到 root/nobody”的语句改到当前用户，不改变服务监听与隔离边界；
# - supervisord 主进程与 nginx program 从 root 改为 ENV_USER，避免非 root 下无法 setuid。
RUN set -eux; \
    if ! getent group gem >/dev/null 2>&1; then groupadd -g 1000 gem; fi; \
    if ! getent passwd gem >/dev/null 2>&1; then \
        useradd -u 1000 -g 1000 -m -d /home/gem -s /bin/bash gem; \
    fi; \
    mkdir -p /opt/gap/logs /var/log/gem /var/run/gem \
        /home/gem/.config /home/gem/.cache /home/gem/.local \
        /workspace/browser-downloads /workspace/uploads \
        /var/lib/aio-sandbox/nginx /var/lib/nginx /var/log/nginx /opt/jupyter \
        /etc/browser/policies/managed; \
    for policy in url_filter.json file_selection_dialogs.json; do \
        target="/etc/browser/policies/managed/${policy}"; \
        [ -f "${target}" ] || echo '{}' > "${target}"; \
    done; \
    chown -R 1000:1000 /var/log/gem /var/run/gem /home/gem /workspace \
        /opt/gem /opt/aio /opt/jupyter /var/lib/aio-sandbox /var/lib/nginx /var/log/nginx \
        /etc/browser/policies/managed; \
    sed -i 's/\r$//' /opt/workspace-agent/workspace_agent.py \
        /opt/gap/entrypoint.py /opt/gap/healthcheck.sh; \
    chmod 0755 /opt/workspace-agent/workspace_agent.py \
        /opt/gap/entrypoint.py /opt/gap/healthcheck.sh; \
    sed -i \
        -e 's|chown "root:${USER}"|chown "${USER}:${USER}"|g' \
        -e 's|chown nobody:root|chown "${USER}:${USER}"|g' \
        -e 's|chown nobody /var/lib/nginx|chown "${USER}" /var/lib/nginx|g' \
        -e 's|su - $USER -c "|bash -c "|' \
        /opt/gem/gem.sh; \
    sed -i \
        -e 's|^user=root$|user=%(ENV_USER)s|' \
        -e 's|chown=root:%(ENV_USER)s|chown=%(ENV_USER)s:%(ENV_USER)s|' \
        /opt/gem/supervisord.conf; \
    sed -i 's|^user=root$|user=%(ENV_USER)s|' /opt/gem/supervisord/nginx.conf; \
    sed -i 's|^user www-data;|# user www-data;|' /etc/nginx/nginx.conf; \
    sed -i 's|        os.initgroups(username, gid)|        if os.geteuid() == uid and os.getegid() == gid:\n            return\n        os.initgroups(username, gid)|' \
        /opt/gem/browser-supervisor.py; \
    sed -i 's|    os.chown(tmp_path, 0, gid)|    os.chown(tmp_path, os.geteuid(), gid)|' \
        /opt/gem/browser-supervisor.py

ENV BROWSER_DOWNLOAD_DIR=/workspace/browser-downloads

# 构建期已创建 gem(1000) 并预置 /workspace；Runner 挂载 Volume 时 Docker 会按
# 镜像目录属主初始化空 Volume。最终 USER 由 build.sh 从基础镜像推导（空则 1000:1000）。
USER ${AIO_USER}
WORKDIR /workspace
EXPOSE 8080 19999

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD /opt/gap/healthcheck.sh

ENTRYPOINT ["python3", "/opt/gap/entrypoint.py"]
