# FinPay Settlement & Risk Service (DevPilot Demo Sandbox Repo)

`FinPay` 是 DevPilot 的内置演示与评测代码仓，模拟一个电商支付清算与风控核心服务。

## 目录结构
- `app/config.py`：风控阈值、结算重试、缓存 TTL 与系统费率常量。
- `app/pricing.py`：订单定价、VIP 折扣、满减优惠券与税费计算引擎。
- `app/risk_engine.py`：滑动窗口频控、黑名单/高危国家拦截、大额人工复核与熔断器。
- `app/settlement.py`：幂等结算批次状态机（`PENDING -> LOCKED -> SETTLED / FAILED`）与指数退避重试。
- `app/cache_client.py`：分布式缓存 Key 规范、空值防穿透与锁续期策略。
- `docs/api_spec.md`：对外接口契约、错误码（`ERR_PRICE_*` / `ERR_RISK_*` / `ERR_SETTLE_*`）与限流说明。
- `docs/runbook.md`：线上告警排障手册（对账延迟、幂等冲突、Redis 抖动、风控误杀）。
- `docs/changelog.md`：版本变更与回归排查线索。
- `tests/`：pytest 单元测试套件。
