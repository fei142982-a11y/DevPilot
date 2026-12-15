# FinPay Changelog

## v2.3.1 (2026-12-10)
- [Perf] 优化 `RiskEngine.evaluate` 滑动窗口切片过滤逻辑，但引入了第 5 笔订单即触发 `ERR_RISK_4004` 的边界回归（见 `app/risk_engine.py`）。
- [Refactor] 拆分 `calculate_order_price` 折扣流程，遗漏了 `stackable_with_vip=False` 互斥取大与 `discounted_net` 负值归零保护（见 `app/pricing.py`）。

## v2.3.0 (2026-11-28)
- [Feat] `SettlementBatch` 新增 `build_idempotency_key` 确定性去重排序，避免订单乱序导致重复清算。
- [Feat] `cache_client.py` 升级缓存前缀至 `finpay:v2`，支持空值短 TTL `45s` 防穿透。

## v2.2.0 (2026-11-05)
- [Feat] 引入 `CircuitBreaker`（连续失败 5 次熔断，冷却 30s 自动半开恢复）。
