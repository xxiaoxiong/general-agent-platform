"""L3-01 库存管理系统：sandbox 内直连接口核对（重复提交幂等）。

运行（sandbox 容器内）：
    docker cp backend/scripts/l3_01_api_check.py gap-sbx-36-g1:/workspace/tool-outputs/
    docker exec gap-sbx-36-g1 python3 /workspace/tool-outputs/l3_01_api_check.py
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8080"
REQ_IN = f"e2e-dup-in-{int(time.time() * 1000)}"
REQ_OUT = f"e2e-dup-out-{int(time.time() * 1000)}"


def _req(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8") or "{}"
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"raw": body[:500]}
        return exc.code, parsed


def _product(sku: str) -> dict:
    _code, products = _req("/api/products")
    return next((item for item in products if item.get("sku") == sku), {})


def main() -> int:
    checks: list[dict] = []
    product = _product("ACC-001")
    checks.append({"check": "product_exists", "product": product,
                   "passed": bool(product)})
    pid = product.get("id")
    stock_before = product.get("stock")

    first = _req("/api/inbound", "POST", {
        "product_id": pid, "quantity": 10, "request_id": REQ_IN})
    second = _req("/api/inbound", "POST", {
        "product_id": pid, "quantity": 10, "request_id": REQ_IN})
    after_in = _product("ACC-001")
    checks.append({
        "check": "duplicate_inbound",
        "first": first, "second": second, "stock": after_in.get("stock"),
        "passed": first[0] == 200 and str(first[1].get("success")) == "True"
        and second[1].get("duplicate") is True
        and after_in.get("stock") == (stock_before or 0) + 10,
    })

    first_out = _req("/api/outbound", "POST", {
        "product_id": pid, "quantity": 10, "request_id": REQ_OUT})
    second_out = _req("/api/outbound", "POST", {
        "product_id": pid, "quantity": 10, "request_id": REQ_OUT})
    after_out = _product("ACC-001")
    expected_out = (after_in.get("stock") or 0) - 10
    checks.append({
        "check": "duplicate_outbound",
        "first": first_out, "second": second_out, "stock": after_out.get("stock"),
        "expected_stock": expected_out,
        "passed": first_out[0] == 200
        and (first_out[1].get("success") is True or first_out[1].get("new_stock") is not None)
        and second_out[1].get("duplicate") is True
        and after_out.get("stock") == expected_out,
    })

    result = "passed" if all(item.get("passed") for item in checks) else "failed"
    print(json.dumps({"checks": checks, "result": result}, ensure_ascii=False, indent=2))
    return 0 if result == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
