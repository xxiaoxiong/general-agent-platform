# DeepEval Evaluation Runtime 交付说明

日期：2026-12-03  
任务书：`docs/General-Agent-Platform-DeepEval-Evaluation-Runtime-Taskbook.md`  
基线：`main`（实现前最新提交 `d5189a8`；任务书审查基线 `a29f2e9`）

## 1. 交付范围

| Phase | 状态 | 说明 |
| --- | --- | --- |
| Phase 0 集成 PoC / 兼容性审计 | 已完成代码与兼容验证 | DeepEval 4.3.7 可导入；真实 `a_measure` 通过 mock Judge 验证；依赖冲突已隔离 |
| Phase 1 Engine 与 Trace Runtime | 已完成 | Registry / Context / Result / DeepEval / Platform / Custom / Trace / Profile / 编排器 |
| Phase 2 指标体系与确定性验收 | 已完成 | TaskCompletion、StepEfficiency、Plan、Tool、RAG、Conversation、6 个自定义指标、Project Receipt、Quality Gate |
| Phase 3 数据模型 / API / 统计 | 已完成 | MetricProfile/Version、EvalTrace、Grade 扩展、Run 扩展、API、pass@k 等保留 |
| Phase 4 Evaluation UI | 已完成 | Profile 管理、Campaign 配置、Metric Grade、结构化 Trace Tree、指标聚合展示 |
| Phase 5 新旧迁移 | 已完成代码与回滚验证 | legacy / shadow / deepeval 三模式；默认 legacy；迁移升级/回滚通过 |
| Phase 6 回归与 Evolution | 复用既有闭环 | 失败 Trial → 回归用例、Evolution 排除 Evaluation Run、版本对比保留 |

## 2. 主要修改文件

新增：

- `backend/requirements-evaluation.txt`
- `backend/alembic/versions/200e5a4725cf_eval_runtime.py`
- `backend/app/services/evaluation/engines/`（base / registry / deepeval / platform / custom）
- `backend/app/services/evaluation/adapters/`（compat / llm / trace / test_case / dataset / callback）
- `backend/app/services/evaluation/profiles/`（schema / builtin / resolver）
- `backend/app/services/evaluation/quality_gate.py`
- `backend/app/services/evaluation/result_normalizer.py`
- `backend/app/services/evaluation/orchestrator.py`
- `backend/tests/test_evaluation_runtime.py`
- `frontend/src/views/system/evaluation/EvalMetricProfilesPanel.vue`
- `docs/DeepEval-Evaluation-Runtime-Architecture.md`
- `docs/DeepEval-Evaluation-Runtime-Migration-Rollback.md`

修改：

- `backend/app/models/evaluation.py`、`backend/app/models/__init__.py`
- `backend/app/services/evaluation/runner.py`
- `backend/app/services/evaluation/capabilities.py`
- `backend/app/services/evaluation/judge.py`（标注 Legacy Adapter）
- `backend/app/services/agent_runtime/service/stream.py`（Evaluation-only 可选 Callback）
- `backend/app/api/ops/evaluation.py`
- `backend/app/core/config.py`、`.env.example`、`docker/.env.example`
- `docker/backend.Dockerfile`
- `frontend/src/api/evaluation.ts`、`Evaluation.vue`、`EvalRunsPanel.vue`、`EvalItemDialog.vue`
- `backend/tests/test_evaluation_api_v2.py`

## 3. 验证结果

后端：

```bash
cd backend
python -m pytest -q
# 1521 passed, 14 skipped（MySQL/Docker/Chromium/FFmpeg/LibreOffice 环境相关跳过）
```

评测专项：

```bash
python -m pytest tests/test_evaluation_runtime.py \
  tests/test_evaluation_module.py tests/test_evaluation_v2.py \
  tests/test_evaluation_api_v2.py tests/test_project_verifier.py -q
# 126 passed
```

前端：

```bash
cd frontend
npm run build
# ✓ built
```

依赖：

```bash
pip install -r backend/requirements-evaluation.txt
pip check
# No broken requirements found.
```

迁移：

```bash
cd backend
python -m alembic upgrade head
python -m alembic downgrade -1
python -m alembic current
# 升级到 200e5a4725cf；回滚到 c3d4e5f6a7b2
```

Dockerfile：

```bash
docker build --check -f docker/backend.Dockerfile .
# Check complete, no warnings found.
```

Docker 实际运行验证（2026-12-04）：

- 当前环境 HuggingFace 预下载网络不可达，`docker compose build backend` 在 fastembed 模型缓存步骤失败（与本次代码改动无关）；
- 使用**已有 backend 镜像叠加 `requirements-evaluation.txt` + 本次代码**构建验证镜像（工作区 `docker/backend.Dockerfile` 未改，干净环境仍可直接构建）；
- `ai_plat_backend` 已重启并运行新镜像：`/api/health` 返回 `{"status":"ok"}`；
- 容器内 `deepeval 4.3.7` 导入成功，`version_matches_pin=True`；
- 容器内运行 `tests/test_evaluation_runtime.py`：`13 passed`；
- `GET /api/v2/evaluation/metric-profiles` 返回 8 个内置 Profile；
- 前端镜像已重建并重启：`http://127.0.0.1/` 返回 200，产物中包含“指标档案”页面。

存量 dev 库修复：该库曾被 `init_db` 提前建表，但 Alembic 版本停留在 `f7a8b9c0d1e2`，导致旧迁移重复加列。处理方式：补齐 `conversation_memory_settings` 缺失字段 → `alembic stamp b2c3d4e5f6a1` → 清理空的 DeepEval 新表 → `alembic upgrade head`，最终升级到 `200e5a4725cf` 并成功启动。该修复仅针对既有 dev 库；全新库直接 `alembic upgrade head` 即可。

## 4. 依赖冲突与处理

DeepEval 4.3.7 要求 `click<8.4`；项目现有 `huggingface-hub 1.33.0` 要求 `click>=8.4.2`。

处理：

- 锁定 `huggingface-hub==0.36.2`（fastembed 约束 `>=0.20,<2.0` 仍满足）；
- 锁定 `click==8.3.3`；
- 未升级 LangGraph / LangChain / Pydantic / OpenTelemetry / Langfuse；
- `pip check` 通过。

## 5. 遗留风险与上线前动作

1. **Threshold 未校准**：内置 LLM 指标默认 `threshold=null`，不会作为硬门禁。上线前必须建立人工审核集，按 Profile / Task Type / 复杂度分层校准后再发布 Profile 版本。
2. **真实内网 Judge 未在本机执行**：测试使用 mock Judge 响应验证了真实 DeepEval `a_measure` 链路；上线前需配置 `EVALUATION_JUDGE_MODEL_CONFIG_ID` 并跑 12 个 PoC 场景。
3. **原生 DeepEval Callback 默认关闭**：主路径为平台事件账本；若启用 `EVALUATION_DEEPEVAL_CALLBACK_ENABLED=true`，需先确认内网 OTLP 端点可控，禁止未授权外传。
4. **E2E 环境依赖**：Coding / Browser E2E 需要 Docker、Node、Chromium、MySQL 等环境，相关用例在缺少环境时会跳过。
5. **旧 Judge 保留**：未删除旧路径，`legacy` 可直接回滚；正式下线前需完成 shadow 对照与回滚演练。

## 6. 回滚

- 引擎回滚：`EVALUATION_ENGINE_MODE=legacy`（不删数据）。
- 数据库回滚：`python -m alembic downgrade -1`（会删除新表/字段，先备份）。
- 详细步骤见 `docs/DeepEval-Evaluation-Runtime-Migration-Rollback.md`。
