# 统一数据接口规格书

> 2026-06-16 v2 | 对抗审阅后修正：列数精确化、行结构显式定义、SLA分层、物化策略声明

---

## 一、设计目标

MCP 侧当前通过 `_queries.py` 中 34 个 `fetch_*` 函数访问 21 张表/视图。将数据访问收敛为统一入口，由数据侧预聚合后暴露，MCP 侧只需最少参数即可获取管线所需数据。

## 二、接口形态

推荐方案：**4 个物化表（BASE TABLE），由 Dagster 管线每日写入**。所有入口均为预计算材料，非实时 VIEW。

```
unified schema (数据侧构建，Dagster 写入)
├── unified.market_bases      — 全市场日度基值（52 列，~5,200 行/日）
├── unified.style_diagnostic  — 风格诊断单日聚合（30 列，1 行/日）
├── unified.stock_metadata    — 股票元信息（15 列，~5,200 行/日）
└── unified.aux_data          — 辅助数据（按时间维度分区，见 §3.4）
```

### 接口实现约束

| 入口 | 实现类型 | 刷新方式 | 说明 |
|------|---------|---------|------|
| `market_bases` | BASE TABLE（物化） | Dagster 资产每日写入 | 依赖 120 日 K 线窗口计算，不可做 VIEW（查询会超时） |
| `style_diagnostic` | BASE TABLE（物化） | Dagster 资产每日写入 | 合并 4 张来源表 |
| `stock_metadata` | BASE TABLE（物化） | Dagster 资产每日写入 | 合并 4 张来源表 |
| `aux_data` | BASE TABLE（物化） | Dagster 分层写入 | 日度部分每日 / 月度部分每月 / 财务部分按报告期 |

### 查询范式

```sql
-- 核心 3 入口：统一 trade_date 参数
SELECT * FROM unified.market_bases WHERE trade_date = '2026-06-16';
SELECT * FROM unified.style_diagnostic WHERE trade_date = '2026-06-16';
SELECT * FROM unified.stock_metadata WHERE trade_date = '2026-06-16';

-- aux_data：按时间维度字段查询（非 trade_date）
SELECT * FROM unified.aux_data WHERE macro_month = '2026-05-01';
SELECT * FROM unified.aux_data WHERE report_date = '20260331';
SELECT * FROM unified.aux_data WHERE trade_date = '2026-06-16';  -- 仅日度子集
```

---

## 三、各接口字段规格

### 3.1 unified.market_bases（核心：管线层 3 评分引擎）

**当前来源**：`_BASES_SQL` CTE（311 行 SQL，从 `kline.daily_kline` 的 8 个裸列派生出 44 列）

**输入参数**：`trade_date`

**行结构**：每行 = 一只股票在一个交易日的全部基值指标。每日 5,200 行。

**字段清单（共 58 列）**：

#### A. 主键 + OHLCV（8 列）

| 字段 | 类型 | 来源 |
|------|------|------|
| `stock_code` | VARCHAR | kline.daily_kline |
| `trade_date` | DATE | kline.daily_kline |
| `open` | DOUBLE | kline.daily_kline |
| `high` | DOUBLE | kline.daily_kline |
| `low` | DOUBLE | kline.daily_kline |
| `close` | DOUBLE | kline.daily_kline |
| `volume` | DOUBLE | kline.daily_kline |
| `amount` | DOUBLE | kline.daily_kline |

#### B. 移动平均（5 列）

| 字段 | 定义 |
|------|------|
| `ma5` | 5 日均价 |
| `ma10` | 10 日均价 |
| `ma20` | 20 日均价 |
| `ma60` | 60 日均价 |
| `ma120` | 120 日均价 |

#### C. 成交量指标（2 列）

| 字段 | 定义 |
|------|------|
| `avg_vol_20` | 20 日均量 |
| `avg_vol_5d` | 5 日均量 |

#### D. 波动率（2 列）

| 字段 | 定义 |
|------|------|
| `std_20` | 20 日收盘价标准差 |
| `atr_pct` | 14 日 ATR（百分比） |

#### E. 极值（4 列）

| 字段 | 定义 |
|------|------|
| `max_close_20` | 20 日最高收盘价 |
| `max_close_120` | 120 日最高收盘价 |
| `min_close_20` | 20 日最低收盘价 |
| `max_close_in_20d` | 20 日内收盘价最大值 |

#### F. 震荡指标（4 列）

| 字段 | 定义 |
|------|------|
| `rsi14` | 14 日 RSI |
| `mfi14` | 14 日 MFI |
| `willr14` | 14 日 Williams %R |
| `cci14` | 14 日 CCI |

#### G. MACD（4 列）

| 字段 | 定义 |
|------|------|
| `macd_dif` | MACD DIF（当日） |
| `macd_dea` | MACD DEA（当日） |
| `macd_dif_prev` | MACD DIF（前一日） |
| `macd_dea_prev` | MACD DEA（前一日） |

#### H. OBV（3 列）

| 字段 | 定义 |
|------|------|
| `obv` | 能量潮（当日） |
| `obv_20d_high` | 20 日 OBV 最高 |
| `obv_120d_high` | 120 日 OBV 最高 |

#### I. 滞后序列（11 列）

| 字段 | 定义 |
|------|------|
| `close_prev` | 前 1 日收盘价 |
| `close_prev2` | 前 2 日收盘价 |
| `close_prev3` | 前 3 日收盘价 |
| `close_20d_ago` | 20 日前收盘价 |
| `vol_prev` | 前 1 日成交量 |
| `vol_prev2` | 前 2 日成交量 |
| `vol_prev3` | 前 3 日成交量 |
| `ma20_prev` | 前 1 日 MA20 |
| `ma20_5d_ago` | 5 日前 MA20 |
| `ma5_prev` | 前 1 日 MA5 |
| `ma60_prev` | 前 1 日 MA60 |

#### J. 滚动最小值（3 列）

| 字段 | 定义 |
|------|------|
| `min_close_in_20d` | 20 日内最低收盘价 |
| `min_close_in_120d` | 120 日内最低收盘价 |
| `min_mfi_in_20d` | 20 日内最低 MFI |

#### K. 横截面百分位排名（12 列，当日全市场 PERCENT_RANK）

| 字段 | 定义 | 消费条件 |
|------|------|---------|
| `high120_dist_pct` | 距 120 日高点距离百分位 | v1, g1 |
| `ma20_dev_pct` | MA20 偏离百分位 | v3, g3 |
| `vol_ratio_pct` | 20 日量比百分位 | v8, g8 |
| `atr_pct_rank` | ATR 百分位 | v14 |
| `boll_position_pct` | 布林带位置百分位 | v15 |
| `rsi_pct` | RSI 百分位 | v20, g20 |
| `willr_pct` | Williams %R 百分位 | v22 |
| `low20_dist_pct` | 距 20 日低点距离百分位 | g2 |
| `cum_return_20d_pct` | 20 日累计收益百分位 | v12 |
| `vol_ratio_5d_pct` | 5 日量比百分位 | v12 |
| `cci_pct` | CCI 百分位 | g16 |
| `ma20_slope_pct` | MA20 斜率百分位 | g5 |

---

### 3.2 unified.style_diagnostic（核心：管线层 1 风格检测 + 层 2 阈值调节）

**当前来源**：`external.index_style_daily` + `derived.market_breadth_daily` + `derived.style_group_daily` + `valuation.index_valuation`，4 次独立查询

**输入参数**：`trade_date`

**行结构**：**单行/交易日**。所有市场广度和风格板块排名作为该行的列（因为是当日全市场聚合值）。风格指数数据仅取 8 只关键代理指数展开为列。详细的 25 指数 × 586 板块完整数据不纳入此入口（由现有 `_queries.py` 独立查询覆盖）。

**字段清单（共 30 列）**：

#### A. 市场广度（来自 derived.market_breadth_daily，13 列）

| 字段 | 类型 | 说明 |
|------|------|------|
| `up_ratio` | DOUBLE | 上涨比例 |
| `down_ratio` | DOUBLE | 下跌比例 |
| `amount_percentile_252d` | DOUBLE | 成交额 252 日分位 |
| `above_ma20_ratio` | DOUBLE | 站上 MA20 比例 |
| `new_high_20d_count` | INTEGER | 20 日新高数量 |
| `new_low_20d_count` | INTEGER | 20 日新低数量 |
| `universe_count` | INTEGER | 全市场股票数 |
| `median_return_1d` | DOUBLE | 中位数日收益 |
| `median_return_5d` | DOUBLE | 中位数 5 日收益 |
| `limit_up_count` | INTEGER | 涨停数量 |
| `limit_down_count` | INTEGER | 跌停数量 |
| `total_amount` | DOUBLE | 全市场成交额 |
| `data_quality` | VARCHAR | 数据质量标记 |

#### B. 风格代理指数关键列（来自 external.index_style_daily，8 列）

仅取 8 只关键代理指数，按 style_role 展开：

| 字段 | 说明 |
|------|------|
| `value_proxy_ret_5d` | 价值代理指数 5 日收益 |
| `value_proxy_ret_20d` | 价值代理指数 20 日收益 |
| `growth_proxy_ret_5d` | 成长代理指数 5 日收益 |
| `growth_proxy_ret_20d` | 成长代理指数 20 日收益 |
| `large_cap_ret_5d` | 大盘代理指数 5 日收益 |
| `mid_cap_ret_5d` | 中盘代理指数 5 日收益 |
| `small_cap_ret_5d` | 小盘代理指数 5 日收益 |
| `above_ma60_ratio` | 全市场站上 MA60 比例 |

#### C. 风格板块排名（来自 derived.style_group_daily，7 列）

| 字段 | 说明 |
|------|------|
| `top_style_group_1` | 5 日收益排名第 1 的风格组 |
| `top_style_group_2` | 5 日收益排名第 2 的风格组 |
| `top_style_group_3` | 5 日收益排名第 3 的风格组 |
| `top_style_ret_1` | 第 1 名 5 日收益 |
| `top_style_ret_2` | 第 2 名 5 日收益 |
| `top_style_ret_3` | 第 3 名 5 日收益 |
| `style_breadth_up` | 全风格组上涨比例均值 |

#### D. 指数估值（来自 valuation.index_valuation，1 列）

| 字段 | 说明 |
|------|------|
| `hs300_pe_ttm` | 沪深 300 PE TTM（用于情绪栏估值阈值） |

> **注意**：完整的 25 个指数风格日度数据、7 大风格板块全量数据、586 个申万行业风格数据保留在 `external.index_style_daily`、`derived.style_group_daily`、`derived.sector_style_daily` 表中，由 `_queries.py` 独立查询覆盖。style_diagnostic 仅提供管线评分引擎所需的聚合值。

---

### 3.3 unified.stock_metadata（管线层 3 过滤 + 输出映射）

**输入参数**：`trade_date`（用于 ST 状态和筹码分布的时间点）

**行结构**：每行 = 一只股票的元数据、筹码分布和两融数据。每日 5,200 行。

**字段清单（共 15 列）**：

| 字段 | 类型 | 来源 | 说明 |
|------|------|------|------|
| `stock_code` | VARCHAR | finance.stock_info | |
| `stock_name` | VARCHAR | sector.stock_names | |
| `is_st` | BOOLEAN | finance.stock_info | ST 标识（IsSTGP 字段） |
| `industry` | VARCHAR | finance.stock_info | 所属行业 |
| `benefit_part` | DOUBLE | mcp.chip_distribution | 获利比例 |
| `avg_cost` | DOUBLE | mcp.chip_distribution | 平均成本 |
| `pct_90_low` | DOUBLE | mcp.chip_distribution | 90% 筹码低位 |
| `pct_90_high` | DOUBLE | mcp.chip_distribution | 90% 筹码高位 |
| `pct_90_con` | DOUBLE | mcp.chip_distribution | 90% 筹码集中度 |
| `pct_70_low` | DOUBLE | mcp.chip_distribution | 70% 筹码低位 |
| `pct_70_high` | DOUBLE | mcp.chip_distribution | 70% 筹码高位 |
| `pct_70_con` | DOUBLE | mcp.chip_distribution | 70% 筹码集中度 |
| `margin_balance` | DOUBLE | margin.gpjy_data | 融资余额（gpjy 关键列提取） |
| `short_balance` | DOUBLE | margin.gpjy_data | 融券余额（gpjy 关键列提取） |
| `has_margin_data` | BOOLEAN | 计算列 | 是否有两融数据覆盖（前 2000 只） |

> **两融覆盖度**：`margin.gpjy_data` 当前仅覆盖成交额前 2,000 只股票。`has_margin_data=FALSE` 表示该股票不在此范围内，`margin_balance` 和 `short_balance` 为 NULL。gpjy 的完整 36 列保留在 `margin.gpjy_data` 原表中，如需全部字段可独立查询。

---

### 3.4 unified.aux_data（工具层：多时间维度辅助数据）

**与核心 3 入口不同**：`aux_data` 不遵循 `WHERE trade_date = ?` 统一范式，因为来源数据跨越三种不同的时间维度。

**查询模式**：按对应时间列查询

```sql
-- 日度数据（债券利差、两融日度汇总、行业资金流向）
SELECT * FROM unified.aux_data WHERE trade_date = '2026-06-16';

-- 月度数据（宏观、板块两融）
SELECT * FROM unified.aux_data WHERE macro_month = '2026-05-01';

-- 季度数据（财务）
SELECT * FROM unified.aux_data WHERE report_date = '20260331';
```

**字段清单（按时间维度分组）**：

#### A. 日度组（trade_date，Phase 1 可用）

| 来源表 | 状态 | 关键字段 | 列数 |
|-------|------|---------|------|
| `external.bond_spread` | **待建** | `date`, `cn_2y/5y/10y/30y`, `us_2y/5y/10y/30y`, 各期限利差 | 12 |
| `external.margin_daily` | **待建** | `trade_date`, `sh_margin_balance`, `sz_margin_balance`, `total_balance` 等 | 6 |
| `external.industry_fund_flow` | **待建** | `trade_date`, `industry_name`, `main_net_flow` 等 | 9 |

#### B. 月度组（macro_month，已有数据）

| 来源表 | 状态 | 关键字段 | 列数 |
|-------|------|---------|------|
| `external.macro_standard` | 已有 | `month`(date), `cpi`, `ppi`, `pmi` | 3 |
| `external.macro_money_supply` | 已有 | `month`, `m2`, `m1`, `m0`, `m2_yoy`, `m1_yoy`, `m1_m2_gap`(计算列) | 7 |
| `margin.bkjy_data` | 已有 | `sector_code`, `trade_date` + BK5~BK19 | 15 |

#### C. 季度组（report_date，已有数据）

| 来源表 | 状态 | 关键字段 | 列数 |
|-------|------|---------|------|
| `finance.financial_data_range` | 已有 | `stock_code`, `report_date`, `tag_time`, `announce_time` + 99 列 FN 编码财务指标 | 103 |

---

## 四、数据新鲜度 SLA（分层）

| 入口 | 部分 | 更新频率 | 截止时间 |
|------|------|---------|---------|
| `market_bases` | 全部 | 每日 | 18:00 |
| `style_diagnostic` | 全部 | 每日 | 18:00 |
| `stock_metadata` | 元信息+筹码 | 每日 | 18:00 |
| `stock_metadata` | 两融 | 每日 | 18:00 |
| `aux_data` — 日度组 | 债券利差 | 每日 | 18:00 |
| `aux_data` — 日度组 | 两融日度汇总 | 每日 | 18:00 |
| `aux_data` — 日度组 | 行业资金流向 | 每日 | 18:00 |
| `aux_data` — 月度组 | 宏观指标 | 每月 10-15 日 | 数据发布后 24h |
| `aux_data` — 月度组 | 板块两融 | 每日 | 18:00 |
| `aux_data` — 季度组 | 财务数据 | 按财报季（4/8/10 月） | 报告期结束后 1-3 月 |

> **季度组标注**：财务数据的最新值取决于最近一期财报公告时间。例如在 6 月查询，可能拿到的是 3 月公告的 Q4/年报数据（滞后 3 个月），而非"实时"数据。MCP 侧应取 `MAX(report_date)` 作为当前可用最新报告期。

---

## 五、分阶段交付计划

### Phase 1（当前可交付）：已有数据聚合

- `unified.market_bases`：依赖 `kline.daily_kline`（已就绪）
- `unified.style_diagnostic`：依赖 4 张已有表（已就绪）
- `unified.stock_metadata`：依赖 4 张已有表（已就绪）
- `unified.aux_data` 月度组 + 季度组：依赖已有表（已就绪）

### Phase 2（待新建 3 表后就绪）：补充日度组

- 建设 `external.bond_spread`、`external.margin_daily`、`external.industry_fund_flow`
- 3 表就绪后灌入 `unified.aux_data` 日度组

### Phase 3（后续接入）：完整字段

- `margin.gpjy_data` 全 36 列接入（当前 stock_metadata 仅取 2 列关键值）
- `derived.sector_style_daily` 完整 586 行业 × 日度独立查询

---

## 六、未纳入 unified 的表（保持独立查询）

以下数据维持 `_queries.py` 中的独立查询，不纳入 unified schema（查询模式差异大）：

| 表 | 原因 |
|---|------|
| `kline.index_kline` | 按 `index_code + date_range` 查询，非按 `trade_date` |
| `kline.sector_kline` | 按 `sector_code + date_range` 查询 |
| `derived.technical_indicator` | 按 `stock_code + date_range` 查询，25 列技术指标 |
| `derived.market_snapshot` | 按 `trade_date` 全市场（可考虑后续纳入 market_bases） |
| `derived.fundamental` | 按 `stock_code + report_date` 查询 |
| `external.sentiment_desire` | 按 `symbol + trade_date` 查询 |
| `external.sentiment_focus` | 同上，LEFT JOIN |
| `external.sentiment_participation` | 同上，LEFT JOIN |
| `external.sentiment_rating` | 按 `symbol + rating_date` 查询 |
| `external.technical_rank_raw` | 按 `trade_date + rank_type` 查询 |
| `external.index_style_daily` | 完整 25 指数按 `trade_date`（仅关键列已入 style_diagnostic） |
| `derived.style_group_daily` | 完整 7 组按 `trade_date`（仅 top3 已入 style_diagnostic） |
| `derived.sector_style_daily` | 完整 586 行业按 `trade_date`（待 Phase 3） |
| `valuation.index_valuation` | 完整估值历史按 `trade_date`（仅 HS300 PE 已入 style_diagnostic） |
| `api.sector_spot` | 实时快照，按 `trade_date` 查询 |
| `api.dividend_data` | 事件数据，按 `symbol` 查询 |
| `api.inner_trade` | 事件数据，按 `symbol + date_range` 查询 |
| `api.northbound_flow` | 时序数据，按 `date_range` 查询 |
| `api.stock_announcements` | 文本数据，按 `symbol + date` 查询 |
| `api.research_reports` | 文本数据，按 `symbol + date` 查询 |
| `reference.trade_calendar` | 日历表，无参数查询 |

---

## 七、接口契约

### 查询范式

```sql
-- 核心 3 入口（统一 trade_date）
SELECT * FROM unified.market_bases WHERE trade_date = '2026-06-16';
SELECT * FROM unified.style_diagnostic WHERE trade_date = '2026-06-16';
SELECT * FROM unified.stock_metadata WHERE trade_date = '2026-06-16';

-- 辅助入口（按时间维度）
SELECT * FROM unified.aux_data WHERE trade_date = '2026-06-16';   -- 日度
SELECT * FROM unified.aux_data WHERE macro_month = '2026-05-01';  -- 月度
SELECT * FROM unified.aux_data WHERE report_date = '20260331';     -- 季度
```

### 性能要求

| 接口 | 预期行数 | 预期列数 | 查询延迟 | 实现方式 |
|------|---------|---------|---------|---------|
| `unified.market_bases` | ~5,200 | 58 | < 3s | 物化 BASE TABLE（每日预计算） |
| `unified.style_diagnostic` | 1 | 30 | < 0.1s | 物化 BASE TABLE |
| `unified.stock_metadata` | ~5,200 | 15 | < 1s | 物化 BASE TABLE |
| `unified.aux_data` | < 5,000 | 150 | < 2s | 物化 BASE TABLE（分区写入） |

### 数据更新

- `market_bases`：每日 18:00 前更新（依赖当日 K 线落库 + 120 日窗口计算）
- `style_diagnostic`：每日 18:00 前更新
- `stock_metadata`：每日 18:00 前更新（两融数据同日采集）
- `aux_data` 日度组：每日 18:00 前更新
- `aux_data` 月度组：CPI/PPI/PMI 每月 10-15 日更新，M0/M1/M2 每月中旬更新
- `aux_data` 季度组：财报公告后 1-3 个月更新（依赖上市公司公告节奏）

---

## 八、待确认事项

1. `finance.financial_data_range` 含 99 列 FN 编码字段，需数据侧提供 `FN编码 → 中文含义` 映射表
2. `margin.gpjy_data` 含 36 列（含 GP1-GP35 + trade_date），当前 stock_metadata 仅取 `margin_balance` 和 `short_balance` 两列。需确认是否需要更多列
3. `margin.bkjy_data` 含 17 列（含 BK5-BK19），需确认 BK 编码含义
4. `mcp.chip_distribution` 目前 529 万行，需确认每日更新时效
5. `unified.market_bases` 是否应包含 `days_since_120high`、`up_streak`、`vol_streak`、`vol_price_sync_ratio`（当前由独立 streak 查询计算）
6. Phase 2 中 `industry_fund_flow` 的 90 行业分类标准，需与 MCP 侧对齐
