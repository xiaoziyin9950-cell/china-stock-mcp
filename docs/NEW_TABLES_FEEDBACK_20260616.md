# 6 张新建表建议 — 数据侧反馈

> 2026-06-16 | 逐表评估数据可用性、采集成本和替代方案

---

## ✅ 接受：3 张

### 1. external.bond_spread（高优先级）— 接受

**数据源**：`akshare.bond_zh_us_rate()`，中美利差日度数据，单接口全量 4 秒。

**可获取字段**：
- 中国国债 2Y/5Y/10Y/30Y 收益率
- 美国国债对应期限收益率
- 中美各期限利差（已计算）

**可派生指标**：
- 10Y-2Y 期限利差（中美各自）
- 中美 10Y 利差

**信用利差补充**：`akshare.bond_china_yield()` 有 AAA/企业债/国债三条收益率曲线，可计算 AAA-国债信用利差，但数据仅到 2021 年。需后续寻找更优数据源（中债登 API 或 Wind 替代）。

**采集策略**：日度增量，每日 1 次 HTTP 调用。字段：`date`, `cn_2y`, `cn_5y`, `cn_10y`, `cn_30y`, `us_2y`, `us_5y`, `us_10y`, `us_30y`, `cn_term_spread_10y2y`, `us_term_spread_10y2y`, `cn_us_spread_10y`

**预估规模**：~10,000 行（2002 年至今），增量 +1 行/交易日

---

### 2. external.margin_daily（中优先级）— 接受

**数据源**：
- `akshare.macro_china_market_margin_sh()`：沪市两融日度汇总，3,931 行
- `akshare.macro_china_market_margin_sz()`：深市两融日度汇总，3,733 行

**可获取字段**（每市场）：融资余额、融资买入额、融券余额、融券卖出量、两融余额合计

**与现有数据关系**：替代 `margin.gpjy_data`（仅 20 天数据，非日度粒度）。

**采集策略**：日度增量，每日 2 次 HTTP 调用。字段：`trade_date`, `sh_margin_buy`, `sh_margin_balance`, `sh_short_balance`, `sh_total_balance`, `sz_margin_buy`, `sz_margin_balance`, `sz_short_balance`, `sz_total_balance`, `total_balance`（沪深合计）

**预估规模**：~4,000+ 行（2016 年至今），增量 +1 行/交易日

---

### 3. external.industry_fund_flow（中优先级）— 接受

**数据源**：`akshare.stock_fund_flow_industry()`，90 个行业当日资金流向，单接口全量。

**可获取字段**：行业名称、行业指数、涨跌幅、主力净流入、超大单净流入、大单净流入、中单净流入、小单净流入

**待验证**：历史日度回溯接口（`stock_sector_fund_flow_hist`），需确认参数可用性。若历史回溯不可用，则从接入首日开始积累。

**采集策略**：日度增量，每日 1 次 HTTP 调用。字段：`trade_date`, `industry_name`, `industry_index`, `pct_chg`, `main_net_flow`, `super_large_net_flow`, `large_net_flow`, `mid_net_flow`, `small_net_flow`

**预估规模**：90 行/日，12 个月约 22,500 行

---

## ✂️ 不接受：2 张（无需新建，现有数据可满足）

### 4. reference.benchmark_return（低优先级）— 不建

**原因**：`kline.index_kline` 已有沪深 300（000300.SH）和中证 500（000905.SH）的日 K 线（OHLCV），可直接计算日收益率。`external.index_style_daily` 已有 `pct_chg_1d` / `ret_5d` / `ret_20d` 等标准计算字段。

**MCP 可直接查询**：
```sql
SELECT trade_date, (close - LAG(close) OVER w) / LAG(close) OVER w AS daily_return
FROM kline.index_kline
WHERE stock_code IN ('000300.SH', '000905.SH')
WINDOW w AS (PARTITION BY stock_code ORDER BY trade_date)
```

**替代方案**：如需持久化，可在 `external.index_style_daily` 增列 `ret_1d`，而非新建整表。

---

### 5. derived.concentration_daily（低优先级）— 不建

**原因**：`kline.daily_kline` 有全市场日 K 线含成交额（6,122,065 行），可直接计算前 N 只成交额占比。

**MCP 可直接查询**：
```sql
SELECT trade_date,
       SUM(amount) AS total_amount,
       SUM(amount) FILTER (WHERE rn <= 10)  * 1.0 / SUM(amount) AS top10_ratio,
       SUM(amount) FILTER (WHERE rn <= 50)  * 1.0 / SUM(amount) AS top50_ratio,
       SUM(amount) FILTER (WHERE rn <= 100) * 1.0 / SUM(amount) AS top100_ratio
FROM (
    SELECT trade_date, amount,
           ROW_NUMBER() OVER (PARTITION BY trade_date ORDER BY amount DESC) AS rn
    FROM kline.daily_kline
) t
GROUP BY trade_date
```

**替代方案**：如需持久化，在 `derived.market_breadth_daily` 增列 `top10_concentration` / `top50_concentration` 即可，无需新建表。

---

## ✂️ 放弃：1 张（采集成本过高）

### 6. derived.earnings_surprise（中优先级）— 放弃

**致命障碍**（3 个独立问题）：

1. **无历史一致预期** — akshare 的 `stock_profit_forecast_em`（东方财富）和 `stock_profit_forecast_ths`（同花顺）都只提供当前时刻的一致预期快照，无历史值。真正的 earnings surprise 需要「公告前预期 vs 公告后实际」的时间对齐，必须每日采集积累历史。

2. **采集成本过高** — 同花顺接口为单股调用（0.6 秒/只），全量 5,000 只需约 50 分钟/次，每日运行不可接受。东方财富接口虽全量仅 4 秒，但仅覆盖 2,372 只（45%），且无季度粒度。

3. **无季度对齐** — 两个接口都只提供年度预测 EPS（2025/2026/2027/2028），而 A 股财报按 Q1/Q2/Q3/年报发布。无法将年度预测 EPS 与单季实际 EPS 精确匹配。

**最小可行替代**（如 MCP 侧坚持需要「预期差」信号）：
- 用 `stock_profit_forecast_em()` 全量快照（2,372 只，4 秒）
- 用 `mcp.fundamental` 中 TTM 实际 EPS
- 计算 `consensus_gap = (TTM_EPS − FY_forecast_EPS) / |FY_forecast_EPS|`
- 字段少、不涉及历史对齐，代价低，但只能叫「盈利缺口」不能叫「业绩超预期」

---

## 汇总

| # | 表名 | 优先级 | 决策 | 数据接口 | 日采集成本 |
|---|------|--------|------|---------|----------|
| 1 | `external.bond_spread` | 高 | ✅ 接受 | `bond_zh_us_rate` | 1 次 HTTP，4s |
| 2 | `external.margin_daily` | 中 | ✅ 接受 | `macro_china_market_margin_sh/sz` | 2 次 HTTP，2s |
| 3 | `external.industry_fund_flow` | 中 | ✅ 接受 | `stock_fund_flow_industry` | 1 次 HTTP |
| 4 | `reference.benchmark_return` | 低 | ✂️ 不建 | 现有 `index_kline` 可算 | 0 |
| 5 | `derived.concentration_daily` | 低 | ✂️ 不建 | 现有 `daily_kline` 可算 | 0 |
| 6 | `derived.earnings_surprise` | 中 | ✂️ 放弃 | 无可用历史预期数据 | — |

**接受 3 张，无需新建 2 张，放弃 1 张。总新增采集成本：每日 4 次 HTTP 调用。**
