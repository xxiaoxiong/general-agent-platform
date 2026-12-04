# DeepEval Evaluation Runtime 迁移与回滚手册

版本：v1.0（2026-12-03）  
数据库迁移：`backend/alembic/versions/200e5a4725cf_eval_runtime.py`  
前序 head：`c3d4e5f6a7b2`

## 1. 数据库变更

新增表：

- `eval_metric_profiles`：Profile 身份、适用任务、内置标记；
- `eval_metric_profile_versions`：Profile 版本快照、digest、发布时间；
- `eval_traces`：Trial 执行 Trace（run / trial，来源、版本、脱敏状态、digest）。

扩展表：

- `eval_runs`：`metric_profile_id`、`metric_profile_version_id`、`engine_mode`；
- `eval_grades`：`engine`、`engine_version`、`metric_key`、`metric_version`、`threshold`、`latency_ms`、`trace_id`、`profile_version_id`。

兼容性原则：

- 不清空历史数据；旧 Campaign 的 `metric_profile_version_id` 为空时，执行期按任务类型解析内置 Profile 并补记；
- 旧 Grade（verifier / judge / manual）与新 Grade（kind=metric）分开保存；
- 历史 Campaign 的 environment 快照不被新 Profile 覆盖；
- `score` 旧字段 0~10 仅从唯一 primary 指标做兼容映射；独立 Metric Grade 原样保存 0~1。

## 2. 升级步骤

```bash
cd backend
pip install -r requirements-evaluation.txt
pip check
python -m alembic upgrade head
```

验证：

```bash
python -m alembic current        # 应为 200e5a4725cf (head)
python -c "import deepeval; print(deepeval.__version__)"   # 4.3.7
```

首批灰度建议：

1. 保持 `EVALUATION_ENGINE_MODE=legacy`，确认现有 Campaign 行为不变；
2. 切到 `shadow`，新旧并行评分、只采用旧结果；观察 `EvalGrade(kind=metric)` 分数、错误率、耗时；
3. 建立人工审核校准集，按 Profile / Task Type / 复杂度分层确定 Threshold；
4. 切到 `deepeval`，验证必需指标 + 确定性硬门禁 + Quality Gate；
5. 保留 `legacy` 作为回滚路径，稳定后再评估下线旧 Judge。

单 Campaign 也可通过创建参数覆盖：

```json
{
  "metric_profile_id": 1,
  "metric_profile_version_id": 2,
  "engine_mode": "deepeval"
}
```

## 3. 回滚步骤

### 3.1 引擎回滚（推荐，不删数据）

```bash
# 环境变量或 Campaign 创建参数
EVALUATION_ENGINE_MODE=legacy
```

效果：

- 新 Campaign 走旧评分路径；
- 已写入的 Metric Grade / EvalTrace 保留，可继续审计；
- 不需要恢复旧数据库，也不需要删除新表。

### 3.2 数据库回滚（仅必要时）

```bash
cd backend
python -m alembic downgrade -1
```

该操作删除：

- `eval_traces`；
- `eval_grades` 新增列（engine / metric_key / ...）；
- `eval_runs` 新增列；
- `eval_metric_profile_versions`、`eval_metric_profiles`。

注意：回滚会丢失新引擎产生的 Metric Grade 与 Trace。执行前先备份这些表：

```sql
SELECT * FROM eval_grades WHERE kind='metric';
SELECT * FROM eval_traces;
SELECT * FROM eval_metric_profiles;
SELECT * FROM eval_metric_profile_versions;
```

### 3.3 应用回滚

- 保留 `requirements-evaluation.txt` 不影响 legacy 模式；若需完全移除 DeepEval，回退 `docker/backend.Dockerfile` 为 `-r requirements.txt` 并移除 `requirements-evaluation.txt` 安装；
- `EVALUATION_DEEPEVAL_CALLBACK_ENABLED=false` 即可关闭原生 Callback；
- 旧 API 与前端页面保持兼容，无需回退前端路由。

## 4. 兼容性检查清单

- [ ] 旧 Dataset / Suite / Campaign / Trial 正常读取；
- [ ] 旧 Grade 仍可在 Trial 详情查看；
- [ ] `GET /evaluation/compare`、`/quality-audit`、`/markdown` 正常；
- [ ] `POST /evaluation/runs/{id}/resume` 不重复执行已完成 AgentRun；
- [ ] `POST /evaluation/run-items/{id}/regrade` 不重跑 Agent，历史 Grade 追加；
- [ ] Evolution 仍排除 `source="evaluation"` 的 Benchmark Run；
- [ ] `pip check` 无冲突；
- [ ] Docker 构建通过（`docker build --check -f docker/backend.Dockerfile .`）。

## 5. 已知迁移风险

- 迁移使用 `batch_alter_table`（SQLite 兼容）；生产 MySQL/PostgreSQL 建议在低峰期执行并备份。
- `eval_grades` 新增索引会短暂增加写锁时间；大表环境先在 staging 评估。
- `EvalTrace` 默认限制 512KB；超过上限会压缩 / 截断并在 payload 标记 `_truncated`，不会无限膨胀。
- 生产 Threshold 未在本迁移中预设，需人工校准后再在 Profile 版本中发布。

### 5.1 存量库 schema 漂移（dev/预发常见）

应用启动会执行 `init_db()` 的 `create_all`，它只建缺失表、不补字段。如果此前应用曾在迁移未完成时启动，可能出现：

- Alembic 版本落后（如停在 `f7a8b9c0d1e2`），但 `agent_run_context_snapshots`、`long_term_memories` 等新表已存在；
- 再执行迁移时报 `Duplicate column name 'budget_input_tokens'` 或 `Table already exists`。

处理步骤（确认对象均为空/已存在后）：

```sql
-- 1. 补齐旧迁移中针对既有表的缺失字段（示例）
ALTER TABLE conversation_memory_settings
  ADD COLUMN long_term_enabled TINYINT(1) NOT NULL DEFAULT 1,
  ADD COLUMN long_term_extraction_enabled TINYINT(1) NOT NULL DEFAULT 1,
  ADD COLUMN long_term_retrieval_enabled TINYINT(1) NOT NULL DEFAULT 1;
```

```bash
# 2. 将已应用的旧版本打标（不要跳过未应用的结构）
alembic stamp b2c3d4e5f6a1
# 3. 删除由 init_db 提前创建、且为空的 DeepEval 新表（如有）
#    eval_traces / eval_metric_profile_versions / eval_metric_profiles
# 4. 继续标准迁移
alembic upgrade head
```

全新数据库无需上述操作，直接 `alembic upgrade head`。

