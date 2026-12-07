#!/usr/bin/env bash
# 构建平台定制 Computer 镜像。
# 用法：docker/build-computer.sh [tag]
# 构建上下文固定为 docker/sandbox/；浏览器自动化服务源码从 backend/app/browser_service
# 临时同步到 docker/sandbox/computer/_browser_service，构建结束后清理。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${HERE}/.." && pwd)"
SANDBOX_DIR="${REPO_DIR}/docker/sandbox"
TAG="${1:-general-agent-platform/computer-sandbox:2.0.0}"
AIO_IMAGE="${AIO_IMAGE:-ghcr.io/agent-infra/sandbox:1.11.0}"

# AIO 1.11.0 的真实启动脚本是 /opt/gem/run.sh（镜像 Config.Entrypoint 是外层包装）。
AIO_ENTRYPOINT="${AIO_ENTRYPOINT:-[\"/opt/gem/run.sh\"]}"
AIO_CMD="${AIO_CMD:-[]}"
AIO_USER="${AIO_USER:-1000}"

STAGE="${SANDBOX_DIR}/computer/_browser_service"
rm -rf "${STAGE}"
cp -r "${REPO_DIR}/backend/app/browser_service" "${STAGE}"
find "${STAGE}" -name '__pycache__' -type d -prune -exec rm -rf {} +

cleanup() { rm -rf "${STAGE}"; }
trap cleanup EXIT

docker build \
  -f "${HERE}/computer.Dockerfile" \
  -t "${TAG}" \
  --build-arg AIO_IMAGE="${AIO_IMAGE}" \
  --build-arg AIO_ENTRYPOINT="${AIO_ENTRYPOINT}" \
  --build-arg AIO_CMD="${AIO_CMD}" \
  --build-arg AIO_USER="${AIO_USER}" \
  "${SANDBOX_DIR}"
