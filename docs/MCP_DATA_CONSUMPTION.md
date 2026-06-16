# MCP 数据消费清单

> 2026-06-16 | 提交数据侧，用于设计统一数据接口

---

## 消费层级说明

| 标记 | 含义 |
|------|------|
| **P** | 管线核心（`market_engine.run()` 调用链，评分必需） |
| **T** | 工具层（`server.py` MCP 工具直接暴露给 Agent） |
| **新增** | 当前数据库已存在但 MCP 尚未接入 |
| **待建** | 数据侧已接受，待新建表 |

---

## 一、K 线数据（1 表）

| 表 | 层级 | 消费列 | 用途 |
|---|------|------|------|
| `kline.daily_kline` | **P** | `stock_code`, `trade_date`, `open`, `high`, `low`, `close`, `volume`, `amount` | 全部 29 条件的基值来源。窗口函数派生 MA/RSI/MACD/ATR/布林带/OBV/百分位排名等 ~44 列 |

**查询模式**：按 `trade_date` 查全市场 ~5,200 只股票的当日 + 历史窗口数据（最长 250 日）。这是管线最核心的查询，占全部 SQL 计算量的 90%+。

---

## 二、风格诊断数据（3 表，全 P 级）

| 表 | 消费列 | 用途 |
|---|------|------|
| `external.index_style_daily` | `index_code`, `style_role`, `ret_5d`, `ret_20d`, `above_ma60` | 风格栏（价值/成长代理指数对比）+ 规模栏（大盘/中盘/小盘对比） |
| `derived.market_breadth_daily` | `up_ratio`, `down_ratio`, `amount_percentile_252d`, `above_ma20_ratio`, `new_high_20d_count`, `new_low_20d_count`, `universe_count`, `median_return_1d`, `median_return_5d`, `limit_up_count`, `limit_down_count`, `total_amount`, `data_quality` | 情绪栏四指标综合评分（上涨比例/成交额分位/站上MA20比例/新高新低差） |
| `derived.style_group_daily` | `style_group`, `avg_ret_5d`, `avg_ret_20d`, `breadth_up_ratio`, `rank_ret_5d`, `rank_ret_20d` | 行业栏 7 大风格组 top 3 领涨检测 |

**查询模式**：均按 `trade_date` 单日查询，返回 ~8-50 行。

---

## 三、股票元数据（2 表）

| 表 | 层级 | 消费列 | 用途 |
|---|------|------|------|
| `finance.stock_info` | **P** | `stock_code`, `IsSTGP`, `industry` | ST 过滤（排除 ST 股票出榜）+ 行业归属 |
| `sector.stock_names` | **P** | `stock_code`, `stock_name` | 输出中的股票名称映射 |

**查询模式**：全量查询（~5,000-10,000 行），低频。

---

## 四、工具层数据（14 表，全 T 级）

管线不消费，仅由 MCP 工具直接暴露给 Agent 使用。

| 表 | 对应工具 | 查询模式 |
|---|---------|---------|
| `kline.index_kline` | `get_index_kline` | 按 `index_code` + 日期范围 |
| `derived.technical_indicator` | `get_hist_data`（含指标） | 按 `stock_code` + 日期范围 |
| `derived.market_snapshot` | `get_market_snapshot` | 按 `trade_date`（全市场） |
| `derived.fundamental` | `get_financial_data` | 按 `stock_code` |
| `external.sentiment_desire` | `get_investor_sentiment` | 按 `symbol` + `trade_date` |
| `external.sentiment_focus` | `get_investor_sentiment` | 同上，LEFT JOIN |
| `external.sentiment_participation` | `get_investor_sentiment` | 同上，LEFT JOIN |
| `external.macro_standard` | `get_macro_data` | 按 `indicator` 筛选 |
| `api.sector_spot` | `get_sector_spot` | 按 `trade_date` |
| `api.dividend_data` | `get_dividend_data` | 按 `symbol` |
| `api.inner_trade` | `get_inner_trade` | 按 `symbol` + 日期范围 |
| `api.northbound_flow` | `get_northbound_flow` | 按日期范围 |
| `api.stock_announcements` | `get_news` | 按 `symbol` + `trade_date` |
| `api.research_reports` | `get_news` | 按 `symbol` + `trade_date` |
| `reference.trade_calendar` | `get_time_info` | 无参数（取最新交易日） |

---

## 五、新增 — 存量表待接入（7 表）

数据库已存在，当前未消费，待统一接口对接。

| 表 | 层级 | 关键列 | 接入用途 |
|---|------|------|---------|
| `derived.chip_distribution` | **P** | `benefit_part`, `avg_cost`, `pct_90_low/high/con`, `pct_70_low/high/con` | 筹码分布 → 新增价值条件（低位筹码集中）/ 成长条件（筹码发散） |
| `external.macro_money_supply` | **P** | `month`, `m2`, `m1`, `m0`, `m2_yoy`, `m1_yoy` | M1-M2 剪刀差 → 宏观流动性维度，补充情绪栏 |
| `finance.financial_data_range` | **P** | `stock_code`, `report_date` + ~99 列 FN 编码财务指标 | 营收增速/利润增速/ROE → 补充成长网基本面条件 |
| `valuation.index_valuation` | **P** | `index_code`, `pe_ttm`, `pe_rolling`, `pb`, `index_close` | PE/PB 历史分位 → 替代情绪栏硬编码 25/75 阈值 |
| `margin.gpjy_data` | **P** | `stock_code`, `trade_date` + GP1~GP35 | 个股融资融券 → 情绪栏加权因子 |
| `margin.bkjy_data` | **P** | `sector_code`, `trade_date` + BK5~BK19 | 板块融资融券 → 行业栏杠杆情绪 |
| `derived.sector_style_daily` | **P** | `sector_code`, `sector_name`, `ret_1d/5d/20d`, `amount`, `volatility_20d` | 申万行业级轮动 → 行业栏细粒度检测 |

**查询模式**：
- 筹码分布 / 融资融券 / 行业风格：按 `trade_date` 查全市场
- 宏观 / 估值：按月份或 `trade_date` 查单行
- 财务：按 `stock_code` + `report_date` 查

---

## 六、新增 — 待建表（3 表，数据侧已接受）

| 表 | 层级 | 数据源 | 关键字段 | 接入用途 |
|---|------|------|------|---------|
| `external.bond_spread` | **P** | `akshare.bond_zh_us_rate()` | `date`, `cn_2y/5y/10y/30y`, `us_2y/5y/10y/30y`, 各期限利差 | 中美利差 + 期限利差 → 宏观流动性，情绪栏补充 |
| `external.margin_daily` | **P** | `macro_china_market_margin_sh/sz` | `trade_date`, `sh_margin_balance`, `sz_margin_balance`, `total_balance` 等 | 沪深两融日度汇总 → 替代 `margin.gpjy_data`（仅 20 天数据） |
| `external.industry_fund_flow` | **P** | `stock_fund_flow_industry` | `trade_date`, `industry_name`, `main_net_flow`, `super_large_net_flow` 等 | 90 行业资金流向 → 行业栏主力资金检测 |

---

## 汇总

| 分类 | 数量 | 表名 |
|------|------|------|
| **P 级 — 管线核心（已有）** | 6 | daily_kline, index_style_daily, market_breadth_daily, style_group_daily, stock_info, stock_names |
| **T 级 — 工具层（已有）** | 15 | index_kline, technical_indicator, market_snapshot, fundamental, sentiment_desire/focus/participation, macro_standard, sector_spot, dividend_data, inner_trade, northbound_flow, stock_announcements, research_reports, trade_calendar |
| **P 级 — 存量待接入** | 7 | chip_distribution, macro_money_supply, financial_data_range, index_valuation, gpjy_data, bkjy_data, sector_style_daily |
| **P 级 — 待建** | 3 | bond_spread, margin_daily, industry_fund_flow |
| **合计** | **31** | |

### 查询模式归类

| 模式 | 表数 | 说明 |
|------|------|------|
| 按 `trade_date` 全市场 | 9 | daily_kline + 风格 3 表 + 筹码 + 融资融券 2 + 行业风格 + market_snapshot |
| 按 `trade_date` 单行/少量 | 5 | market_breadth + bond_spread + margin_daily + index_valuation + macro_money_supply |
| 按 `trade_date` + 行业/板块 | 2 | industry_fund_flow + sector_spot |
| 按 `stock_code` + 日期 | 5 | technical_indicator, fundamental, financial_data_range, sentiment 3 表 |
| 按 `symbol` 或日期范围 | 5 | inner_trade, northbound_flow, announcements, research_reports, index_kline |
| 全量（元数据） | 3 | stock_info, stock_names, dividend_data |
| 无参数 | 2 | trade_calendar, macro_standard |
