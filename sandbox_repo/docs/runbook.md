# FinPay 线上运维与故障排查手册 (Runbook)

## SOP-01：清算批次报 `ERR_SETTLE_5003` 批量失败
- **根因**：上游对账导出未分片，单批订单数超过 `CONFIG.settlement_max_batch_size`（500）。
- **排查步骤**：
  1. 检查 `app/settlement.py` 中 `SettlementBatch.__post_init__` 校验日志，确认实际 `len(order_ids)`。
  2. 将上游批次按 500 条切片重新生成，每个切片会自动生成独立的 `build_idempotency_key`。
  3. 严禁直接调大 `settlement_max_batch_size` 超过 1000，避免单事务锁表超过 `settlement_lock_ttl_seconds`（30s）。

## SOP-02：正常用户 1 分钟下第 5 单就触发 `ERR_RISK_4004` 误杀
- **现象**：客服反馈高活跃用户在 60 秒内下满第 5 单即被拦截，与 SLA 承诺「每分钟允许 5 笔」不符。
- **排查定位**：核查 `app/risk_engine.py` 中 `RiskEngine.evaluate` 滑动窗口判定条件，确认是否误用了 `>=` 而非 `>`。
- **恢复动作**：将边界条件修复为 `len(history) > CONFIG.risk_max_orders_per_window` 并运行 `tests/test_risk_engine.py` 验证通过。

## SOP-03：Redis 缓存穿透与分布式锁提前过期
- **防穿透规范**：查无商户时写入 `NULL_SENTINEL`（`__FINPAY_NULL__`）并设置短 TTL `45s`（`CONFIG.cache_null_ttl_seconds`）；正常数据 TTL 为 `300s`。
- **锁续期规范**：结算锁 TTL 为 `30s`，Watchdog 每 `10s`（`CONFIG.lock_renew_interval_seconds`）检查并续期一次，Key 命名必须带 `finpay:v2:lock:` 前缀。

## SOP-04：VIP 叠加不可叠加券出现优惠超额或负税费
- **现象**：财务对账发现部分 VIP 订单同时扣减了 VIP 折扣和非叠加券，极端场景甚至算出负数税费。
- **排查定位**：检查 `app/pricing.py` 中 `calculate_order_price` 的 `stackable_with_vip` 互斥分支和 `discounted_net < 0` 钳位逻辑。
- **应急止损**：若线上紧急止损，先在活动配置端临时关闭非叠加券发放，同时提交补丁修复代码并补齐回归单测。
