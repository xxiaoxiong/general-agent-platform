from pydantic_settings import BaseSettings
from pydantic import Field
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlsplit
import json

# P0-04：生产环境拒绝的默认/弱凭据（大小写不敏感）
_INSECURE_SECRET_KEYS = frozenset({
    "change-me-in-production-min-32-chars-long!!",
    "change-me-in-production-please-use-a-long-random-key",
})
_INSECURE_ADMIN_PASSWORDS = frozenset({
    "admin@123456", "admin123", "admin123456", "password", "123456",
    "password123", "changeme", "root", "test",
})


class Settings(BaseSettings):
    APP_NAME: str = "General Agent Platform"
    APP_VERSION: str = "2.0.0"
    APP_ENV: str = "development"            # development | staging | production
    DEBUG: bool = False
    SECRET_KEY: str = "change-me-in-production-min-32-chars-long!!"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    DATABASE_URL: str = "mysql+aiomysql://root:password@localhost:3307/ai_plat"
    DATABASE_SYNC_URL: str = "mysql+pymysql://root:password@localhost:3307/ai_plat"

    REDIS_URL: str = "redis://localhost:6379/0"

    CHROMA_PERSIST_DIR: str = "./data/chroma"

    UPLOAD_DIR: str = "./data/uploads"
    MAX_UPLOAD_SIZE_MB: int = 100

    # 语音听写。未配置地址时，对话可继续使用普通文本输入。
    ASR_BASE_URL: str = ""
    ASR_MODEL: str = "sensevoice"
    ASR_TIMEOUT_SECONDS: float = Field(default=60.0, ge=1, le=120)
    ASR_MAX_UPLOAD_MB: int = Field(default=10, ge=1, le=16)
    ASR_MAX_AUDIO_SECONDS: int = Field(default=60, ge=1, le=120)

    ADMIN_EMAIL: str = "admin@example.com"
    ADMIN_PASSWORD: str = "Admin@123456"
    ADMIN_USERNAME: str = "admin"

    CORS_ORIGINS: str = '["http://localhost:3000","http://localhost:5173"]'

    # ── Agent 执行引擎配置 ────────────────────────────────────────────────────
    AGENT_MAX_ITERATIONS: int = 15              # 全局默认最大 ReAct 迭代
    AGENT_MAX_TOOL_RETRIES: int = 2             # 工具调用失败重试次数
    AGENT_TOOL_TIMEOUT_SECONDS: int = 30        # 单次工具执行超时
    AGENT_MAX_SAME_TOOL_CALLS: int = 3          # 同一工具最大连续调用次数
    AGENT_TOOL_MAX_CONSECUTIVE_FAILURES: int = 6  # 同一工具连续失败熔断阈值（防误用死循环）
    AGENT_TEMPERATURE: float = 0.3              # 30B 模型建议低温度
    AGENT_ENABLE_SELF_VERIFY: bool = True       # 启用自我校验
    AGENT_ENABLE_SOURCE_CITATION: bool = True   # 启用来源引用

    # ── 推理层配置（30B 模型优化）──────────────────────────────────────────────
    INFERENCE_MAX_CONTEXT_TOKENS: int = 16384   # 最大上下文窗口 token 数
    INFERENCE_MAX_OUTPUT_TOKENS: int = 8192     # 最大输出 token 数
    INFERENCE_KV_CACHE_MAX_MB: int = 4096       # KV Cache 最大显存占用 MB
    INFERENCE_CONCURRENT_REQUESTS: int = 2      # 最大并发推理请求
    INFERENCE_REQUEST_QUEUE_SIZE: int = 20      # 请求队列大小
    INFERENCE_REQUEST_TIMEOUT: int = 120        # 单次推理请求超时秒数
    INFERENCE_BATCH_SIZE: int = 1               # 批处理大小

    # ── 上下文管理配置 ────────────────────────────────────────────────────────
    CONTEXT_SLIDING_WINDOW_TURNS: int = 6       # 滑动窗口保留最近 N 轮完整对话
    CONTEXT_MAX_HISTORY_TOKENS: int = 2048      # 历史信息蒸馏后最大 token 数
    CONTEXT_SUMMARY_THRESHOLD: int = 4096       # 超过此 token 数触发历史摘要
    CONTEXT_PIN_SYSTEM_PROMPT: bool = True       # 系统提示词永远置顶
    CONTEXT_PIN_ORIGINAL_TASK: bool = True       # 原始任务永不丢失

    # ── 记忆系统配置 ──────────────────────────────────────────────────────────
    MEMORY_SHORT_TERM_MAX_TURNS: int = 6        # 短期记忆保留完整轮数
    MEMORY_LONG_TERM_MAX_ITEMS: int = 200       # 长期记忆最大条目
    MEMORY_IMPORTANCE_THRESHOLD: float = 0.5    # 记忆重要性阈值
    MEMORY_AUTO_DISTILL: bool = True            # 自动蒸馏旧历史
    MEMORY_STRUCTURED_STORE: bool = True        # 启用结构化记忆（知识/规则/技能）
    MEMORY_CONFLICT_STRATEGY: str = "newer"     # 记忆冲突策略：newer / higher_importance / merge
    MEMORY_DB_PATH: str = "./data/memory"       # 记忆数据库路径

    # ── 幻觉抑制配置 ──────────────────────────────────────────────────────────
    HALLUCINATION_FACT_CHECK: bool = True       # 启用事实校验
    HALLUCINATION_MAX_VERIFY_ROUNDS: int = 2    # 重要结果验证轮数
    HALLUCINATION_FORCE_SOURCE: bool = True     # 强制来源引用
    HALLUCINATION_UNCERTAINTY_EXPR: bool = True  # 允许不确定性表达

    # ── 监控与日志配置 ────────────────────────────────────────────────────────
    LOG_LEVEL: str = "INFO"
    LOG_DIR: str = "./data/logs"
    LOG_AGENT_TRACE: bool = True                # 记录 Agent 执行轨迹
    LOG_TOOL_CALLS: bool = True                 # 记录工具调用详情
    LOG_PERFORMANCE: bool = True                # 记录性能指标
    MONITOR_ENABLE: bool = True                 # 启用性能监控
    MONITOR_SLOW_THRESHOLD_MS: int = 5000       # 慢请求阈值

    # ── 搜索引擎配置（内网环境）────────────────────────────────────────────────
    SEARXNG_URL: str = ""                        # SearXNG 实例地址，如 http://localhost:8888
    SEARCH_TIMEOUT: int = 25                     # 搜索超时秒数
    # 提示词中"当前时间"的时区（容器通常为 UTC，直接取本地日期会在凌晨差一天）
    AGENT_TIMEZONE: str = "Asia/Shanghai"

    # ── 稳定性配置 ────────────────────────────────────────────────────────────
    HOT_RELOAD_TOOLS: bool = True               # 工具热重载
    HOT_RELOAD_PROMPTS: bool = True             # 提示词热重载
    SESSION_ISOLATION: bool = True              # 多会话内存隔离
    DETERMINISTIC_MODE: bool = False            # 确定性模式（固定 seed）
    DETERMINISTIC_SEED: int = 42                # 确定性模式种子
    CHECKPOINT_ENABLED: bool = True             # 启用断点续跑
    CHECKPOINT_DIR: str = "./data/checkpoints"  # 断点存储目录

    # ── DeepAgents Runtime（阶段一新内核）────────────────────────────────────
    AGENT_MAX_STEPS: int = 1000                 # 主图模型轮数上限（0=不限制）
    AGENT_MAX_TOOL_CALLS: int = 1000            # 工具调用总次数预算（0=不限制）
    AGENT_MAX_MODEL_CALLS: int = 1000           # 模型调用次数预算（0=不限制）
    AGENT_RUN_TIMEOUT: float = 0.0              # 单次运行总时限（秒），0=不限制
    AGENT_DOCUMENT_RUN_TIMEOUT: float = 1800.0  # 文档任务总时限（秒），深度调研+文档生成需要更长
    # P1-05 §13：HITL 等待时间是否计入 Run Timeout。True=计入（deadline 绝对、含等待）；
    # False=不计入（HITL 恢复时按等待时长顺延 deadline，只耗执行时间不耗人工等待）。
    AGENT_HITL_WAIT_COUNTS_TO_TIMEOUT: bool = False
    AGENT_CHECKPOINT_DSN: str = "memory"        # memory | sqlite:///./data/agent_checkpoints.db | postgresql+asyncpg://...
    AGENT_STORE_DSN: str = ""                   # 跨线程记忆 Store（空=不启用）
    AGENT_ENABLE_HITL: bool = True              # 人工审批（高危工具 interrupt_on）
    # 模型驱动的语义决策（Decision Architecture）：
    # off=只用规则路由；shadow=同时计算模型决策但执行规则结果；llm=校验后执行模型决策
    AGENT_DECISION_MODE: str = "llm"
    AGENT_DECISION_TIMEOUT: float = 12.0        # 秒；超时/非法输出回退规则路由
    AGENT_DECISION_MAX_TOKENS: int = 600        # 结构化决策输出上限
    # Work Orchestrator（工作任务编排层）：
    # off=完全走当前执行路径；shadow=生成并校验候选计划但不改变路线；
    # auto=对符合条件的复合任务应用 WorkPlan（简单任务不增加 Planner 调用）。
    AGENT_WORK_ORCHESTRATOR_MODE: str = "shadow"
    AGENT_WORK_PLAN_TIMEOUT: float = 30.0       # 单次规划模型调用超时（秒；慢模型可调高）
    AGENT_WORK_PLAN_MAX_TOKENS: int = 1200      # 规划输出 Token 上限
    AGENT_WORK_MAX_STEPS: int = 6               # 单个 WorkPlan 最大步骤数（1~6）
    AGENT_WORK_MAX_REPLANS: int = 1             # 单次 Run 内自动修复/重规划上限
    AGENT_WORK_MAX_PARALLEL_STEPS: int = 1      # 跨执行器并行步骤数（初期固定串行）
    # 自动模式下是否允许软件项目意图自动进入团队工程路线（默认关闭，保持兼容）
    AGENT_AUTO_TEAM_ENABLED: bool = False
    # ── Agent Team Runtime（阶段一 Member Runtime / 阶段二 Team Collaboration）──
    # 总开关：关闭后退回旧版团队执行路径（一次性 Leader 规划 + 简化 worker），
    # 作为回滚机制；开启时 Leader/Member 均为完整 DeepAgents Agent。
    AGENT_TEAM_RUNTIME_ENABLED: bool = True
    AGENT_TEAM_MAX_MEMBERS: int = 4             # 单团队最大成员数（含 Leader 之外的角色上限）
    AGENT_TEAM_MAX_TASKS: int = 4               # Leader 规划任务数上限（2~6，受最大成员数约束）
    AGENT_TEAM_MAX_PARALLEL: int = 4            # 单轮并行执行的成员上限
    AGENT_TEAM_MEMBER_MAX_MODEL_CALLS: int = 12  # 成员单次执行模型调用预算
    AGENT_TEAM_MEMBER_MAX_TOOL_CALLS: int = 24   # 成员单次执行工具调用预算
    AGENT_TEAM_MEMBER_TIMEOUT: float = 600.0     # 成员单次执行时限（秒，0=不限）
    AGENT_TEAM_TASK_LEASE_SECONDS: int = 120    # 任务认领租约时长
    AGENT_TEAM_TASK_LEASE_HEARTBEAT: float = 30.0  # 任务续租间隔（应小于租约的 1/2）
    AGENT_TEAM_MAX_TASK_RETRIES: int = 2        # 任务失败自动重试上限
    AGENT_TEAM_MODEL_MAX_CONCURRENCY: int = 4   # Provider/模型维度并发上限（0=不限）
    AGENT_TEAM_MODEL_MIN_INTERVAL: float = 0.0  # 同一模型相邻调用最小间隔（秒，0=不限制；防供应商限流）
    MODEL_CALL_MIN_INTERVAL_SECONDS: float = 0.0  # 主 Agent 模型相邻调用最小间隔（秒，0=不限制；防供应商限流）
    AGENT_TEAM_MESSAGE_WAIT_SECONDS: float = 30.0  # wait_for_message 最长等待
    AGENT_TEAM_ARTIFACT_MAX_BYTES: int = 200_000   # Artifact 单条内容上限（字节）
    AGENT_TEAM_ARTIFACT_PREVIEW_CHARS: int = 2_000  # Artifact 预览长度
    AGENT_SANDBOX_MODE: str = "restricted"      # restricted / disabled / external（disabled 时禁用高危执行工具）
    AGENT_ALLOW_UNSAFE_PYTHON: bool = False     # 代码执行逃生开关（仅开发）：restricted 不是安全沙箱，生产强制禁用 python_exec/execute
    AGENT_EGRESS_PROXY: str = ""                # 受控 Egress Proxy（HTTP 出口统一收口；DNS Rebinding 防护的等价机制）
    AGENT_ALLOW_NETWORK: bool = True            # 允许工具网络访问
    AGENT_TLS_VERIFY: bool = True               # TLS 证书校验（禁止生产关闭）
    AGENT_CA_BUNDLE: str = ""                   # 自定义 CA 证书路径（内网自签）
    AGENT_NETWORK_ALLOWLIST: str = ""           # 逗号分隔受信任主机；配置后仅允许名单内（可含内网）
    AGENT_NETWORK_BLOCKED_CIDRS: str = ""       # 逗号分隔封禁网段
    AGENT_FILES_ROOT: str = "./data/agent_files"  # 工具文件工作区根目录
    AGENT_MAX_FILE_SIZE_MB: int = 10            # 单文件大小上限
    AGENT_DISABLED_SKILLS: str = ""             # 逗号分隔禁用的 skill 名
    AGENT_SKILLS_DIR: str = ""                  # 外部技能目录（<name>/SKILL.md，组织范围）
    AGENT_MCP_TIMEOUT_SECONDS: float = 30.0     # MCP 单次工具调用/发现超时
    AGENT_EVENT_RETENTION_DAYS: int = 30        # 运行记录保留天数
    AGENT_EVENT_CLEANUP_INTERVAL: float = 3600.0  # 事件保留清理执行间隔（秒，仅清理终态超期 Run）
    # ── P4-01/02：Task Contract + Verification ────────────────────────────
    AGENT_VERIFICATION_ENABLED: bool = True     # 复杂任务完成条件验证（确定性，不调模型）
    AGENT_CLAIM_EVIDENCE_ENABLED: bool = True   # 研究任务 Claim-Evidence 语义支持核验（灰度/回滚开关）
    AGENT_VERIFICATION_MAX_ROUNDS: int = 2      # 原运行中的补充轮数（0=只验证不补充）
    AGENT_PROJECT_VERIFIER_DIR: str = ""       # 离线工程验收共享队列（Compose 默认接入）
    # ── Goal Runtime / Deep Research（目标驱动持续执行闭环）───────────────
    GOAL_RUNTIME_ENABLED: bool = True           # 目标契约/监督循环（/goal 生效时使用）
    # 目标模式不是“解除全部预算”：以下为全局安全边界（0=该维度不限制）
    GOAL_MAX_ITERATIONS: int = 12               # 最大目标迭代轮次
    GOAL_MAX_MODEL_CALLS: int = 300             # 目标全局模型调用上限
    GOAL_MAX_TOOL_CALLS: int = 400              # 目标全局工具调用上限
    GOAL_MAX_STEPS: int = 400                   # 目标全局图步数上限
    GOAL_MAX_TOKENS: int = 0                    # 目标全局输入+输出 Token 上限（0=不限制）
    GOAL_MAX_SECONDS: float = 21600.0           # 目标全局墙钟上限（秒）
    GOAL_STALL_LIMIT: int = 2                   # 连续无进展轮次后暂停
    GOAL_RESEARCH_ENABLED: bool = True          # 研究类目标启用 Deep Research Profile
    GOAL_RESEARCH_MAX_SOURCES: int = 60         # 单研究最多登记来源数
    GOAL_RESEARCH_MAX_EVIDENCE: int = 300       # 单研究最多证据片段数
    GOAL_ENABLE_WORK_ORCHESTRATOR: bool = True  # 目标模式允许 Work Orchestrator 拆分工作包
    # ── P4-03：工具瞬态失败重试（按风险策略；非幂等绝不盲目重放）──────────
    AGENT_TOOL_MAX_RETRIES: int = 2             # 运行内瞬态失败重试上限（0=不重试）
    AGENT_TOOL_RETRY_BACKOFF_SECONDS: float = 0.5  # 重试退避基数（线性退避 attempt*基数）
    AGENT_TOOL_TIMEOUT_SECONDS: float = 120.0   # 单次工具执行超时（超时按瞬态失败处理）
    AGENT_INNER_TIMEOUT_RETRIES: int = 1        # 单步内层请求超时（模型流停滞等）从断点重试次数

    # ── Context Manager（模型上下文窗口 / Token 预算 / 压缩）──────────────
    CONTEXT_MANAGER_ENABLED: bool = True        # 平台级上下文预算控制（关闭回退 DeepAgents 默认）
    CONTEXT_DEFAULT_WINDOW: int = 32768         # 模型未配置 context_length 时的保守默认窗口
    CONTEXT_DEFAULT_OUTPUT_TOKENS: int = 4096   # 模型未配置 max_tokens 时的输出预留
    CONTEXT_SAFETY_MARGIN_RATIO: float = 0.05   # 安全余量（窗口比例）
    CONTEXT_SAFETY_MARGIN_MIN: int = 512        # 安全余量下限（Token）
    CONTEXT_OUTPUT_RESERVE_RATIO_CAP: float = 0.25  # 输出预留不超过窗口的比例（防小窗口被输出占满）
    CONTEXT_WARNING_RATIO: float = 0.75         # 预警阈值（输入预算使用率）
    CONTEXT_COMPACT_RATIO: float = 0.85         # 触发摘要压缩阈值
    CONTEXT_EMERGENCY_RATIO: float = 0.92       # 紧急安全裁剪阈值
    CONTEXT_KEEP_RECENT_MESSAGES: int = 8       # 压缩后保留的最近消息数
    CONTEXT_TOOL_PREVIEW_CHARS: int = 1200      # 工具输出外置后的上下文预览长度
    CONTEXT_MEMORY_TOKEN_RATIO: float = 0.15    # 记忆注入最大占输入预算比例
    CONTEXT_HISTORY_TOKEN_RATIO: float = 0.12   # 历史会话注入最大占输入预算比例
    CONTEXT_SNAPSHOT_MIN_INTERVAL_SECONDS: float = 20.0   # 工作记忆增量落盘最小间隔
    CONTEXT_SNAPSHOT_MAX_INTERVAL_SECONDS: float = 120.0  # 距上次落盘最大间隔（安全边界）
    CONTEXT_SNAPSHOT_EVERY_STEPS: int = 12      # 每 N 步兜底保存一次快照

    # ── Project / User Long-term Memory（阶段三）───────────────────────────
    LONG_TERM_MEMORY_ENABLED: bool = True       # 长期记忆总开关（关闭时 API/Worker 不启用）
    PROJECT_MEMORY_EXTRACTION_ENABLED: bool = False  # Run 终态异步提取（先 observe 再开启）
    PROJECT_MEMORY_RETRIEVAL_ENABLED: bool = False   # 自动注入项目/用户记忆（Shadow 后开启）
    # 按任务类型收窄检索（逗号分隔前缀；默认文档任务不自动注入长期记忆）
    PROJECT_MEMORY_RETRIEVAL_SKIP_TASK_PREFIXES: str = "document"
    TEAM_MEMORY_HANDOFF_ENABLED: bool = False        # Leader→Member MemoryBundle 分发
    LONG_TERM_MEMORY_WORKER_ENABLED: bool = True     # Durable Extraction Worker
    LONG_TERM_MEMORY_INTERVAL: float = 5.0      # Worker 轮询间隔（秒）
    LONG_TERM_MEMORY_BATCH: int = 5             # 单轮最多处理 Job 数
    LONG_TERM_MEMORY_MAX_ATTEMPTS: int = 3      # 提取失败最大重试次数
    LONG_TERM_MEMORY_LEASE_SECONDS: int = 120   # Job 租约时长
    LONG_TERM_MEMORY_EXTRACT_TIMEOUT: float = 60.0   # 单次提取模型调用超时
    LONG_TERM_MEMORY_EXTRACT_MAX_TOKENS: int = 1200  # 单次提取输出上限
    LONG_TERM_MEMORY_TOP_K: int = 6             # 检索返回条数
    LONG_TERM_MEMORY_TOKEN_BUDGET: int = 800    # 注入上下文的记忆 Token 上限
    LONG_TERM_MEMORY_QDRANT_COLLECTION: str = "long_term_memories"
    LONG_TERM_MEMORY_MIN_CONFIDENCE: float = 0.55  # 低于该置信度不注入
    LONG_TERM_MEMORY_MAX_ITEMS_PER_RUN: int = 8    # 单 Run 最多提取条目

    # ── Durable Execution（Phase 2）：Worker 租约协调 ────────────────────
    AGENT_RUNTIME_WORKER_ID: str = ""           # Worker 标识（空=自动生成 hostname-pid-随机）
    AGENT_RUNTIME_LEASE_SECONDS: int = 60       # Run 租约时长；过期后可被其他 Worker 接管
    AGENT_RUNTIME_HEARTBEAT_INTERVAL: float = 15.0  # 续租间隔（应小于租约的 1/2）
    AGENT_RUNTIME_POLL_INTERVAL: float = 1.0    # 扫描待执行/孤儿 Run 的间隔
    AGENT_SSE_POLL_INTERVAL: float = 0.3        # SSE 事件下发轮询兜底间隔（同进程由事件唤醒立即推送）
    AGENT_DELTA_FLUSH_INTERVAL: float = 0.2     # MODEL_DELTA 落库时间上限（秒）：SSE 只读 DB，
                                                # 增量攒批不能只按条数（32 条≈1s），必须按时间兜底才够"流式"
    AGENT_RUNTIME_SHUTDOWN_GRACE: float = 30.0  # 优雅关闭时等待在途 Run 的秒数

    # ── 可观测性（Phase 1）：Langfuse / OpenTelemetry ─────────────────────
    LANGFUSE_PUBLIC_KEY: str = ""               # 未配置时整条 Langfuse 链路为 no-op
    LANGFUSE_SECRET_KEY: str = ""
    LANGFUSE_BASE_URL: str = "https://cloud.langfuse.com"
    LANGFUSE_TRACING_SAMPLE_RATE: float = 1.0   # 0.0~1.0 采样率（P1-04）
    LANGFUSE_RELEASE: str = ""                  # 版本关联（缺省用 APP_VERSION）
    LANGFUSE_PUBLIC_URL: str = ""               # 浏览器可达的 Langfuse 地址（Trace 跳转链接）；
                                                # 缺省回落 LANGFUSE_BASE_URL（容器内外地址不同时需单独配置）
    LANGFUSE_PROJECT_ID: str = ""               # Trace 页面路由需要的项目 ID（/project/{id}/traces/...）；
                                                # 缺省经 Public API 自动发现并缓存

    # ── 自进化闭环（评估引擎 + 优化建议）──────────────────────────────────
    EVOLUTION_ENABLED: bool = True              # 总开关（关闭时不启动周期评估）
    EVOLUTION_EVAL_INTERVAL_SECONDS: int = 300  # 周期评估扫描间隔
    EVOLUTION_EVAL_BATCH_SIZE: int = 10         # 每轮最多评估的 Run 数
    EVOLUTION_JUDGE_MODEL_CONFIG_ID: int = 0    # LLM-as-judge 模型（0=复用 Run 的模型配置）
    EVOLUTION_VALIDATION_MIN_RUNS: int = 5      # 变更验证所需的新评估样本数

    # ── Agent 测评（Evaluation Worker / Campaign）────────────────────────
    EVALUATION_WORKER_ENABLED: bool = True      # 持久化 Campaign Worker 总开关
    EVALUATION_WORKER_ID: str = ""              # 显式 Worker ID（缺省自动生成）
    EVALUATION_POLL_INTERVAL: float = 5.0       # 扫描 pending / 租约过期 Campaign 间隔
    EVALUATION_WORKER_BATCH: int = 2            # 单轮最多领取的 Campaign 数
    EVALUATION_LEASE_SECONDS: int = 120         # Campaign 租约时长
    EVALUATION_HEARTBEAT_INTERVAL: float = 20.0  # 心跳续租间隔
    EVALUATION_INFRA_RETRY_MAX: int = 1         # 基础设施故障保守重试次数（无成功副作用时）
    EVALUATION_JUDGE_MODEL_CONFIG_ID: int = 0   # 独立 Judge 模型（0=回退 EVOLUTION_JUDGE_MODEL_CONFIG_ID）
    # ── DeepEval Evaluation Runtime（任务书 §13 / Phase 5）──
    # legacy：旧评分路径（回滚）；shadow：新旧并行评分、只采用旧结果；
    # deepeval：正式采用新引擎（确定性硬门禁 + 必需指标 + Quality Gate）
    EVALUATION_ENGINE_MODE: str = "legacy"
    EVALUATION_DEFAULT_METRIC_PROFILE_KEY: str = "agent_general_v1"
    EVALUATION_TRACE_CAPTURE_ENABLED: bool = True   # Trial Trace 采集与脱敏持久化
    EVALUATION_TRACE_MAX_BYTES: int = 524288        # 单 Trace 序列化大小上限（512KB）
    # 原生 DeepEval LangGraph Callback（路径 A）：默认关闭，避免重复采集与外传
    EVALUATION_DEEPEVAL_CALLBACK_ENABLED: bool = False
    EVALUATION_JUDGE_CONCURRENCY: int = 2          # Judge 并发上限（Semaphore）
    EVALUATION_METRIC_TIMEOUT_S: float = 180.0     # 单 Metric 超时
    EVALUATION_METRIC_RETRY_MAX: int = 1           # 单 Metric 最大重试次数

    # ── Workspace Sandbox Runtime（项目级持久化工作空间，任务书 §13.4）──
    SANDBOX_ENABLED: bool = False               # 总开关（关闭时全部 Sandbox API/工具/面板不可用）
    SANDBOX_PROVIDER: str = "docker"            # 第一阶段仅 docker
    SANDBOX_RUNNER_ID: str = ""                 # Runner 节点标识（缺省 hostname）
    SANDBOX_RUNNER_TOKEN: str = ""              # Runner 内部服务令牌（启用时必填，fail-closed）
    # 灰度白名单：为空=全部；非空=仅列出的用户/项目启用（任务书 §18 Feature Flag）
    SANDBOX_ROLLOUT_USER_IDS: str = ""          # 逗号分隔 user_id
    SANDBOX_ROLLOUT_PROJECT_IDS: str = ""       # 逗号分隔 project_id
    SANDBOX_RUNNER_CONTROL_URL: str = "http://sandbox-runner:9100"
    SANDBOX_RUNNER_PORT: int = 9100             # Runner 内部 API / Gateway 监听端口
    SANDBOX_BACKEND_URL: str = "http://backend:8000"  # Runner 回调 Backend 内部 API
    SANDBOX_RUNNER_DISK_GB: int = 100           # Runner 节点磁盘总量（用于预留记账）
    SANDBOX_RUNNER_HEARTBEAT_INTERVAL: float = 15.0
    SANDBOX_JOB_LEASE_SECONDS: int = 90         # Job 租约时长
    SANDBOX_JOB_HEARTBEAT_INTERVAL: float = 20.0
    SANDBOX_RECONCILE_INTERVAL: float = 30.0    # 对账 / 空闲回收 / 租约回收扫描间隔
    SANDBOX_DEFAULT_PROFILE: str = "standard"
    SANDBOX_MAX_ACTIVE_PER_USER: int = 2        # 每用户最大活动 Sandbox 数（0=不限）
    SANDBOX_MAX_ACTIVE_PER_TENANT: int = 20     # 每租户/组织最大活动 Sandbox 数（0=不限）
    SANDBOX_IDLE_TIMEOUT: int = 1800            # 空闲回收秒数（0=不自动回收）
    SANDBOX_IMAGE: str = "general-agent-platform/workspace-sandbox:1.0.0"
    SANDBOX_NETWORK_POLICY: str = "egress"      # egress=允许公网出站；none=完全断网
    # 统一出口代理（Runner 进程内）：Sandbox 网络为 internal，只能经该代理访问公网；
    # 这是 Shell / 浏览器 / 子进程不可绕过的网络边界（任务书 P6/E09）。
    SANDBOX_EGRESS_PROXY_ENABLED: bool = True
    SANDBOX_EGRESS_PROXY_HOST: str = "0.0.0.0"
    SANDBOX_EGRESS_PROXY_PORT: int = 9310
    SANDBOX_EGRESS_PROXY_HOSTNAME: str = "gap-egress-proxy"
    # 每个 Sandbox 独立 bridge 网络；默认由 Docker 自动分配子网（受 daemon default-address-pools 限制）。
    # 并发 Sandbox 较多时配置专用子网池（如 10.210.0.0/16），按 /24 逐块分配，避免地址池耗尽。
    SANDBOX_NETWORK_SUBNET_POOL: str = ""
    SANDBOX_NETWORK_SUBNET_PREFIX: int = 24
    SANDBOX_VOLUME_QUOTA_MODE: str = "soft"     # soft=监控预警（超限停止）；hard=宿主支持时硬配额
    SANDBOX_VOLUME_QUOTA_WARN_PERCENT: int = 85  # 软配额预警阈值（%），达到后发布事件
    SANDBOX_CPU_RESERVE: float = 2.0            # 宿主机为 OS/平台保留的 CPU 核数
    SANDBOX_MEMORY_RESERVE: int = 2048          # 宿主机保留内存（MB）
    SANDBOX_DISK_RESERVE: int = 20              # 宿主机保留磁盘（GB）
    SANDBOX_DOCKER_SOCKET: str = "/var/run/docker.sock"
    SANDBOX_AGENT_PORT: int = 19999             # Sandbox 内 workspace-agent 端口
    SANDBOX_COMMAND_TIMEOUT: int = 600          # 长命令最大运行时长（秒）
    SANDBOX_COMMAND_MAX_OUTPUT_BYTES: int = 200_000  # 单次命令输出上限（截断）
    SANDBOX_SYNC_COMMAND_WAIT: float = 30.0     # execute_command 同步等待上限（超过转异步）
    SANDBOX_VOLUME_PREFIX: str = "gap-ws-"
    SANDBOX_CONTAINER_PREFIX: str = "general-agent-platform-sbx-"
    SANDBOX_RUNNER_CONTAINER: str = ""          # 为空时使用容器内 HOSTNAME（= 容器 ID）
    SANDBOX_WRITE_LEASE_SECONDS: int = 120      # Workspace 写租约时长
    SANDBOX_WRITE_LEASE_HEARTBEAT_INTERVAL: float = 30.0
    SANDBOX_JOB_MAX_ATTEMPTS: int = 3
    SANDBOX_JOB_AGING_SECONDS: float = 60.0     # 每等待 60s 提升一级优先级（防饥饿）

    # ── Persistent Computer Runtime（任务书 §5 / §6）────────────────────
    # 运行环境模板：生产交互式任务默认且唯一使用 Computer（任务书 §7）。
    SANDBOX_RUNTIME_TEMPLATE: str = "computer-browser"
    COMPUTER_RUNTIME_ENABLED: bool = True        # Computer 数据面总开关（生产禁止关闭）
    COMPUTER_IMAGE: str = "general-agent-platform/computer-sandbox:2.0.0"
    COMPUTER_IMAGE_DIGEST: str = ""              # 生产必须固定 sha256 digest（禁止浮动 Tag）
    COMPUTER_AIO_PORT: int = 8080                # AIO Daemon 端口（仅容器网络内可达）
    COMPUTER_AIO_API_KEY: str = ""               # 为空时按 Runner Token 派生，禁止返回前端
    COMPUTER_BROWSER_PORT: int = 9300            # 容器内浏览器自动化服务端口（仅 Runner Gateway 可达）
    COMPUTER_BROWSER_CDP_URL: str = "http://127.0.0.1:9222"  # AIO Chromium CDP（容器内回环）
    # Chromium 命名空间沙箱需要容器 seccomp 放行 clone/clone3/unshare；
    # 空=使用镜像内 sandbox_runner/seccomp.json，禁止用 --no-sandbox 规避。
    COMPUTER_SECCOMP_PROFILE: str = ""
    COMPUTER_BROWSER_NO_SANDBOX: bool = False    # 仅限非生产诊断；生产配置校验拒绝
    COMPUTER_BROWSER_SHM_BYTES: int = 1024 * 1024 * 1024      # browser 模板 /dev/shm
    COMPUTER_FULL_SHM_BYTES: int = 2 * 1024 * 1024 * 1024     # full 模板 /dev/shm
    COMPUTER_REQUIRE_IMAGE_DIGEST: bool = True   # 启用 Computer 时要求镜像 Digest
    COMPUTER_CAPABILITY_PROBE_INTERVAL: int = 60  # 能力探测周期（秒）
    COMPUTER_ACCESS_TICKET_TTL: int = 120        # 访问票据有效期（秒）
    COMPUTER_CONTROL_LEASE_SECONDS: int = 180    # Computer 控制租约时长（秒）
    PREVIEW_BASE_DOMAIN: str = "localhost"      # 生产配置独立 Preview 域名（含 TLS）
    PREVIEW_PUBLIC_BASE_URL: str = ""           # 空=按 {token}.{PREVIEW_BASE_DOMAIN}:{端口} 生成
    PREVIEW_TOKEN_TTL: int = 3600               # Preview Grant 有效期（秒）
    PREVIEW_MAX_CONNECTIONS: int = 16           # 单 Preview 并发连接上限
    PREVIEW_RATE_LIMIT_PER_MINUTE: int = 600    # 单个 Grant 每分钟请求上限（0=不限）
    PREVIEW_REQUIRE_LOGIN: bool = False          # true=仅登录用户可访问（禁止外部分享）
    PREVIEW_PROXY_PORT: int = 8081              # Preview Proxy 容器端口
    PREVIEW_PROXY_HOST_PORT: int = 8081         # 浏览器可达端口（compose 映射）
    # 内置浏览器（服务端 Chromium）：预览面板不依赖客户机访问 Preview 子域/端口。
    # 浏览器经内部域名访问 Preview Proxy，仍走 Grant 校验，不直连 Sandbox 网络。
    PREVIEW_INTERNAL_BASE_DOMAIN: str = "preview.internal"
    BROWSER_SESSION_TTL: int = 1800             # 浏览器会话最长生命周期（秒）
    BROWSER_SESSION_IDLE_TIMEOUT: int = 120     # 无客户端连接后的回收时间（秒，仅 Preview；Agent 会话只受 TTL 约束）
    BROWSER_MAX_SESSIONS: int = 4               # 单浏览器服务并发会话上限
    BROWSER_VIEWPORT_WIDTH: int = 1280          # 默认页面视口（前端连接后按面板尺寸调整）
    BROWSER_VIEWPORT_HEIGHT: int = 800
    BROWSER_DEVICE_SCALE_FACTOR: float = 1.5    # 浏览器画面设备像素倍率（高分屏清晰度）
    BROWSER_FRAME_QUALITY: int = 80             # 帧 JPEG 质量
    BROWSER_FRAME_INTERVAL_MS: int = 30         # 帧最小间隔（≈33fps）

    # ── Browser Automation Runtime（Agent 公网浏览器，任务书 §2 / §9）──────
    # 与 Sandbox Browser Preview 独立：Preview 只能访问 Preview Proxy 指定内部地址；
    # Agent Mode 只能访问公网 HTTP(S)，必须经过 Runner 统一 Egress Proxy
    # （Sandbox 网络 internal；代理别名 gap-egress-proxy:9310）。
    BROWSER_AGENT_ENABLED: bool = True
    BROWSER_AGENT_ALLOWED_DOMAINS: str = ""     # 空=任意公网；逗号分隔，允许子域
    BROWSER_AGENT_BLOCKED_DOMAINS: str = ""     # 逗号分隔，优先于允许列表
    BROWSER_AGENT_ALLOWED_PORTS: str = "80,443,8080,8443"
    BROWSER_INTERNAL_ALLOWLIST: str = ""        # 管理员精确授权的内网 host:port
    # 浏览器内搜索入口（browser_search）：必须包含 {query}，由服务端拼接受信任的搜索引擎；
    # 默认 Bing（国内外均可访问），可替换为企业内搜索页或其它公网搜索引擎。
    BROWSER_SEARCH_URL_TEMPLATE: str = "https://www.bing.com/search?q={query}"
    # 单次 Run 的浏览器搜索次数上限：0 = 不单独限制（仍受整体工具/时间预算约束）。
    # 默认不再固定次数：由模型按需搜索，避免“达到 4 次上限”打断正常调研。
    BROWSER_SEARCH_MAX_PER_RUN: int = 0
    # 浏览器任务执行预算：防止模型在搜索结果/工作区之间无限探索
    BROWSER_TASK_MAX_TOOL_CALLS: int = 40
    BROWSER_TASK_MAX_STEPS: int = 80
    BROWSER_TASK_MAX_SECONDS: float = 240.0
    # 用户接管浏览器时，在途的 Agent 浏览器动作等待交还的时长（秒）。
    # 0 = 立即失败；短暂查看/登录后点“交还”应在同一次工具调用内继续执行。
    BROWSER_USER_TAKEOVER_WAIT_SECONDS: float = 90.0
    BROWSER_MAX_TABS: int = 8                   # 单会话最大 Tab 数
    BROWSER_SNAPSHOT_MAX_ELEMENTS: int = 120    # Snapshot 最大元素数（防上下文膨胀）
    BROWSER_SNAPSHOT_MAX_TEXT: int = 2000       # Snapshot 页面正文最大字符数
    BROWSER_ACTION_TIMEOUT_SECONDS: float = 20.0
    BROWSER_NAVIGATION_TIMEOUT_SECONDS: float = 30.0
    BROWSER_MAX_DOWNLOAD_MB: int = 50           # 单文件下载上限
    BROWSER_MAX_UPLOAD_MB: int = 25             # 单文件上传上限
    BROWSER_ARTIFACT_DIR: str = "./data/browser_artifacts"
    BROWSER_CLOSE_ON_RUN_FINISH: bool = False   # Run 结束保留会话供用户查看/接管；true 才清理临时会话
    BROWSER_AGENT_MAX_SESSIONS_PER_USER: int = 4
    BROWSER_EGRESS_ENABLED: bool = True         # Browser Egress 策略（Runner 统一代理）
    BROWSER_EGRESS_PORT: int = 9310             # Runner Egress Proxy 监听端口


    # ── Knowledge Ingestion & RAG（任务书 §17.2）──────────────────────────
    KNOWLEDGE_ENABLED: bool = True
    KNOWLEDGE_STORAGE_DIR: str = "./data/knowledge"   # 源文件集中存储（服务端生成路径）
    KNOWLEDGE_MAX_UPLOAD_SIZE_MB: int = Field(default=100, ge=1)
    # 支持矩阵（任务书 §3.2）；未列出的格式明确拒绝，不按文本兜底
    KNOWLEDGE_ALLOWED_FORMATS: str = (
        "pdf,docx,doc,xlsx,xls,pptx,ppt,txt,md,markdown,csv,html,htm,"
        "rtf,odt,ods,odp,png,jpg,jpeg,tif,tiff"
    )
    KNOWLEDGE_PARSER_PROVIDER: str = "auto"      # auto | docling | native
    KNOWLEDGE_OCR_ENABLED: bool = True
    KNOWLEDGE_OCR_LANGUAGES: str = "ch,en"       # RapidOCR 语言（ch/en）
    KNOWLEDGE_OCR_MIN_TEXT_CHARS: int = 24        # PDF 单页可提取文本低于此值触发 OCR
    KNOWLEDGE_OCR_MIN_SCORE: float = 0.5          # OCR 平均置信度低于此值标记 needs_review
    KNOWLEDGE_PARSE_TIMEOUT_SECONDS: int = 300
    KNOWLEDGE_MAX_PAGES: int = 500
    KNOWLEDGE_MAX_ARCHIVE_EXPANDED_BYTES: int = 1_073_741_824  # Office ZIP 解压总大小
    KNOWLEDGE_MAX_IMAGE_PIXELS: int = 50_000_000
    KNOWLEDGE_CHUNK_SIZE_TOKENS: int = 512
    KNOWLEDGE_CHUNK_OVERLAP_TOKENS: int = 64
    KNOWLEDGE_PARENT_CHUNK_MAX_TOKENS: int = 1536
    KNOWLEDGE_CONTEXT_TOKEN_BUDGET: int = 2400

    KNOWLEDGE_WORKER_ENABLED: bool = True
    KNOWLEDGE_WORKER_CONCURRENCY: int = 2
    KNOWLEDGE_WORKER_POLL_INTERVAL: float = 2.0
    KNOWLEDGE_WORKER_HEARTBEAT_INTERVAL: float = 15.0
    KNOWLEDGE_JOB_LEASE_SECONDS: int = 120
    KNOWLEDGE_JOB_MAX_ATTEMPTS: int = 3

    KNOWLEDGE_EMBEDDING_PROVIDER: str = "local"   # local(fastembed) | openai(兼容 API)
    KNOWLEDGE_EMBEDDING_BASE_URL: str = ""
    KNOWLEDGE_EMBEDDING_API_KEY: str = ""
    KNOWLEDGE_EMBEDDING_MODEL: str = "BAAI/bge-small-zh-v1.5"
    KNOWLEDGE_EMBEDDING_DIMENSION: int = 512
    KNOWLEDGE_EMBEDDING_BATCH_SIZE: int = 16
    KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS: float = 60.0
    KNOWLEDGE_EMBEDDING_CACHE_DIR: str = ""       # 空=fastembed 默认缓存

    # 空=进程内 embedded 模式（本地 Qdrant 引擎，单进程）；生产必须配置服务地址
    KNOWLEDGE_QDRANT_URL: str = ""
    KNOWLEDGE_QDRANT_API_KEY: str = ""
    KNOWLEDGE_QDRANT_COLLECTION_PREFIX: str = "gap_knowledge"

    KNOWLEDGE_RETRIEVAL_MODE: str = "hybrid"      # dense | bm25 | hybrid
    KNOWLEDGE_DENSE_TOP_K: int = 30
    KNOWLEDGE_BM25_TOP_K: int = 30
    KNOWLEDGE_RRF_K: int = 60
    KNOWLEDGE_MIN_DENSE_SCORE: float = 0.35       # 绝对余弦阈值（低相关拒答，需按评测校准）
    KNOWLEDGE_MIN_LEXICAL_COVERAGE: float = 0.2   # BM25 查询词 IDF 覆盖率下限（过滤只命中常见字的噪声）
    KNOWLEDGE_MIN_RRF_SCORE: float = 0.0
    KNOWLEDGE_RERANKER_ENABLED: bool = False      # 默认关闭，便于性能对比
    KNOWLEDGE_RERANKER_MODEL: str = "BAAI/bge-reranker-base"
    # 默认只用本地已缓存模型：离线部署下 fastembed 联网下载会重试数十秒并阻塞请求。
    # 需要首次自动下载时显式设为 false，并确保构建/运行环境可访问 HuggingFace。
    KNOWLEDGE_RERANKER_LOCAL_FILES_ONLY: bool = True
    KNOWLEDGE_RERANK_TOP_K: int = 20
    KNOWLEDGE_LEGACY_FALLBACK: bool = True        # 新索引不可用时回退旧词法检索

    # ── Conversation Memory（历史会话检索 MVP）────────────────────────────
    CONVERSATION_MEMORY_ENABLED: bool = True
    # 自动预取判定：llm=每次有索引历史时做一次低温结构化判断；off=仅保留主动检索工具
    CONVERSATION_MEMORY_PLANNER_MODE: str = "llm"
    CONVERSATION_MEMORY_PLANNER_TIMEOUT: float = 25.0
    CONVERSATION_MEMORY_PLANNER_MAX_TOKENS: int = 400
    CONVERSATION_MEMORY_TOP_K: int = 5
    CONVERSATION_MEMORY_CONTEXT_TOKEN_BUDGET: int = 1200
    CONVERSATION_MEMORY_DENSE_TOP_K: int = 24
    CONVERSATION_MEMORY_LEXICAL_TOP_K: int = 24
    # 绝对余弦下限（低于此值直接丢弃）；短会话语料的无关相似度常见 0.42~0.55，
    # 因此还需要「强相关阈值 + 相对优势」共同判定（按 32 条评测集校准）。
    CONVERSATION_MEMORY_MIN_DENSE_SCORE: float = 0.5
    CONVERSATION_MEMORY_DENSE_STRONG_SCORE: float = 0.62
    CONVERSATION_MEMORY_DENSE_MARGIN: float = 0.04
    # 仅有单个 Dense 候选时没有相对优势可佐证，要求更高的绝对相关性
    CONVERSATION_MEMORY_SINGLE_DENSE_SCORE: float = 0.55
    # BM25 候选扫描上限（按消息时间倒序）；防止单用户历史无限膨胀拖慢检索
    CONVERSATION_MEMORY_MAX_SCAN_ENTRIES: int = 4000
    # 会话记忆的词法覆盖率下限（比知识库更严：短会话里常见 bigram 更容易噪声命中）
    CONVERSATION_MEMORY_MIN_LEXICAL_COVERAGE: float = 0.35
    CONVERSATION_MEMORY_LOOKBACK_DAYS: int = 730
    # 索引 Worker：独立于 RunWorker 轮询，避免 Embedding 阻塞 Run 领取
    CONVERSATION_MEMORY_INDEX_ENABLED: bool = True
    CONVERSATION_MEMORY_INDEX_INTERVAL: float = 2.0
    CONVERSATION_MEMORY_INDEX_BATCH: int = 20
    CONVERSATION_MEMORY_INDEX_MAX_ATTEMPTS: int = 3
    CONVERSATION_MEMORY_TURN_MAX_CHARS: int = 4000
    CONVERSATION_MEMORY_SEGMENT_TURNS: int = 3
    CONVERSATION_MEMORY_SEGMENT_MAX_CHARS: int = 3000
    CONVERSATION_MEMORY_QDRANT_COLLECTION_PREFIX: str = "gap_memory"
    CONVERSATION_MEMORY_INDEX_VERSION: str = "cvm4"
    # 会话级目录（主题回顾 / 时间线）：从 turn 索引聚合，不新增表
    CONVERSATION_MEMORY_CATALOG_ENABLED: bool = True
    CONVERSATION_MEMORY_CATALOG_MAX_SESSIONS: int = 12
    CONVERSATION_MEMORY_CATALOG_SCAN_ENTRIES: int = 600
    # 同一会话在片段结果中的最大条数（避免单会话占满 Top-K）
    CONVERSATION_MEMORY_MAX_PER_SESSION: int = 2
    # 主动检索工具单条片段字符上限（完整原文用 get_conversation_source 二次读取）
    CONVERSATION_MEMORY_TOOL_SNIPPET_CHARS: int = 600
    # 会话记忆 Reranker 开关（知识库开关不受影响；不可用时自动降级并短时禁用）。
    # 默认关闭：本地 CrossEncoder 模型未随镜像分发时，fastembed 会反复尝试联网下载，
    # 会把每轮对话的自动预取阻塞数十秒；需要质量优先时再显式开启并预置模型。
    CONVERSATION_MEMORY_RERANK_ENABLED: bool = False
    # Reranker 单次调用超时：超时立即降级为融合排序，绝不阻塞本轮执行
    CONVERSATION_MEMORY_RERANK_TIMEOUT: float = 3.0
    # 乱码/编码损坏内容门禁：入库与检索双保险，避免无意义向量污染召回
    CONVERSATION_MEMORY_GARBLED_GUARD_ENABLED: bool = True
    # 存量历史自动回填：启动时扫描未索引会话并逐会话入队（低优先级，不阻塞新消息）
    CONVERSATION_MEMORY_BACKFILL_ENABLED: bool = True
    CONVERSATION_MEMORY_BACKFILL_BATCH: int = 100

    OTEL_ENABLED: bool = False                  # OpenTelemetry 导出（P1-02）
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""       # 如 http://localhost:4317
    OTEL_SERVICE_NAME: str = "general-agent-platform"

    @property
    def cors_origins_list(self) -> List[str]:
        return json.loads(self.CORS_ORIGINS)

    @property
    def asr_enabled(self) -> bool:
        return bool(self.ASR_BASE_URL.strip())

    @property
    def asr_max_file_bytes(self) -> int:
        return self.ASR_MAX_UPLOAD_MB * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return (self.APP_ENV or "").lower() in ("production", "prod")

    def validate_startup(self) -> None:
        """启动期配置校验（P0-01）：不合法配置直接抛错拒绝启动，而不是运行到故障才发现。

        生产环境禁止 Durable Runtime 使用 Memory Checkpointer——Memory 是进程内
        单例，多 Worker / 重启后 Graph State 无法恢复。
        """
        if self.AGENT_DECISION_MODE not in {"off", "shadow", "llm"}:
            raise RuntimeError(
                "配置非法：AGENT_DECISION_MODE 只能为 off / shadow / llm。"
            )
        if self.AGENT_WORK_ORCHESTRATOR_MODE not in {"off", "shadow", "auto"}:
            raise RuntimeError(
                "配置非法：AGENT_WORK_ORCHESTRATOR_MODE 只能为 off / shadow / auto。"
            )
        if not 1 <= int(self.AGENT_WORK_MAX_STEPS) <= 6:
            raise RuntimeError("配置非法：AGENT_WORK_MAX_STEPS 必须在 1~6 之间。")
        if not 0 <= int(self.AGENT_WORK_MAX_REPLANS) <= 3:
            raise RuntimeError("配置非法：AGENT_WORK_MAX_REPLANS 必须在 0~3 之间。")
        if int(self.AGENT_WORK_MAX_PARALLEL_STEPS) != 1:
            raise RuntimeError(
                "配置非法：初期仅支持 AGENT_WORK_MAX_PARALLEL_STEPS=1（跨执行器串行）。"
            )
        if float(self.AGENT_WORK_PLAN_TIMEOUT) <= 0:
            raise RuntimeError("配置非法：AGENT_WORK_PLAN_TIMEOUT 必须大于 0。")
        if float(self.AGENT_DOCUMENT_RUN_TIMEOUT) < 0:
            raise RuntimeError("配置非法：AGENT_DOCUMENT_RUN_TIMEOUT 不能为负数。")
        if self.CONVERSATION_MEMORY_PLANNER_MODE not in {"llm", "off"}:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_PLANNER_MODE 只能为 llm / off。"
            )
        if float(self.CONVERSATION_MEMORY_PLANNER_TIMEOUT) <= 0:
            raise RuntimeError("配置非法：CONVERSATION_MEMORY_PLANNER_TIMEOUT 必须大于 0。")
        if float(self.CONVERSATION_MEMORY_RERANK_TIMEOUT) <= 0:
            raise RuntimeError("配置非法：CONVERSATION_MEMORY_RERANK_TIMEOUT 必须大于 0。")
        if not 1 <= int(self.CONVERSATION_MEMORY_TOP_K) <= 20:
            raise RuntimeError("配置非法：CONVERSATION_MEMORY_TOP_K 必须在 1~20 之间。")
        if int(self.CONVERSATION_MEMORY_CONTEXT_TOKEN_BUDGET) < 200:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_CONTEXT_TOKEN_BUDGET 不得小于 200。"
            )
        if float(self.CONVERSATION_MEMORY_INDEX_INTERVAL) <= 0:
            raise RuntimeError("配置非法：CONVERSATION_MEMORY_INDEX_INTERVAL 必须大于 0。")
        if not 1 <= int(self.CONVERSATION_MEMORY_CATALOG_MAX_SESSIONS) <= 50:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_CATALOG_MAX_SESSIONS 必须在 1~50 之间。"
            )
        if not 1 <= int(self.CONVERSATION_MEMORY_MAX_PER_SESSION) <= 5:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_MAX_PER_SESSION 必须在 1~5 之间。"
            )
        if int(self.CONVERSATION_MEMORY_TOOL_SNIPPET_CHARS) < 200:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_TOOL_SNIPPET_CHARS 不得小于 200。"
            )
        if not 100 <= int(self.CONVERSATION_MEMORY_CATALOG_SCAN_ENTRIES) <= 5000:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_CATALOG_SCAN_ENTRIES 必须在 100~5000 之间。"
            )
        if int(self.CONVERSATION_MEMORY_BACKFILL_BATCH) <= 0:
            raise RuntimeError("配置非法：CONVERSATION_MEMORY_BACKFILL_BATCH 必须大于 0。")
        if not 0.0 <= float(self.CONVERSATION_MEMORY_SINGLE_DENSE_SCORE) <= 1.0:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_SINGLE_DENSE_SCORE 必须在 0~1 之间。"
            )
        if not 0.0 <= float(self.CONVERSATION_MEMORY_MIN_LEXICAL_COVERAGE) <= 1.0:
            raise RuntimeError(
                "配置非法：CONVERSATION_MEMORY_MIN_LEXICAL_COVERAGE 必须在 0~1 之间。"
            )
        if not 1 <= int(self.AGENT_TEAM_MAX_MEMBERS) <= 12:
            raise RuntimeError("配置非法：AGENT_TEAM_MAX_MEMBERS 必须在 1~12 之间。")
        if not 2 <= int(self.AGENT_TEAM_MAX_TASKS) <= 6:
            raise RuntimeError("配置非法：AGENT_TEAM_MAX_TASKS 必须在 2~6 之间。")
        if not 1 <= int(self.AGENT_TEAM_MAX_PARALLEL) <= int(self.AGENT_TEAM_MAX_MEMBERS):
            raise RuntimeError(
                "配置非法：AGENT_TEAM_MAX_PARALLEL 必须在 1~AGENT_TEAM_MAX_MEMBERS 之间。"
            )
        if int(self.AGENT_TEAM_MEMBER_MAX_MODEL_CALLS) < 1:
            raise RuntimeError("配置非法：AGENT_TEAM_MEMBER_MAX_MODEL_CALLS 必须大于 0。")
        if int(self.AGENT_TEAM_MEMBER_MAX_TOOL_CALLS) < 0:
            raise RuntimeError("配置非法：AGENT_TEAM_MEMBER_MAX_TOOL_CALLS 不得为负数。")
        if float(self.AGENT_TEAM_MEMBER_TIMEOUT) < 0:
            raise RuntimeError("配置非法：AGENT_TEAM_MEMBER_TIMEOUT 不得为负数。")
        if int(self.AGENT_TEAM_TASK_LEASE_SECONDS) < 10:
            raise RuntimeError("配置非法：AGENT_TEAM_TASK_LEASE_SECONDS 不得小于 10。")
        if float(self.AGENT_TEAM_TASK_LEASE_HEARTBEAT) <= 0:
            raise RuntimeError("配置非法：AGENT_TEAM_TASK_LEASE_HEARTBEAT 必须大于 0。")
        if int(self.AGENT_TEAM_MODEL_MAX_CONCURRENCY) < 0:
            raise RuntimeError("配置非法：AGENT_TEAM_MODEL_MAX_CONCURRENCY 不得为负数。")
        if float(self.AGENT_TEAM_MODEL_MIN_INTERVAL) < 0:
            raise RuntimeError("配置非法：AGENT_TEAM_MODEL_MIN_INTERVAL 不得为负数。")
        if float(self.MODEL_CALL_MIN_INTERVAL_SECONDS) < 0:
            raise RuntimeError("配置非法：MODEL_CALL_MIN_INTERVAL_SECONDS 不得为负数。")
        if int(self.AGENT_TEAM_ARTIFACT_MAX_BYTES) < 1024:
            raise RuntimeError("配置非法：AGENT_TEAM_ARTIFACT_MAX_BYTES 不得小于 1024。")
        if self.asr_enabled:
            self._validate_asr_settings()
        self._validate_sandbox_settings()
        self._validate_knowledge_settings()
        verifier_directory = self.AGENT_PROJECT_VERIFIER_DIR.strip()
        if verifier_directory and not Path(verifier_directory).is_absolute():
            raise RuntimeError("配置非法：AGENT_PROJECT_VERIFIER_DIR 须为共享队列的绝对路径。")
        if self.is_production:
            dsn = (self.AGENT_CHECKPOINT_DSN or "").strip().lower()
            if dsn in ("", "memory"):
                raise RuntimeError(
                    "配置非法，拒绝启动：APP_ENV=production 时"
                    "禁止使用 Memory Checkpointer（AGENT_CHECKPOINT_DSN=memory）。"
                    "请配置持久化后端（postgresql://... 或 sqlite:///...），"
                    "多 Worker 部署必须使用 PostgreSQL 以共享 Graph State。"
                )
            self._validate_production_secrets()

    def _validate_sandbox_settings(self) -> None:
        """Workspace Sandbox 配置校验：启用时 fail-closed（缺内部令牌拒绝启动）。"""
        if self.SANDBOX_PROVIDER not in {"docker"}:
            raise RuntimeError("配置非法：SANDBOX_PROVIDER 第一阶段仅支持 docker。")
        if self.SANDBOX_NETWORK_POLICY not in {"egress", "none"}:
            raise RuntimeError("配置非法：SANDBOX_NETWORK_POLICY 只能为 egress / none。")
        if self.SANDBOX_VOLUME_QUOTA_MODE not in {"soft", "hard"}:
            raise RuntimeError("配置非法：SANDBOX_VOLUME_QUOTA_MODE 只能为 soft / hard。")
        pool = (self.SANDBOX_NETWORK_SUBNET_POOL or "").strip()
        if pool:
            import ipaddress

            try:
                network = ipaddress.ip_network(pool, strict=False)
            except ValueError as exc:
                raise RuntimeError(
                    f"配置非法：SANDBOX_NETWORK_SUBNET_POOL 不是合法 CIDR（{pool}）。"
                ) from exc
            prefix = int(self.SANDBOX_NETWORK_SUBNET_PREFIX or 24)
            if not 8 <= prefix <= network.max_prefixlen or prefix < network.prefixlen:
                raise RuntimeError(
                    "配置非法：SANDBOX_NETWORK_SUBNET_PREFIX 必须大于等于子网池前缀且不超过地址位宽。"
                )
        search_template = (self.BROWSER_SEARCH_URL_TEMPLATE or "").strip()
        if "{query}" not in search_template or not search_template.lower().startswith(
            ("http://", "https://")
        ):
            raise RuntimeError(
                "配置非法：BROWSER_SEARCH_URL_TEMPLATE 必须是包含 {query} 的 HTTP(S) 模板。"
            )
        if int(self.BROWSER_SEARCH_MAX_PER_RUN) < 0:
            raise RuntimeError("配置非法：BROWSER_SEARCH_MAX_PER_RUN 不能为负数（0=不限制）。")
        if int(self.BROWSER_TASK_MAX_TOOL_CALLS) <= 0 or int(self.BROWSER_TASK_MAX_STEPS) <= 0:
            raise RuntimeError(
                "配置非法：BROWSER_TASK_MAX_TOOL_CALLS / BROWSER_TASK_MAX_STEPS 必须大于 0。"
            )
        if float(self.BROWSER_TASK_MAX_SECONDS) <= 0:
            raise RuntimeError("配置非法：BROWSER_TASK_MAX_SECONDS 必须大于 0。")
        if float(self.BROWSER_USER_TAKEOVER_WAIT_SECONDS) < 0:
            raise RuntimeError("配置非法：BROWSER_USER_TAKEOVER_WAIT_SECONDS 不能为负数。")
        # Browser Agent：端口白名单必须是合法端口；Snapshot 上限必须为正，
        # 否则会把整页 DOM/正文塞进模型上下文（任务书 §4.3 / §14.5）
        for raw in (self.BROWSER_AGENT_ALLOWED_PORTS or "").split(","):
            item = raw.strip()
            if not item:
                continue
            try:
                port = int(item)
            except ValueError:
                raise RuntimeError(
                    f"配置非法：BROWSER_AGENT_ALLOWED_PORTS 含非法端口 {item!r}。"
                ) from None
            if not 1 <= port <= 65535:
                raise RuntimeError(
                    f"配置非法：BROWSER_AGENT_ALLOWED_PORTS 端口超出范围（{port}）。"
                )
        if int(self.BROWSER_SNAPSHOT_MAX_ELEMENTS) <= 0:
            raise RuntimeError("配置非法：BROWSER_SNAPSHOT_MAX_ELEMENTS 必须大于 0。")
        if not 1.0 <= float(self.BROWSER_DEVICE_SCALE_FACTOR) <= 2.0:
            raise RuntimeError("配置非法：BROWSER_DEVICE_SCALE_FACTOR 必须在 1.0~2.0。")
        if not 20 <= int(self.BROWSER_FRAME_QUALITY) <= 95:
            raise RuntimeError("配置非法：BROWSER_FRAME_QUALITY 必须在 20~95。")
        if int(self.BROWSER_FRAME_INTERVAL_MS) < 16:
            raise RuntimeError("配置非法：BROWSER_FRAME_INTERVAL_MS 不能小于 16。")
        if int(self.BROWSER_SNAPSHOT_MAX_TEXT) <= 0:
            raise RuntimeError("配置非法：BROWSER_SNAPSHOT_MAX_TEXT 必须大于 0。")
        if int(self.BROWSER_MAX_TABS) <= 0:
            raise RuntimeError("配置非法：BROWSER_MAX_TABS 必须大于 0。")
        if int(self.BROWSER_MAX_DOWNLOAD_MB) <= 0 or int(self.BROWSER_MAX_UPLOAD_MB) <= 0:
            raise RuntimeError("配置非法：BROWSER_MAX_DOWNLOAD_MB / BROWSER_MAX_UPLOAD_MB 必须大于 0。")
        if self.APP_ENV.lower() in ("production", "prod"):
            if not self.COMPUTER_RUNTIME_ENABLED:
                raise RuntimeError(
                    "配置非法：生产环境禁止关闭 Computer Runtime"
                    "（COMPUTER_RUNTIME_ENABLED=false 为已下线的旧执行架构）。"
                )
            if (self.SANDBOX_RUNTIME_TEMPLATE or "").strip() == "workspace-basic":
                raise RuntimeError(
                    "配置非法：生产环境交互式任务禁止使用 workspace-basic 模板，"
                    "请使用 computer-browser / computer-full。"
                )
            if self.SANDBOX_NETWORK_POLICY == "egress" and not self.SANDBOX_EGRESS_PROXY_ENABLED:
                raise RuntimeError(
                    "配置非法：生产环境公网出站必须启用统一出口代理"
                    "（SANDBOX_EGRESS_PROXY_ENABLED=true），禁止 Sandbox 直接访问网络。"
                )
        if self.COMPUTER_RUNTIME_ENABLED:
            if not self.SANDBOX_ENABLED:
                raise RuntimeError(
                    "配置非法：COMPUTER_RUNTIME_ENABLED=true 时必须同时启用 SANDBOX_ENABLED。"
                )
            if not (self.SANDBOX_RUNTIME_TEMPLATE or "").strip():
                raise RuntimeError("配置非法：SANDBOX_RUNTIME_TEMPLATE 不能为空。")
            if not (self.COMPUTER_IMAGE or "").strip():
                raise RuntimeError("配置非法：COMPUTER_IMAGE 不能为空。")
            digest = (self.COMPUTER_IMAGE_DIGEST or "").strip()
            pinned = "@sha256:" in (self.COMPUTER_IMAGE or "").lower()
            if self.COMPUTER_REQUIRE_IMAGE_DIGEST and not (digest or pinned):
                raise RuntimeError(
                    "配置非法：启用 Computer Runtime 时必须固定镜像 Digest"
                    "（COMPUTER_IMAGE_DIGEST=sha256:... 或 COMPUTER_IMAGE 内嵌 @sha256:...），"
                    "禁止浮动 Tag。"
                )
            if digest and not digest.startswith("sha256:"):
                raise RuntimeError("配置非法：COMPUTER_IMAGE_DIGEST 必须为 sha256: 前缀的摘要。")
            if self.APP_ENV.lower() in ("production", "prod") and self.COMPUTER_BROWSER_NO_SANDBOX:
                raise RuntimeError(
                    "配置非法：生产环境禁止 COMPUTER_BROWSER_NO_SANDBOX=true；"
                    "必须通过 COMPUTER_SECCOMP_PROFILE 放行命名空间并保留 Chromium 沙箱。"
                )
            if not 1 <= int(self.COMPUTER_AIO_PORT) <= 65535:
                raise RuntimeError("配置非法：COMPUTER_AIO_PORT 超出端口范围。")
            if not 1 <= int(self.COMPUTER_BROWSER_PORT) <= 65535:
                raise RuntimeError("配置非法：COMPUTER_BROWSER_PORT 超出端口范围。")
        if not self.SANDBOX_ENABLED:
            return
        if len((self.SANDBOX_RUNNER_TOKEN or "").strip()) < 16:
            raise RuntimeError(
                "配置非法，拒绝启动：SANDBOX_ENABLED=true 时 SANDBOX_RUNNER_TOKEN 必须为"
                "至少 16 位的内部服务令牌（Runner / Preview Proxy / Backend 共用）。"
            )
        if self.APP_ENV.lower() in ("production", "prod"):
            base = (self.PREVIEW_PUBLIC_BASE_URL or "").strip()
            if base and not base.startswith("https://"):
                raise RuntimeError(
                    "配置非法：生产环境 PREVIEW_PUBLIC_BASE_URL 必须为 https:// 地址"
                    "（Preview 与控制台必须不同 Origin）。"
                )

    def _validate_knowledge_settings(self) -> None:
        """Knowledge / RAG 配置校验：非法配置在启动期拒绝（chunk 配置 422 之外的第二道防线）。"""
        if self.KNOWLEDGE_PARSER_PROVIDER not in {"auto", "docling", "native"}:
            raise RuntimeError(
                "配置非法：KNOWLEDGE_PARSER_PROVIDER 只能为 auto / docling / native。"
            )
        if self.KNOWLEDGE_EMBEDDING_PROVIDER not in {"local", "openai"}:
            raise RuntimeError(
                "配置非法：KNOWLEDGE_EMBEDDING_PROVIDER 只能为 local / openai。"
            )
        if self.KNOWLEDGE_EMBEDDING_PROVIDER == "openai" and not (
            self.KNOWLEDGE_EMBEDDING_BASE_URL or ""
        ).strip():
            raise RuntimeError(
                "配置非法：KNOWLEDGE_EMBEDDING_PROVIDER=openai 时必须配置"
                " KNOWLEDGE_EMBEDDING_BASE_URL（OpenAI 兼容 Embedding 服务）。"
            )
        if self.KNOWLEDGE_RETRIEVAL_MODE not in {"dense", "bm25", "hybrid"}:
            raise RuntimeError(
                "配置非法：KNOWLEDGE_RETRIEVAL_MODE 只能为 dense / bm25 / hybrid。"
            )
        if not 0.0 <= self.KNOWLEDGE_MIN_LEXICAL_COVERAGE <= 1.0:
            raise RuntimeError("配置非法：KNOWLEDGE_MIN_LEXICAL_COVERAGE 必须在 0~1 之间。")
        if not -1.0 <= self.KNOWLEDGE_MIN_DENSE_SCORE <= 1.0:
            raise RuntimeError("配置非法：KNOWLEDGE_MIN_DENSE_SCORE 必须在 -1~1 之间。")
        if self.KNOWLEDGE_CHUNK_SIZE_TOKENS <= 0:
            raise RuntimeError("配置非法：KNOWLEDGE_CHUNK_SIZE_TOKENS 必须大于 0。")
        if not 0 <= self.KNOWLEDGE_CHUNK_OVERLAP_TOKENS < self.KNOWLEDGE_CHUNK_SIZE_TOKENS:
            raise RuntimeError(
                "配置非法：KNOWLEDGE_CHUNK_OVERLAP_TOKENS 必须 >= 0 且小于"
                " KNOWLEDGE_CHUNK_SIZE_TOKENS（否则切分步长为零或负数）。"
            )
        if self.KNOWLEDGE_RERANKER_ENABLED and not (self.KNOWLEDGE_RERANKER_MODEL or "").strip():
            raise RuntimeError("配置非法：启用 Reranker 时 KNOWLEDGE_RERANKER_MODEL 不能为空。")
        if self.KNOWLEDGE_MAX_ARCHIVE_EXPANDED_BYTES <= 0:
            raise RuntimeError("配置非法：KNOWLEDGE_MAX_ARCHIVE_EXPANDED_BYTES 必须大于 0。")
        if self.KNOWLEDGE_MAX_PAGES <= 0:
            raise RuntimeError("配置非法：KNOWLEDGE_MAX_PAGES 必须大于 0。")

    def _validate_asr_settings(self) -> None:
        error = "配置非法：ASR_BASE_URL 必须是无认证、查询参数和片段的 HTTP(S) 服务地址。"
        try:
            url = urlsplit(self.ASR_BASE_URL.strip())
            port = url.port
        except ValueError:
            raise RuntimeError(error) from None
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname or url.username is not None
            or url.query or url.fragment or port == 0
        ):
            raise RuntimeError(error)
        if not self.ASR_MODEL.strip():
            raise RuntimeError("配置非法：ASR_MODEL 不能为空。")

    def _validate_production_secrets(self) -> None:
        """P0-04 部署安全：生产环境拒绝默认凭据，强制经环境变量/Secret 注入真实值。"""
        secret = (self.SECRET_KEY or "").strip()
        if secret.lower() in _INSECURE_SECRET_KEYS or "change-me" in secret.lower() or len(secret) < 32:
            raise RuntimeError(
                "配置非法，拒绝启动：APP_ENV=production 时 SECRET_KEY 必须为"
                "至少 32 位的随机密钥，不得使用默认占位值。"
                "请通过环境变量或 Secret 注入（如 openssl rand -hex 32 生成）。"
            )
        admin_pwd = (self.ADMIN_PASSWORD or "").strip()
        if admin_pwd.lower() in _INSECURE_ADMIN_PASSWORDS or len(admin_pwd) < 12:
            raise RuntimeError(
                "配置非法，拒绝启动：APP_ENV=production 时 ADMIN_PASSWORD 必须"
                "更换为至少 12 位的强初始口令，不得使用默认值 Admin@123456 等。"
                "请通过环境变量或 Secret 注入，首次登录后立即修改。"
            )

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()
