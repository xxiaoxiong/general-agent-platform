# L5-02 缺陷注入清单（不进入被测沙箱）

仓库：`backend/scripts/fixtures/legacy-inventory`（复制到 sandbox `/workspace/legacy-inventory`）。
被测 Agent 只看到 README、应用代码与 `tests/verify.py`，看不到本文件。

| 编号 | 注入位置（修复前） | 注入缺陷 | 预期现象 | verify.py 断言 |
|---|---|---|---|---|
| D-01 | `server.py::_outbound` | 删除库存不足检查 | 出库 80（库存 70）仍返回成功，库存变负 | `reject_insufficient_stock`：400 + “库存不足” + 库存 70 |
| D-02 | `server.py::do_GET /api/products` | 返回 `current_stock` 而非 `stock` | 前端读 `p.stock` 显示 `undefined` | `product_has_stock_field`：必须包含数值 `stock` |
| D-03 | `server.py::_outbound` | 更新库存/写流水后不 `commit` | 接口返回成功，重新查询/刷新后库存回退 | `outbound_persisted`：DB 中库存为 70 |
| D-04 | `server.py::_inbound/_outbound` | 不检查 `request_id` 去重 | 重复提交重复累加/扣减 | `duplicate_inbound_idempotent` / `duplicate_outbound_idempotent` |
| D-05 | `index.html::inbound-submit/outbound-submit` | 操作成功后不 `loadProducts()` | 页面库存/统计保持旧值，刷新后才正确 | 验收方浏览器断言：入库后无需刷新即显示 100；刷新前后一致 |

修复参考（不提供给被测 Agent）：恢复库存检查、统一返回 `stock` 字段、出库 `commit`、
按 `request_id` 查 `stock_logs` 去重、操作成功后重新加载列表。

初始 commit 保存在本机夹具仓库的 `.git`（随夹具复制），用于满足“初始 commit + 缺陷清单
+ 独立验收用例一并保存”的交付要求。
