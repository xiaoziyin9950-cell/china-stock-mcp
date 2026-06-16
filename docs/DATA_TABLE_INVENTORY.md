# 数据表清单 —— china-stock-mcp 管线消费情况

> 2026-06-11 | 供数据侧（shujukuguanli）确认哪些表持续维护、哪些可下线

---

## 一、活跃使用表（管线直接消费，21 张）

### 核心数据层

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `kline.daily_kline` | `_queries.fetch_kline` / `fetch_kline_with_indicators` / `fetch_bases` / `fetch_forward_return` / `fetch_kline_amount_sum` | 全市场日K线，管线核心数据源 |
| `kline.index_kline` | `_queries.fetch_index_kline` | 申万行业指数 K 线 |

### 衍生数据层

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `derived.technical_indicator` | `_queries.fetch_kline_with_indicators` | 25 项预计算技术指标 |
| `derived.market_breadth_daily` | `_queries.fetch_market_breadth*` (4 个函数) | 市场广度（涨跌比/成交额分位/新高新低） |
| `derived.market_snapshot` | `_queries.fetch_market_snapshot` | 全市场快照 |
| `derived.style_group_daily` | `_queries.fetch_style_group_daily` | 7 大风格板块日度，行业栏核心 |
| `derived.fundamental` | `_queries.fetch_fundamental` | 财务基本面（EPS/BVPS/ROE 等） |

### 外部数据层

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `external.index_style_daily` | `_queries.fetch_index_style` | 8 只风格代理指数，风格栏核心 |
| `external.sentiment_desire` | `_queries.fetch_sentiment` | 投资者情绪（意愿） |
| `external.sentiment_focus` | `_queries.fetch_sentiment` | 投资者情绪（关注度） |
| `external.sentiment_participation` | `_queries.fetch_sentiment` | 投资者情绪（参与度） |
| `external.macro_standard` | `_queries.fetch_macro` | 宏观指标 |

### 基础信息层

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `finance.stock_info` | `_queries.fetch_stock_info` / `fetch_st_stocks` | 股票基本信息（ST/行业/市值等） |
| `sector.stock_names` | `_queries.fetch_stock_names` | 代码→名称映射 |

### API 数据层

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `api.sector_spot` | `_queries.fetch_sector_spot` | 行业热点 |
| `api.dividend_data` | `_queries.fetch_dividend` | 分红数据 |
| `api.inner_trade` | `_queries.fetch_inner_trade` | 内部交易 |
| `api.northbound_flow` | `_queries.fetch_northbound_flow` | 北向资金 |
| `api.stock_announcements` | `_queries.fetch_announcements` | 公告 |
| `api.research_reports` | `_queries.fetch_research_reports` | 研报 |

### 日历

| 表 | 查询入口 | 用途 |
|---|---------|------|
| `reference.trade_calendar` | `_queries.fetch_trade_calendar_latest` / `fetch_trade_calendar_recent` | 交易日历 |

---

## 二、建议下线表（零管线引用，共 60 张）

### A 类：`mcp.*` schema 整库（13 张，旧迁移副本）

每张都有对应的新表，完全冗余，建议整 schema 删除。

| 旧表 | 对应活跃表 | 行数 |
|------|----------|------|
| `mcp.chip_distribution` | `derived.chip_distribution`（本身也是废弃，见下方） | 529 万 |
| `mcp.fundamental` | `derived.fundamental` | 12.8 万 |
| `mcp.index_constituents` | `derived.index_constituents` | 0.4 万 |
| `mcp.market_snapshot` | `derived.market_snapshot` | 51.6 万 |
| `mcp.technical_indicator` | `derived.technical_indicator` | 163 万 |
| `mcp.technical_rank` | `external.technical_rank_raw`（本身也是废弃） | 14.6 万 |
| `mcp.macro_money_supply` | `external.macro_money_supply`（本身也是废弃） | 221 |
| `mcp.macro_standard` | `external.macro_standard` | 804 |
| `mcp.macro_stock_summary` | `external.macro_stock_summary`（本身也是废弃） | 221 |
| `mcp.sentiment_desire` | `external.sentiment_desire` | 1.6 万 |
| `mcp.sentiment_focus` | `external.sentiment_focus` | 7.7 万 |
| `mcp.sentiment_participation` | `external.sentiment_participation` | 9.7 万 |
| `mcp.sentiment_rating` | `external.sentiment_rating`（本身也是废弃） | 8.0 万 |

### B 类：`derived.*` 废弃表（3 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `derived.chip_distribution` | 529 万 | 筹码分布，数据侧已确认废弃 |
| `derived.index_constituents` | 0.4 万 | 指数成分，无消费 |
| `derived.sector_style_daily` | 62.1 万 | 板块风格日度，管线使用 `style_group_daily` 替代 |

### C 类：`external.*` 废弃表（4 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `external.macro_money_supply` | 221 | 货币供应量，未被 `fetch_macro` 使用 |
| `external.macro_money_supply_history` | 221 | 同上变体 |
| `external.macro_stock_summary` | 221 | 宏观股票汇总，未被 `fetch_macro` 使用 |
| `external.sentiment_rating` | 8.0 万 | 机构评级，仅 docstring 提到来源，无实际 SQL |
| `external.technical_rank_raw` | 14.6 万 | 技术排名，旧策略用，新管线已不上线 |

### D 类：`finance.*` 废弃表（5 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `finance.financial_data` | 0.5 万 | `get_financial_data` 实际走 `derived.fundamental` |
| `finance.financial_data_v` | 0.5 万 | 变体 |
| `finance.financial_data_range` | 12.8 万 | 变体 |
| `finance.financial_data_range_v` | 12.8 万 | 变体 |
| `finance.gpo_data` | 0.5 万 | IPO 数据，无消费 |

### E 类：`kline.*` 废弃表（1 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `kline.sector_kline` | 68.9 万 | 板块K线，无消费 |

### F 类：`margin.*` 废弃表（4 张）

| 表 | 行数 | 备注 |
|---|------|------|
| `margin.bkjy_data` | 0.5 万 | 板块融资融券 |
| `margin.gpjy_data` | 1.6 万 | 个股融资融券 |
| `margin.market_snapshot` | 0.1 万 | 融资融券快照 |
| `margin.scjy_data` | **0 行** | 完全空表 |

### G 类：`reference.*` 废弃表（9 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `reference.data_ready_status` | 6 | 数据就绪标记，无消费 |
| `reference.industry_style_group_map` | 127 | 行业→风格组映射，无消费 |
| `reference.ipo_info` | 1 | 仅 1 条 IPO 记录 |
| `reference.sector_style_group_map` | 193 | 行业→风格组映射，无消费 |
| `reference.stock_universe` | 51.6 万 | 股票池，无直接消费 |
| `reference.stock_universe_daily` | 51.6 万 | 变体 |
| `reference.trackzs_etf_info` | 6 | ETF 信息，无消费 |
| `reference.trade_calendar_range` | 105 | 变体，代码用 `trade_calendar` |
| `reference.trade_status` | 51.6 万 | 交易状态，无消费 |

### H 类：`sector.*` 废弃表（5 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `sector.relation` | 200 | 行业关系，无消费 |
| `sector.sector_constituents` | 5.1 万 | 行业成分，无消费 |
| `sector.sector_list` | 588 | 行业列表，无消费 |
| `sector.sector_names` | 984 | 行业名称，代码用 `stock_names` |
| `sector.stock_list` | 0.5 万 | 股票列表，无消费 |

### I 类：`api.*` 废弃表（6 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `api.analyst_estimates` | 1.1 万 | 分析师预测，无消费 |
| `api.board_change` | 0.8 万 | 董事会变动，无消费 |
| `api.circulate_stock_holder` | 0.3 万 | 流通股东，无消费 |
| `api.circulate_stock_holder_v` | 0.3 万 | 变体 |
| `api.hot_rank` | 804 | 热度排名，无消费 |
| `api.lockup_expiry` | 523 | 限售解禁，无消费 |

### J 类：`valuation.*` 废弃表（2 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `valuation.index_valuation` | 1.8 万 | 指数估值，无消费 |
| `valuation.more_info` | 0.3 万 | 更多估值信息，无消费 |

### K 类：`screening.*` 废弃表（1 张）

| 表 | 行数 | 废弃原因 |
|---|------|---------|
| `screening.candidate_history` | 104 | 旧策略候选历史，新管线不上线 |

---

## 三、汇总

| 状态 | 表数量 | 说明 |
|------|--------|------|
| **活跃使用** | **21** | 需持续维护，变更需通知 |
| **可下线** | **60** | 零管线引用 |
| 其中最大冗余 | 13 张 `mcp.*` + 1 张 `derived.chip_distribution` | 整 schema 删除 + 单表删除，回收数十 GB |
| 完全空表 | 1 张 `margin.scjy_data` | 0 行，可直接删除 |

## 四、数据侧行动建议（按优先级）

1. **删除 `mcp.*` schema（13 张）** — 全部是对应活跃表的旧副本，零风险，回收最多空间
2. **删除 `derived.chip_distribution`** — 数据侧已确认废弃，529 万行
3. **删除空表 `margin.scjy_data`** — 0 行
4. **其余 45 张按需清理** — 均零管线引用，可按数据侧自己节奏下线
