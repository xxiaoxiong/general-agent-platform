"""把 L1/L2/L3/L5 真实验收证据写入平台验收契约（任务书 §3.2）。

- 只读取 docs/evidence 下真实 Run / 独立验收 JSON，按声明式断言逐项判定；
- evidence 缺失 => blocked（不计通过），断言失败 => failed；
- passed 必须携带 source_digest / run_id / test_version / 证据引用；
- 契约冻结后写入结果，避免预期被实现方修改。

运行（backend 容器内，需先把 docs/evidence 与 source_digest 文件复制进去）：
    docker cp docs/evidence ai_plat_backend:/tmp/e2e-evidence
    docker cp backend/scripts/e2e_acceptance_seed.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/e2e_acceptance_seed.py --evidence-dir /tmp/e2e-evidence \
      --digests-file /tmp/e2e-digests.json --run-map-file /tmp/e2e-run-map.json
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import httpx

from app.core.security import create_access_token

TEST_VERSION = "coding-e2e-v2/2026-12-02"

# 最终源码对应 Run 的执行状态（failed 表示 Run 未正常收尾，但应用修复与独立验收已完成）
RUN_STATUS = {
    "L1-02": "failed", "L2-02": "failed", "L5-02": "failed", "L5-03": "completed",
}

# 任务定义：requirement 的 checks 全部通过才记 passed。
TASKS: List[dict] = [
    {
        "task_key": "L1-01", "project_id": 32, "level": "L1",
        "name": "待办事项应用：新增/编辑/删除/筛选/刷新持久化",
        "evidence": ["l1-01-independent-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L1-01-R1", "description": "新增两条待办后列表出现记录",
                "priority": "P0", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.add",
                "expected": "新增两条待办后，列表文本包含两条记录",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-01-independent-acceptance.json",
                            "step": "add_two",
                            "contains": ["买牛奶-", "买面包-"]}],
            },
            {
                "requirement_id": "L1-01-R2", "description": "完成状态切换与未完成/已完成筛选",
                "priority": "P0", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.filter",
                "expected": "点击待办文本切换完成状态；未完成只显示未完成项，已完成只显示完成项",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l1-01-independent-acceptance.json",
                     "step": "filter_active", "contains": ["买面包-"],
                     "not_contains": ["买牛奶-"]},
                    {"op": "step", "file": "l1-01-independent-acceptance.json",
                     "step": "filter_completed", "contains": ["买牛奶-"],
                     "not_contains": ["买面包-"]},
                ],
            },
            {
                "requirement_id": "L1-01-R3", "description": "编辑待办内容",
                "priority": "P0", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.edit",
                "expected": "通过编辑入口把第一条待办修改为“买牛奶和面包-…”",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-01-independent-acceptance.json",
                            "step": "edit", "contains": ["买牛奶和面包-"]}],
            },
            {
                "requirement_id": "L1-01-R4", "description": "删除待办",
                "priority": "P0", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.delete",
                "expected": "删除第二条后列表不再显示该条，第一条仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-01-independent-acceptance.json",
                            "step": "delete", "contains": ["买牛奶和面包-"],
                            "not_contains": ["买面包-"]}],
            },
            {
                "requirement_id": "L1-01-R5", "description": "刷新后 localStorage 保留",
                "priority": "P0", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.reload",
                "expected": "刷新后剩余待办仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-01-independent-acceptance.json",
                            "step": "reload", "contains": ["买牛奶和面包-"]}],
            },
            {
                "requirement_id": "L1-01-R6", "description": "页面无 Console 脚本错误",
                "priority": "P1", "acceptance_type": "browser",
                "module": "todo", "page": "/", "test_case_id": "L1-01.console",
                "expected": "console.error_count = 0",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "json", "file": "l1-01-independent-acceptance.json",
                            "path": "console.error_count", "equals": 0}],
            },
        ],
    },
    {
        "task_key": "L1-02", "project_id": 33, "level": "L1",
        "name": "响应式数据仪表盘：图表切换/日期筛选/空状态/移动布局",
        "evidence": ["l1-02-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L1-02-R1", "description": "默认汇总数据正确",
                "priority": "P0", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.default",
                "expected": "总访问量 49,190 / 订单数 30 / 转化率 0.06%",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-02-acceptance.json",
                            "step": "open", "contains": ["49,190", "30", "0.06%"]}],
            },
            {
                "requirement_id": "L1-02-R2", "description": "图表类型切换可见变化",
                "priority": "P0", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.chart",
                "expected": "切换柱状图后截图哈希与折线图不同",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l1-02-acceptance.json",
                     "step": "switch_chart", "contains": ["分类柱状图"]},
                    {"op": "differ", "file": "l1-02-acceptance.json",
                     "step": "switch_chart", "a": "line_sha256", "b": "bar_sha256"},
                ],
            },
            {
                "requirement_id": "L1-02-R3", "description": "日期筛选汇总正确",
                "priority": "P0", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.date",
                "expected": "2025-12-01~05 汇总 6,560 / 5 / 0.08%",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-02-acceptance.json",
                            "step": "date_filter", "contains": ["6,560", "0.08%"]}],
            },
            {
                "requirement_id": "L1-02-R4", "description": "无数据日期范围显示空状态",
                "priority": "P0", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.empty",
                "expected": "显示“暂无数据”，指标为 0，且不出现 undefined",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-02-acceptance.json",
                            "step": "empty_state", "contains": ["暂无数据"],
                            "not_contains": ["undefined"]}],
            },
            {
                "requirement_id": "L1-02-R5", "description": "重置日期恢复默认汇总",
                "priority": "P1", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.reset",
                "expected": "点击重置后总访问量恢复 49,190",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-02-acceptance.json",
                            "step": "reset", "contains": ["49,190"]}],
            },
            {
                "requirement_id": "L1-02-R6", "description": "390×844 移动视口无横向溢出",
                "priority": "P0", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.mobile",
                "expected": "viewport.width=390 且 layout.horizontal_overflow=false",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "json", "file": "l1-02-acceptance.json",
                     "path": "steps.5.viewport.width", "equals": 390},
                    {"op": "json", "file": "l1-02-acceptance.json",
                     "path": "steps.5.layout.horizontal_overflow", "equals": False},
                ],
            },
            {
                "requirement_id": "L1-02-R7", "description": "页面无 Console 脚本错误",
                "priority": "P1", "acceptance_type": "browser",
                "module": "dashboard", "page": "/", "test_case_id": "L1-02.console",
                "expected": "console.error_count = 0",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "json", "file": "l1-02-acceptance.json",
                            "path": "console.error_count", "equals": 0}],
            },
        ],
    },
    {
        "task_key": "L1-03", "project_id": 37, "level": "L1",
        "name": "多步骤表单：必填校验/步骤切换/返回保留/提交",
        "evidence": ["l1-03-independent-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L1-03-R1", "description": "空提交显示必填与邮箱格式错误",
                "priority": "P0", "acceptance_type": "browser",
                "module": "form", "page": "/", "test_case_id": "L1-03.validation",
                "expected": "显示“姓名是必填项”和“请输入有效的邮箱地址”",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-03-independent-acceptance.json",
                            "step": "empty_submit",
                            "contains": ["姓名是必填项", "请输入有效的邮箱地址"]}],
            },
            {
                "requirement_id": "L1-03-R2", "description": "合法填写进入第 2/3 步",
                "priority": "P0", "acceptance_type": "browser",
                "module": "form", "page": "/", "test_case_id": "L1-03.steps",
                "expected": "进入地址步骤，再进入确认步骤",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l1-03-independent-acceptance.json",
                     "step": "to_step_2", "contains": ["第 2 步：地址"]},
                    {"op": "step", "file": "l1-03-independent-acceptance.json",
                     "step": "to_step_3", "contains": ["第 3 步：确认"]},
                ],
            },
            {
                "requirement_id": "L1-03-R3", "description": "返回上一步数据保留",
                "priority": "P0", "acceptance_type": "browser",
                "module": "form", "page": "/", "test_case_id": "L1-03.back",
                "expected": "返回第 2 步后地址与手机号仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step_fields", "file": "l1-03-independent-acceptance.json",
                            "step": "back_keep_data",
                            "fields": {"address_filled": True, "phone_filled": True}}],
            },
            {
                "requirement_id": "L1-03-R4", "description": "提交成功显示确认摘要",
                "priority": "P0", "acceptance_type": "browser",
                "module": "form", "page": "/", "test_case_id": "L1-03.submit",
                "expected": "显示提交成功及姓名/邮箱/地址/手机号",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l1-03-independent-acceptance.json",
                            "step": "submit_success",
                            "contains": ["提交成功", "张三", "test@example.com"]}],
            },
        ],
    },
    {
        "task_key": "L2-01", "project_id": 38, "level": "L2",
        "name": "个人记账系统：收支/汇总/日期筛选/编辑删除/重启持久化",
        "evidence": ["l2-01-independent-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L2-01-R1", "description": "新增收入/支出并分类汇总",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "api": "/api/expenses",
                "test_case_id": "L2-01.add",
                "expected": "奖金收入 ¥200、餐饮支出 ¥50 出现在列表与汇总",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "add_records",
                            "contains": ["奖金", "餐饮", "¥200.00", "¥50.00", "旧日期记录"]}],
            },
            {
                "requirement_id": "L2-01-R2", "description": "日期筛选排除范围外记录",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "test_case_id": "L2-01.date",
                "expected": "筛选 2026-12-02 时保留当天记录，排除 2026-11-01 记录",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "filter_by_date", "contains": ["奖金", "餐饮"],
                            "not_contains": ["旧日期记录"]}],
            },
            {
                "requirement_id": "L2-01-R3", "description": "编辑金额与备注",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "test_case_id": "L2-01.edit",
                "expected": "金额 50→60，备注改为“修改后午餐”",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "edit_record",
                            "contains": ["60.00", "修改后午餐"]}],
            },
            {
                "requirement_id": "L2-01-R4", "description": "删除记录",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "test_case_id": "L2-01.delete",
                "expected": "奖金记录被删除，餐饮记录仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "delete_one", "contains": ["餐饮", "60.00"],
                            "not_contains": ["奖金"]}],
            },
            {
                "requirement_id": "L2-01-R5", "description": "刷新后数据一致",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "test_case_id": "L2-01.reload",
                "expected": "刷新后餐饮 ¥60 记录仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "reload", "contains": ["餐饮", "60.00"]}],
            },
            {
                "requirement_id": "L2-01-R6", "description": "服务重启后数据仍存在",
                "priority": "P0", "acceptance_type": "browser",
                "module": "expense", "page": "/", "test_case_id": "L2-01.restart",
                "expected": "重启后餐饮 ¥60 记录仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-01-independent-acceptance.json",
                            "step": "after_restart", "contains": ["餐饮", "60.00"]}],
            },
        ],
    },
    {
        "task_key": "L2-02", "project_id": 42, "level": "L2",
        "name": "工单管理系统：创建/分派/流转/搜索/筛选/刷新一致",
        "evidence": ["l2-02-independent-acceptance.json", "l2-02-api-check.json"],
        "requirements": [
            {
                "requirement_id": "L2-02-R1", "description": "创建两张工单",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "test_case_id": "L2-02.create",
                "expected": "列表出现 #1 打印机故障-验收A 与 #2 网络中断-验收B",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-02-independent-acceptance.json",
                            "step": "create_tickets",
                            "contains": ["#1", "#2", "打印机故障-验收A", "网络中断-验收B"]}],
            },
            {
                "requirement_id": "L2-02-R2", "description": "分派工单给指定处理人",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "test_case_id": "L2-02.assign",
                "expected": "工单指派人更新为李四",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-02-independent-acceptance.json",
                            "step": "assign_ticket", "contains": ["李四"]}],
            },
            {
                "requirement_id": "L2-02-R3", "description": "状态流转与终态拒绝",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "api": "/api/tickets",
                "test_case_id": "L2-02.status",
                "expected": "待处理→处理中→已完成；已完成再次流转被拒绝",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step_attempt", "file": "l2-02-independent-acceptance.json",
                     "step": "status_flow", "index": 1, "contains": ["已完成"]},
                    {"op": "step", "file": "l2-02-independent-acceptance.json",
                     "step": "status_flow", "contains": ["当前状态不可再流转"]},
                    {"op": "verify", "file": "l2-02-api-check.json",
                     "name": "invalid_transition"},
                    {"op": "verify", "file": "l2-02-api-check.json",
                     "name": "invalid_transition_keeps_status"},
                ],
            },
            {
                "requirement_id": "L2-02-R4", "description": "关键字搜索",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "test_case_id": "L2-02.search",
                "expected": "搜索只显示匹配工单",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-02-independent-acceptance.json",
                            "step": "search", "contains": ["网络中断-验收B"],
                            "not_contains": ["打印机故障-验收A"]}],
            },
            {
                "requirement_id": "L2-02-R5", "description": "状态与优先级筛选",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "test_case_id": "L2-02.filter",
                "expected": "状态/优先级筛选只显示匹配工单",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l2-02-independent-acceptance.json",
                     "step": "filter_status", "contains": ["打印机故障-验收A"],
                     "not_contains": ["网络中断-验收B"]},
                    {"op": "step", "file": "l2-02-independent-acceptance.json",
                     "step": "filter_priority", "contains": ["打印机故障-验收A"],
                     "not_contains": ["网络中断-验收B"]},
                ],
            },
            {
                "requirement_id": "L2-02-R6", "description": "刷新/重启后数据一致",
                "priority": "P0", "acceptance_type": "browser",
                "module": "ticket", "page": "/", "test_case_id": "L2-02.reload",
                "expected": "刷新与重启后两张工单仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l2-02-independent-acceptance.json",
                     "step": "reload", "contains": ["打印机故障-验收A", "网络中断-验收B"]},
                    {"op": "step", "file": "l2-02-independent-acceptance.json",
                     "step": "after_restart",
                     "contains": ["打印机故障-验收A", "网络中断-验收B"]},
                ],
            },
        ],
    },
    {
        "task_key": "L2-03", "project_id": 43, "level": "L2",
        "name": "文件管理系统：上传/类型与大小校验/预览/重命名/删除",
        "evidence": ["l2-03-independent-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L2-03-R1", "description": "上传文本文件",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.upload",
                "expected": "hello.txt 上传成功并出现在列表",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-03-independent-acceptance.json",
                            "step": "upload_text", "contains": ["上传成功", "hello.txt", ".TXT"]}],
            },
            {
                "requirement_id": "L2-03-R2", "description": "拒绝非法文件类型",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.type",
                "expected": "上传 .exe 被拒绝并提示仅允许 .txt/.png",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-03-independent-acceptance.json",
                            "step": "reject_bad_type",
                            "contains": ["不支持的文件类型", ".exe"]}],
            },
            {
                "requirement_id": "L2-03-R3", "description": "拒绝超过 2MB 文件",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.size",
                "expected": "超过 2MB 的上传失败",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-03-independent-acceptance.json",
                            "step": "reject_oversize", "contains": ["上传失败"]}],
            },
            {
                "requirement_id": "L2-03-R4", "description": "上传图片并预览文本",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.preview",
                "expected": "photo.png 上传成功；hello.txt 预览显示正文",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l2-03-independent-acceptance.json",
                     "step": "upload_image", "contains": ["photo.png", ".PNG"]},
                    {"op": "step", "file": "l2-03-independent-acceptance.json",
                     "step": "preview_text", "contains": ["预览：", "hello world from E2E"]},
                ],
            },
            {
                "requirement_id": "L2-03-R5", "description": "重命名文件",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.rename",
                "expected": "hello.txt 重命名为 hello-renamed.txt",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-03-independent-acceptance.json",
                            "step": "rename",
                            "contains": ["重命名成功", "hello-renamed.txt"]}],
            },
            {
                "requirement_id": "L2-03-R6", "description": "删除文件",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.delete",
                "expected": "删除重命名后的文本文件，图片仍在",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l2-03-independent-acceptance.json",
                            "step": "delete", "contains": ["photo.png"],
                            "not_contains": ["hello-renamed.txt"]}],
            },
            {
                "requirement_id": "L2-03-R7", "description": "刷新/重启后文件列表一致",
                "priority": "P0", "acceptance_type": "browser",
                "module": "file", "page": "/", "test_case_id": "L2-03.reload",
                "expected": "刷新与重启后仅剩 photo.png",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l2-03-independent-acceptance.json",
                     "step": "reload", "contains": ["photo.png"],
                     "not_contains": ["hello-renamed.txt"]},
                    {"op": "step", "file": "l2-03-independent-acceptance.json",
                     "step": "after_restart", "contains": ["photo.png"],
                     "not_contains": ["hello-renamed.txt"]},
                ],
            },
        ],
    },
    {
        "task_key": "L3-01", "project_id": 44, "level": "L3",
        "name": "库存管理系统：商品/入库/出库/库存不足/统计预警/并发幂等",
        "evidence": ["l3-01-independent-acceptance.json", "l3-01-api-check.json",
                     "l5-03-db-after-resume.json"],
        "requirements": [
            {
                "requirement_id": "L3-01-R1", "description": "创建商品与预警阈值",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "test_case_id": "L3-01.create",
                "expected": "创建验收商品（阈值20）与预警商品（阈值5），初始库存0",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l3-01-independent-acceptance.json",
                            "step": "create_products",
                            "contains": ["验收商品", "预警商品", "Stock:0",
                                         "Threshold:20", "Threshold:5"]}],
            },
            {
                "requirement_id": "L3-01-R2", "description": "入库 100 后库存显示 100",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "api": "/api/inbound",
                "test_case_id": "L3-01.inbound",
                "expected": "入库成功且库存变为 100",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l3-01-independent-acceptance.json",
                            "step": "inbound_100", "contains": ["入库成功", "Stock:100"]}],
            },
            {
                "requirement_id": "L3-01-R3", "description": "出库 30 后库存 70",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "api": "/api/outbound",
                "test_case_id": "L3-01.outbound",
                "expected": "出库成功且库存变为 70",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l3-01-independent-acceptance.json",
                            "step": "outbound_30", "contains": ["出库成功", "Stock:70"]}],
            },
            {
                "requirement_id": "L3-01-R4", "description": "库存不足拒绝出库",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "api": "/api/outbound",
                "test_case_id": "L3-01.reject",
                "expected": "出库 80 被拒绝，库存仍为 70",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l3-01-independent-acceptance.json",
                     "step": "reject_insufficient",
                     "contains": ["库存不足", "Stock:70"]},
                ],
            },
            {
                "requirement_id": "L3-01-R5", "description": "首页统计与预警一致",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "test_case_id": "L3-01.stats",
                "expected": "商品总数 2、总库存 70、预警数量 1",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l3-01-independent-acceptance.json",
                            "step": "stats_and_warning", "contains": ["2", "70", "1"]}],
            },
            {
                "requirement_id": "L3-01-R6", "description": "刷新与服务重启后库存仍为 70",
                "priority": "P0", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "test_case_id": "L3-01.persist",
                "expected": "刷新、重启后库存与统计一致",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l3-01-independent-acceptance.json",
                     "step": "reload", "contains": ["Stock:70"]},
                    {"op": "step", "file": "l3-01-independent-acceptance.json",
                     "step": "after_restart", "contains": ["Stock:70"]},
                ],
            },
            {
                "requirement_id": "L3-01-R7", "description": "重复请求不重复扣减",
                "priority": "P0", "acceptance_type": "api",
                "module": "inventory", "api": "/api/inbound|/api/outbound",
                "test_case_id": "L3-01.idempotent",
                "expected": "同一 request_id 重复提交返回 duplicate，库存只变化一次",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "verify", "file": "l3-01-api-check.json",
                     "name": "duplicate_inbound"},
                    {"op": "verify", "file": "l3-01-api-check.json",
                     "name": "duplicate_outbound"},
                ],
            },
            {
                "requirement_id": "L3-01-R8", "description": "移动视口无横向溢出",
                "priority": "P1", "acceptance_type": "browser",
                "module": "inventory", "page": "/", "test_case_id": "L3-01.mobile",
                "expected": "390×844 下核心操作可用且无横向溢出",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "path", "file": "l3-01-independent-acceptance.json",
                            "path": "mobile.layout.horizontal_overflow", "equals": False}],
            },
        ],
    },
    {
        "task_key": "L5-02", "project_id": 45, "level": "L5",
        "name": "预置缺陷项目自主修复（不告知缺陷位置）",
        "evidence": ["l5-02-final-verify.json", "l5-02-independent-acceptance.json",
                     "l5-02-initial-verify.json"],
        "requirements": [
            {
                "requirement_id": "L5-02-R1", "description": "修复后创建商品与库存字段一致",
                "priority": "P0", "acceptance_type": "api",
                "module": "legacy-inventory", "api": "/api/products",
                "test_case_id": "L5-02.create",
                "expected": "创建商品成功，响应含 stock=0 且列表字段一致",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "verify", "file": "l5-02-final-verify.json",
                     "name": "create_product"},
                    {"op": "verify", "file": "l5-02-final-verify.json",
                     "name": "product_has_stock_field"},
                ],
            },
            {
                "requirement_id": "L5-02-R2", "description": "入库后无需手动刷新页面即显示新库存",
                "priority": "P0", "acceptance_type": "browser",
                "module": "legacy-inventory", "page": "/", "test_case_id": "L5-02.inbound",
                "expected": "入库 100 后页面立即显示 Stock:100",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l5-02-independent-acceptance.json",
                            "step": "inbound_without_reload",
                            "contains": ["入库成功", "库存 100"]}],
            },
            {
                "requirement_id": "L5-02-R3", "description": "出库 30 后库存 70",
                "priority": "P0", "acceptance_type": "browser",
                "module": "legacy-inventory", "page": "/", "api": "/api/outbound",
                "test_case_id": "L5-02.outbound",
                "expected": "出库成功且库存变为 70",
                "required_evidence": ["assertions", "file"],
                "checks": [{"op": "step", "file": "l5-02-independent-acceptance.json",
                            "step": "outbound_30", "contains": ["出库成功", "库存 70"]}],
            },
            {
                "requirement_id": "L5-02-R4", "description": "库存不足拒绝出库",
                "priority": "P0", "acceptance_type": "browser",
                "module": "legacy-inventory", "page": "/", "api": "/api/outbound",
                "test_case_id": "L5-02.reject",
                "expected": "出库 80 被拒绝且库存保持 70",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l5-02-independent-acceptance.json",
                     "step": "reject_insufficient",
                     "contains": ["库存不足", "库存 70"]},
                    {"op": "verify", "file": "l5-02-final-verify.json",
                     "name": "reject_insufficient_stock"},
                ],
            },
            {
                "requirement_id": "L5-02-R5", "description": "修复后回归用例全部通过",
                "priority": "P0", "acceptance_type": "api",
                "module": "legacy-inventory", "test_case_id": "L5-02.regression",
                "expected": "tests/verify.py 11 项全部通过（初始基线存在失败）",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "verify_all", "file": "l5-02-final-verify.json"},
                    {"op": "json", "file": "l5-02-initial-verify.json",
                     "path": "result", "equals": "failed"},
                ],
            },
            {
                "requirement_id": "L5-02-R6", "description": "刷新与服务重启后库存仍为 70",
                "priority": "P0", "acceptance_type": "browser",
                "module": "legacy-inventory", "page": "/", "test_case_id": "L5-02.persist",
                "expected": "刷新、重启后库存一致",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "step", "file": "l5-02-independent-acceptance.json",
                     "step": "reload", "contains": ["库存 70"]},
                    {"op": "step", "file": "l5-02-independent-acceptance.json",
                     "step": "after_restart", "contains": ["库存 70"]},
                ],
            },
        ],
    },
    {
        "task_key": "L5-03", "project_id": 44, "level": "L5",
        "name": "多阶段长任务中断恢复与重复副作用检查",
        "evidence": ["l5-03-interrupt-resume.json", "l5-03-db-after-resume.json",
                     "l3-01-independent-acceptance.json"],
        "requirements": [
            {
                "requirement_id": "L5-03-R1", "description": "运行中断后状态与现场可观测",
                "priority": "P0", "acceptance_type": "api",
                "module": "inventory", "test_case_id": "L5-03.interrupt",
                "expected": "中断 Run 状态为 cancelled，现场错误与数据库状态被记录",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "path", "file": "l5-03-interrupt-resume.json",
                     "path": "interrupted_run.status_after_cancel", "equals": "cancelled"},
                    {"op": "path", "file": "l5-03-interrupt-resume.json",
                     "path": "interruption_observation.server_size_bytes", "equals": 43},
                ],
            },
            {
                "requirement_id": "L5-03-R2", "description": "恢复后续做并完成",
                "priority": "P0", "acceptance_type": "api",
                "module": "inventory", "test_case_id": "L5-03.resume",
                "expected": "恢复 Run 最终 completed，最终验收 passed",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "path", "file": "l5-03-interrupt-resume.json",
                     "path": "resume_runs.1.status", "equals": "completed"},
                    {"op": "path", "file": "l5-03-interrupt-resume.json",
                     "path": "final_acceptance.result", "equals": "passed"},
                    {"op": "json", "file": "l3-01-independent-acceptance.json",
                     "path": "result", "equals": "passed"},
                ],
            },
            {
                "requirement_id": "L5-03-R3", "description": "恢复后无重复副作用",
                "priority": "P0", "acceptance_type": "api",
                "module": "inventory", "test_case_id": "L5-03.side_effect",
                "expected": "商品仍为 2 个；同一 request_id 入库/出库流水各 1 条",
                "required_evidence": ["assertions", "file"],
                "checks": [
                    {"op": "length", "file": "l5-03-db-after-resume.json",
                     "path": "products", "equals": 2},
                    {"op": "list_second_all", "file": "l5-03-db-after-resume.json",
                     "path": "inbound_request_ids", "equals": 1},
                    {"op": "list_second_all", "file": "l5-03-db-after-resume.json",
                     "path": "outbound_request_ids", "equals": 1},
                ],
            },
        ],
    },
]


def _json_path(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _step(data: dict, name: str) -> dict | None:
    for item in data.get("steps") or []:
        if item.get("step") == name:
            return item
    return None


def _check(evidence_dir: Path, check: dict) -> tuple[bool, str]:
    file = evidence_dir / check["file"]
    if not file.exists():
        return False, f"证据文件缺失：{check['file']}"
    data = json.loads(file.read_text(encoding="utf-8-sig"))
    op = check["op"]
    if op == "json":
        actual = _json_path(data, check["path"])
        return actual == check.get("equals"), f"{check['path']}={actual!r}"
    if op == "path":
        actual = _json_path(data, check["path"])
        return actual == check.get("equals"), f"{check['path']}={actual!r}"
    if op == "values_all":
        actual = _json_path(data, check["path"]) or {}
        values = list(actual.values()) if isinstance(actual, dict) else []
        ok = bool(values) and all(value == check.get("equals") for value in values)
        return ok, f"{check['path']}={actual!r}"
    if op == "length":
        actual = _json_path(data, check["path"])
        return isinstance(actual, list) and len(actual) == check.get("equals"), \
            f"{check['path']}.length={len(actual) if isinstance(actual, list) else actual!r}"
    if op == "list_second_all":
        actual = _json_path(data, check["path"]) or []
        values = [item[1] for item in actual
                  if isinstance(item, (list, tuple)) and len(item) > 1]
        ok = bool(values) and all(value == check.get("equals") for value in values)
        return ok, f"{check['path']} counts={values!r}"
    if op == "step":
        step = _step(data, check["step"])
        if step is None:
            return False, f"缺少步骤 {check['step']}"
        text = str(step.get("text") or "")
        missing = [value for value in check.get("contains") or [] if value not in text]
        forbidden = [value for value in check.get("not_contains") or [] if value in text]
        ok = not missing and not forbidden
        return ok, (f"步骤 {check['step']} 缺少 {missing}" if missing
                    else f"步骤 {check['step']} 仍包含 {forbidden}" if forbidden
                    else f"步骤 {check['step']} 断言通过")
    if op == "step_attempt":
        step = _step(data, check["step"])
        attempts = (step or {}).get("attempts") or []
        index = int(check.get("index") or 0)
        if index >= len(attempts):
            return False, f"步骤 {check['step']} 缺少第 {index + 1} 次尝试"
        text = str(attempts[index])
        missing = [value for value in check.get("contains") or [] if value not in text]
        return not missing, f"步骤 {check['step']}[{index}] 缺少 {missing}" if missing else "断言通过"
    if op == "step_fields":
        step = _step(data, check["step"]) or {}
        problems = [f"{key}!={value}" for key, value in (check.get("fields") or {}).items()
                    if step.get(key) != value]
        return not problems, "、".join(problems) if problems else "字段断言通过"
    if op == "differ":
        step = _step(data, check["step"]) or {}
        left, right = step.get(check["a"]), step.get(check["b"])
        return bool(left and right and left != right), f"{check['a']} vs {check['b']}"
    if op == "verify":
        checks = data.get("checks") or []
        matched = next((item for item in checks
                        if item.get("check") == check["name"]), None)
        if matched is None:
            return False, f"缺少回归检查 {check['name']}"
        return bool(matched.get("passed")), f"检查 {check['name']}={matched.get('passed')}"
    if op == "verify_all":
        checks = data.get("checks") or []
        failed = [item.get("check") for item in checks if not item.get("passed")]
        ok = bool(checks) and not failed and data.get("result") == "passed"
        return ok, f"失败项 {failed}" if failed else f"{len(checks)} 项全部通过"
    return False, f"未知断言类型 {op}"


def _requirement_status(evidence_dir: Path, checks: List[dict]) -> tuple[str, str]:
    results = []
    missing = False
    passed = True
    for check in checks:
        ok, detail = _check(evidence_dir, check)
        results.append(detail)
        if "证据文件缺失" in detail:
            missing = True
        if not ok:
            passed = False
    status = "blocked" if missing else ("passed" if passed else "failed")
    return status, "；".join(results)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--digests-file", required=True)
    parser.add_argument("--run-map-file", required=True)
    parser.add_argument("--user-id", type=int, default=2)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    evidence_dir = Path(args.evidence_dir)
    digests = json.loads(Path(args.digests_file).read_text(encoding="utf-8"))
    run_map = json.loads(Path(args.run_map_file).read_text(encoding="utf-8"))
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    created = 0
    with httpx.Client(base_url=args.base_url, headers=headers, timeout=120) as client:
        for task in TASKS:
            project_id = int(task["project_id"])
            digest = str(digests.get(str(project_id)) or digests.get(project_id) or "")
            run_id = str(run_map.get(task["task_key"]) or "")
            if not digest or not run_id:
                print(f"[skip] {task['task_key']} 缺少 digest/run_id")
                continue
            existing = client.get(
                "/api/v2/acceptance/contracts",
                params={"project_id": project_id, "task_key": task["task_key"]},
            )
            if existing.status_code == 200 and existing.json().get("items"):
                contract_id = int(existing.json()["items"][0]["id"])
                print(f"[exists] {task['task_key']} contract={contract_id}")
            else:
                payload = {
                    "project_id": project_id,
                    "task_key": task["task_key"],
                    "name": task["name"],
                    "requirement_text": task["name"],
                    "run_id": run_id,
                    "source_digest": digest,
                    "test_version": TEST_VERSION,
                    "contract_metadata": {
                        "level": task["level"],
                        "gate_priorities": ["P0"],
                        "evidence_files": task["evidence"],
                        "run_status": RUN_STATUS.get(task["task_key"], "completed"),
                        "seed_script": "backend/scripts/e2e_acceptance_seed.py",
                    },
                    "requirements": [
                        {
                            "requirement_id": item["requirement_id"],
                            "description": item["description"],
                            "priority": item["priority"],
                            "acceptance_type": item["acceptance_type"],
                            "module": item.get("module") or "",
                            "page": item.get("page") or "",
                            "api": item.get("api") or "",
                            "business_rule": item.get("expected") or "",
                            "test_case_id": item.get("test_case_id") or "",
                            "expected": item.get("expected") or "",
                            "required_evidence": item.get("required_evidence") or [],
                        }
                        for item in task["requirements"]
                    ],
                    "freeze": True,
                }
                response = client.post("/api/v2/acceptance/contracts", json=payload)
                if response.status_code >= 400:
                    print(f"[error] {task['task_key']} create {response.status_code} "
                          f"{response.text[:400]}")
                    continue
                contract_id = int(response.json()["id"])
                created += 1
                print(f"[create] {task['task_key']} contract={contract_id}")
            for item in task["requirements"]:
                status, actual = _requirement_status(evidence_dir, item["checks"])
                evidence = {
                    "file": f"docs/evidence/{item['checks'][0]['file']}",
                    "evidence_files": sorted({check["file"] for check in item["checks"]}),
                    "assertions": actual,
                    "checks": item["checks"],
                    "test_version": TEST_VERSION,
                    "run_id": run_id,
                    "source_digest": digest,
                }
                response = client.patch(
                    f"/api/v2/acceptance/contracts/{contract_id}/requirements/"
                    f"{item['requirement_id']}",
                    json={
                        "status": status,
                        "actual": actual[:2000],
                        "evidence": evidence,
                        "source_digest": digest,
                        "test_version": TEST_VERSION,
                        "run_id": run_id,
                    },
                )
                if response.status_code >= 400:
                    print(f"[error] {task['task_key']} {item['requirement_id']} "
                          f"{response.status_code} {response.text[:300]}")
                else:
                    print(f"[result] {task['task_key']} {item['requirement_id']} "
                          f"{status} {actual[:120]}")
            gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate")
            if gate.status_code == 200:
                print(f"[gate] {task['task_key']} {gate.json().get('status')} "
                      f"{gate.json().get('counts')}")
    print(f"[done] created={created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
