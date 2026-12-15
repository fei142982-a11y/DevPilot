# FinPay API 规范与错误码手册

## 1. 定价接口 `POST /v2/pricing/quote`
- 金额字段统一使用 **整型分（cents）**，禁止使用浮点数直接做货币运算。
- VIP 折扣：`15%`，单笔上限 `5000` 分（50.00 元）。
- 优惠券规则：当 `stackable_with_vip=false` 且用户为 VIP 时，系统**不得叠加两种优惠**，必须取 `vip_discount` 与 `coupon_discount` 较大的一项生效。
- 税率：`6%`（四舍五入 `ROUND_HALF_UP`），在折后净额 `max(discounted_net, 0)` 上计税，免税订单除外；非免费订单实付下限为 `100` 分（1.00 元）。

## 2. 风控接口 `POST /v2/risk/evaluate`
- 滑动窗口速率限制：每名用户每 **60 秒最多允许 5 笔订单**，第 6 笔起触发 `ERR_RISK_4004` 拦截。
- 大额人工复核阈值：`200,000` 分（2,000.00 元）触发 `MANUAL_REVIEW`（`ERR_RISK_4005`）。
- 强拦截金额上限：`1,000,000` 分（10,000.00 元）触发 `BLOCK`（`ERR_RISK_4003`）。
- 禁运国家/地区代码：`KP`、`SY`、`IR`，命中直接返回 `ERR_RISK_4002`。

## 3. 清算接口 `POST /v2/settlement/batches`
- 单批次最大订单数：`500`，超出返回 `ERR_SETTLE_5003`。
- 幂等键规则：`settle:<sha256(merchant_id|settle_date|sorted_unique_order_ids)[:24]>`。
- 状态机合法流转：`PENDING -> LOCKED -> SETTLED / FAILED`，仅 `FAILED -> LOCKED` 允许重试，最多 3 次。
- 指数退避基数：`200ms`（第 1 次 `200ms`，第 2 次 `400ms`，第 3 次 `800ms`）。

## 4. 全量错误码速查表
| 错误码 | 模块 | 触发条件 | 建议动作 |
| :--- | :--- | :--- | :--- |
| `ERR_PRICE_1001` | pricing | `subtotal_cents <= 0` | 校验前端下单金额入参 |
| `ERR_PRICE_1002` | pricing | 优惠券金额或门槛为负数 | 检查营销活动配置表 |
| `ERR_RISK_4001` | risk | 命中全局黑名单 | 拒绝交易并记录审计日志 |
| `ERR_RISK_4002` | risk | 命中禁运国家代码（KP/SY/IR） | 合规拦截，不可人工放行 |
| `ERR_RISK_4003` | risk | 金额 >= 1,000,000 分 | 硬拦截并通知风控值班 |
| `ERR_RISK_4004` | risk | 60s 滑动窗口下单超 5 笔 | 引导用户稍后重试，检查误杀边界 |
| `ERR_RISK_4005` | risk | 金额 >= 200,000 分 | 转入人工复核队列 |
| `ERR_SETTLE_5001` | settlement | 重试次数 `attempt < 1` | 修复调度器入参 |
| `ERR_SETTLE_5002` | settlement | 结算批次订单列表为空 | 过滤空批次后再提交 |
| `ERR_SETTLE_5003` | settlement | 单批订单数超过 500 | 按 500 条分片拆分批次 |
| `ERR_SETTLE_5004` | settlement | 非法状态流转（如 `SETTLED -> LOCKED`） | 检查并发消费重复投递 |
| `ERR_SETTLE_5005` | settlement | 超过最大重试次数 3 次 | 转死信队列人工介入 |
