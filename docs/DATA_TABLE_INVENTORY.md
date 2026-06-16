# 数据表清单 —— china-stock-mcp 管线消费情况

> 2026-06-16 | 清理后版本：mcp schema 从 13 对象精简为 5 张实体表，全库 64 对象

---

## 一、架构关键：derived.* 是 VIEW，mcp.* 是物理存储

```
derived.market_snapshot     → CREATE VIEW ... AS SELECT * FROM mcp.market_snapshot
derived.technical_indicator → CREATE VIEW ... AS SELECT * FROM mcp.technical_indicator
derived.fundamental         → CREATE VIEW ... AS SELECT * FROM mcp.fundamental
derived.chip_distribution   → CREATE VIEW ... AS SELECT * FROM mcp.chip_distribution
derived.index_constituents  → CREATE VIEW ... AS SELECT * FROM mcp.index_constituents
```

**MCP 查询 derived.*，数据实际存储在 mcp.*。不可删除 mcp.* 表，否则 MCP 全部查询中断。**

---

## 二、MCP 活跃查询表（_queries.py 34 个 fetch_* 直接引用，21 张表/视图）

### 核心数据层

| 表/视图 | 类型 | 行数 | 日期范围 | 查询入口 |
|---------|------|------|---------|---------|
| `kline.daily_kline` | BASE TABLE | 6,122,065 | 2021-08-02 ~ 2026-06-16 | fetch_kline, fetch_kline_with_indicators, fetch_bases, fetch_forward_return, fetch_kline_amount_sum |
| `kline.index_kline` | BASE TABLE | 152,341 | 1999-12-30 ~ 2026-06-16 | fetch_index_kline, fetch_index_list |

### 衍生数据层（VIEW → mcp.* 实体表）

| 视图 | 物理存储 | 行数 | 日期范围 | 查询入口 |
|------|---------|------|---------|---------|
| `derived.technical_indicator` | **mcp.technical_indicator** | 1,648,969 | 2025-02-26 ~ 2026-06-16 | fetch_kline_with_indicators (LEFT JOIN) |
| `derived.market_snapshot` | **mcp.market_snapshot** | 534,435 | 2026-01-05 ~ 2026-06-16 | fetch_market_snapshot |
| `derived.fundamental` | **mcp.fundamental** | 128,196 | 2020-03-31 ~ 2026-03-31 | fetch_fundamental |
| `derived.market_breadth_daily` | BASE TABLE | 1,175 | 2021-08-03 ~ 2026-06-11 | fetch_market_breadth* (4 函数) |
| `derived.style_group_daily` | BASE TABLE | 119,259 | 2021-08-03 ~ 2026-06-11 | fetch_style_group_daily |

### 外部数据层

| 表 | 类型 | 行数 | 日期范围 | 查询入口 |
|---|------|------|---------|---------|
| `external.index_style_daily` | BASE TABLE | 152,378 | 2000-01-04 ~ 2026-06-16 | fetch_index_style |
| `external.sentiment_desire` | BASE TABLE | 15,712 | 2026-05-11 ~ 2026-06-16 | fetch_sentiment (LEFT JOIN) |
| `external.sentiment_focus` | BASE TABLE | 76,744 | 2026-04-08 ~ 2026-06-16 | fetch_sentiment (LEFT JOIN) |
| `external.sentiment_participation` | BASE TABLE | 96,813 | 2026-03-25 ~ 2026-06-16 | fetch_sentiment (LEFT JOIN) |
| `external.macro_standard` | BASE TABLE | 804 | 1986-02-01 ~ 2026-05-31 | fetch_macro |

### 基础信息层

| 表 | 类型 | 行数 | 日期范围 | 查询入口 |
|---|------|------|---------|---------|
| `finance.stock_info` | BASE TABLE | 5,008 | — | fetch_stock_info, fetch_st_stocks |
| `sector.stock_names` | BASE TABLE | 10,738 | — | fetch_stock_names |

### API 数据层

| 表 | 类型 | 行数 | 日期范围 | 查询入口 |
|---|------|------|---------|---------|
| `api.sector_spot` | BASE TABLE | 490 | 2026-05-24 ~ 2026-06-16 | fetch_sector_spot |
| `api.dividend_data` | BASE TABLE | 5,675 | — | fetch_dividend |
| `api.inner_trade` | BASE TABLE | 2,646 | 2025-01-02 ~ 2026-05-25 | fetch_inner_trade |
| `api.northbound_flow` | BASE TABLE | 2,689 | 2014-11-17 ~ 2026-06-15 | fetch_northbound_flow |
| `api.stock_announcements` | BASE TABLE | 1,791,352 | 2022-05-11 ~ 2026-05-23 | fetch_announcements |
| `api.research_reports` | BASE TABLE | 61,967 | 2017-03-07 ~ 2026-05-23 | fetch_research_reports |

### 日历

| 表 | 类型 | 行数 | 日期范围 | 查询入口 |
|---|------|------|---------|---------|
| `reference.trade_calendar` | BASE TABLE | 107 | 2026-01-05 ~ 2026-06-16 | fetch_trade_calendar_latest, fetch_trade_calendar_recent |

---

## 三、MCP 物理存储表（mcp schema，5 张 BASE TABLE）

这些是 `derived.*` VIEW 的底层存储，由 Dagster 管线写入。**不可删除**：

| 表 | 行数 | 日期范围 | 用途 |
|---|------|---------|------|
| `mcp.market_snapshot` | 534,435 | 2026-01-05 ~ 2026-06-16 | 全市场行情快照（PE/PB/PS/市值/涨跌幅/量比/换手率/股息率） |
| `mcp.technical_indicator` | 1,648,969 | 2025-02-26 ~ 2026-06-16 | 25 项技术指标（MA/RSI/ATR/MACD/KDJ/布林带/振幅） |
| `mcp.fundamental` | 128,196 | 2020-03-31 ~ 2026-03-31 | 基本面数据（Q1/Q2/Q3/年报，含 EPS/BVPS/ROE 等） |
| `mcp.chip_distribution` | 5,293,807 | 2021-12-14 ~ 2026-06-11 | 筹码分布 |
| `mcp.index_constituents` | 4,335 | 2026-05-30 ~ 2026-06-16 | 10 个核心指数成分股 |

---

## 四、本次清理：已删除的 8 个 mcp.* 冗余 VIEW

这些是 `SELECT * FROM external.*` 的直通视图，零业务逻辑，8 个全部已 DROP：

| 已删除 VIEW | 原指向 | 删除前行数 |
|------------|-------|----------|
| `mcp.sentiment_focus` | external.sentiment_focus | 76,744 |
| `mcp.sentiment_desire` | external.sentiment_desire | 15,712 |
| `mcp.sentiment_participation` | external.sentiment_participation | 96,813 |
| `mcp.sentiment_rating` | external.sentiment_rating | 30 |
| `mcp.technical_rank` | external.technical_rank_raw | 164,254 |
| `mcp.macro_money_supply` | external.macro_money_supply | 221 |
| `mcp.macro_standard` | external.macro_standard | 804 |
| `mcp.macro_stock_summary` | external.macro_stock_summary | 221 |

---

## 五、管线内部表（Dagster 读写，非 MCP 直接查询，19 张）

这些表由 Dagster 管线维护，作为数据中间层或参考数据，未出现在 `_queries.py` SQL 中：

| 表 | 类型 | 行数 | 说明 |
|---|------|------|------|
| `reference.data_ready_status` | BASE TABLE | 7 | MCP 计算前置门控，health_check 写入 |
| `reference.trade_status` | BASE TABLE | 529,224 | 每日交易状态，health_check 写入 |
| `reference.stock_universe` | BASE TABLE | 529,224 | 股票池日度快照 |
| `reference.stock_universe_daily` | VIEW | 529,224 | stock_universe 扩展视图 |
| `reference.trade_calendar_range` | BASE TABLE | 105 | 交易日历冗余副本 |
| `reference.industry_style_group_map` | BASE TABLE | 127 | 行业→风格组映射 |
| `reference.sector_style_group_map` | BASE TABLE | 193 | 板块→风格组映射 |
| `reference.ipo_info` | BASE TABLE | 1 | IPO 信息 |
| `reference.trackzs_etf_info` | BASE TABLE | 6 | ETF 跟踪信息 |
| `derived.sector_style_daily` | BASE TABLE | 621,153 | 板块风格日度数据 |
| `external.technical_rank_raw` | BASE TABLE | 164,254 | 技术选股排名（30 种类型） |
| `external.macro_money_supply` | BASE TABLE | 221 | 货币供应量 |
| `external.macro_stock_summary` | BASE TABLE | 221 | 宏观股票汇总 |
| `external.sentiment_rating` | BASE TABLE | 30 | 机构评级（2026-06-16 当日） |
| `finance.financial_data_range` | BASE TABLE | 128,196 | 财务数据宽表（99 列 FN 编码） |
| `finance.financial_data` | BASE TABLE | 5,146 | 财务数据窄表 |
| `finance.gpo_data` | BASE TABLE | 5,209 | IPO 数据 |
| `kline.sector_kline` | BASE TABLE | 690,922 | 板块 K 线 |
| `valuation.index_valuation` | BASE TABLE | 17,903 | 指数估值历史 |

---

## 六、未消费数据层（管线写入但 MCP 未查询，12 张）

| 表 | 行数 | 说明 |
|---|------|------|
| `api.analyst_estimates` | 11,480 | 分析师预测 |
| `api.board_change` | 9,129 | 董事会变动 |
| `api.circulate_stock_holder` | 3,479 | 流通股东 |
| `api.circulate_stock_holder_v` | 3,479 | 流通股东视图 |
| `api.hot_rank` | 904 | 热度排名 |
| `api.lockup_expiry` | 554 | 限售解禁 |
| `valuation.more_info` | 7,709 | 更多估值信息 |
| `finance.financial_data_v` | 5,146 | 财务数据视图 |
| `finance.financial_data_range_v` | 128,196 | 财务数据宽表视图 |
| `margin.bkjy_data` | 5,858 | 板块融资融券 |
| `margin.gpjy_data` | 21,196 | 个股融资融券 |
| `margin.market_snapshot` | 883 | 融资融券快照 |

---

## 七、参考数据层（静态/低频，6 张）

| 表 | 行数 | 说明 |
|---|------|------|
| `sector.relation` | 200 | 行业关系 |
| `sector.sector_constituents` | 51,307 | 行业成分股 |
| `sector.sector_list` | 588 | 行业列表 |
| `sector.sector_names` | 984 | 行业名称 |
| `sector.stock_list` | 5,211 | 股票列表 |
| `screening.candidate_history` | 104 | 选股候选历史 |

---

## 八、空表

| 表 | 说明 |
|---|------|
| `margin.scjy_data` | 0 行，完全空表 |

---

## 九、已确认待接入（7 张，2026-06-16 确认）

这些表已存在于数据库，经数据侧确认管线可以接入，待 MCP 侧新增 `fetch_*` 查询：

| 表 | 当前行数 | 优先级 | 接入用途 |
|---|------|--------|---------|
| `derived.chip_distribution` | 5,293,807 | **高** | 筹码分布 → 价值条件 v24（低位筹码集中）/ 成长条件 g24（筹码发散） |
| `external.macro_money_supply` | 221 | **高** | M0/M1/M2 货币供应 → M1-M2 剪刀差补充宏观流动性维度 |
| `finance.financial_data_range` | 128,196 | **高** | 99 列财务宽表 → 营收增速/利润增速等成长因子，补充成长网条件 |
| `valuation.index_valuation` | 17,903 | **中** | 指数 PE/PB 分位 → 替代情绪栏硬编码 25/75 阈值，估值分位锚定 |
| `margin.bkjy_data` | 5,858 | **中** | 板块融资融券 → 板块杠杆情绪 |
| `margin.gpjy_data` | 21,196 | **中** | 个股融资融券 → 个股杠杆情绪，情绪栏加权因子 |
| `derived.sector_style_daily` | 621,153 | **中** | 申万行业级风格日度 → 行业栏轮动检测，比 style_group_daily 粒度更细 |

---

## 十、新建表提案 — 数据侧反馈（2026-06-16）

6 张新建表建议提交数据侧审核后，反馈如下（详见 `NEW_TABLES_FEEDBACK_20260616.md`）：

### ✅ 接受（3 张）

| 表 | 优先级 | 数据源 | 日采集成本 | 预估规模 |
|---|--------|------|----------|---------|
| `external.bond_spread` | **高** | `akshare.bond_zh_us_rate()` | 1 次 HTTP，4s | ~10,000 行（2002 年至今） |
| `external.margin_daily` | 中 | `macro_china_market_margin_sh/sz` | 2 次 HTTP，2s | ~4,000 行（2016 年至今） |
| `external.industry_fund_flow` | 中 | `stock_fund_flow_industry` | 1 次 HTTP | ~22,500 行/年 |

**接入用途**：
- `bond_spread`：中美利差 + 期限利差 → 宏观流动性维度，补充情绪栏
- `margin_daily`：沪深两融日度汇总 → 替代 `margin.gpjy_data`（仅 20 天数据），杠杆情绪日度跟踪
- `industry_fund_flow`：90 行业资金流向 → 行业栏主力资金检测，比 sector_style_daily 多资金维度

### ✂️ 无需新建（2 张）

| 表 | 原因 | 替代方案 |
|---|------|---------|
| `reference.benchmark_return` | `kline.index_kline` 已有沪深 300/中证 500 的 OHLCV，可直接计算日收益率 | 在 `_queries.py` 新增 `fetch_benchmark_return` 查询现有表 |
| `derived.concentration_daily` | `kline.daily_kline` 有全市场成交额，可直接计算前 N 只占比 | 在 `_queries.py` 新增 `fetch_concentration` 查询现有表 |

### ✂️ 放弃（1 张）

| 表 | 致命障碍 |
|---|---------|
| `derived.earnings_surprise` | 无历史一致预期数据（akshare 仅提供当前快照）；单股调用 0.6s/只，全量需 50 分钟；仅年度预测无季度对齐 |

**最小替代**：用 `stock_profit_forecast_em()` 全量快照 + `mcp.fundamental` TTM EPS 计算「盈利缺口」，但非严格 earnings surprise。

---

## 十一、汇总

| 分类 | 数量 | 说明 |
|------|------|------|
| **MCP 直接查询** | 21 张 | _queries.py 34 个 fetch_* 函数引用 |
| **MCP 物理存储（mcp.*）** | 5 张 | derived.* VIEW 的底层实体表，不可删除 |
| **已确认待接入 — 存量** | **7 张** | 数据库已存在，待统一接口对接 |
| **新建表 — 已接受** | **3 张** | bond_spread、margin_daily、industry_fund_flow |
| **新建表 — 无需新建** | **2 张** | 现有数据可满足，MCP 侧新增查询即可 |
| **新建表 — 放弃** | **1 张** | earnings_surprise，无可用数据源 |
| **管线内部** | 14 张 | Dagster 读写，非 MCP 查询 |
| **未消费** | 10 张 | 管线写入但 MCP 未查询 |
| **参考数据** | 6 张 | 静态/低频参考 |
| **空表** | 1 张 | margin.scjy_data (0 行) |
| **已清理** | 8 张 | mcp.* 冗余 VIEW（本次 DROP） |
| **总计当前** | **64 对象** | 8 schema，56 BASE TABLE + 7 VIEW + 1 空表 |
| **规划新增** | **+3 张** | bond_spread、margin_daily、industry_fund_flow |

## 十二、与上版（2026-06-11）的关键差异

| 差异 | 旧结论 | 修正后 |
|------|--------|--------|
| mcp.* 与 derived.* 关系 | mcp 是旧副本，derived 是活跃表 | **derived 是 VIEW，mcp 是物理存储。不可删除 mcp。** |
| mcp schema 处理 | 建议整 schema 删除 13 张 | 已删除 8 张冗余 VIEW，保留 5 张实体表 |
| chip_distribution 状态 | 列为废弃 | 确认有 derived.chip_distribution VIEW 引用 + **已确认接入管线** |
| index_constituents 状态 | 列为废弃 | 确认有 derived.index_constituents VIEW 引用，属活跃表 |

## 十三、本次更新（2026-06-16）

| 变更 | 说明 |
|------|------|
| 新增「已确认待接入 — 存量」7 张 | chip_distribution、macro_money_supply、financial_data_range、index_valuation、margin.bkjy_data、margin.gpjy_data、sector_style_daily |
| 新建表提案获数据侧反馈 | 接受 3 张（bond_spread、margin_daily、industry_fund_flow），无需新建 2 张（benchmark_return、concentration_daily），放弃 1 张（earnings_surprise） |
| 管线内部 19→14 | macro_money_supply、financial_data_range、index_valuation、sentiment_rating、sector_style_daily 转入「待接入」 |
| 未消费 12→10 | margin.bkjy_data、margin.gpjy_data 转入「待接入」 |
| 统一接口规格书 v1 | `docs/UNIFIED_DATA_INTERFACE.md`，4 入口架构初稿 |
| 对抗审阅修正 | 15 项发现，全部归类处置 → v2 发布 |
| 统一接口规格书 v2 | `docs/UNIFIED_DATA_INTERFACE.md`，列数精确化、行结构显式定义、SLA 分层、物化策略声明、分阶段交付 |
| 清理计划不再逐表接入 | 改为数据侧聚合统一接口后一次性对接 |
