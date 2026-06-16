"""数据查询共享层 —— MCP 侧所有 SQL 集中于此。

一个查询模式一个函数。Tool 和 agent 都通过此模块获取数据，不直接写 SQL。

符合 BOUNDARY.md §7.9 规则 2：
  - 连接入口唯一：data_access.get_conn()
  - SQL 知识局部化：此文件
  - 只读：所有查询为 SELECT
  - 参数化：禁止 f-string SQL 注入
"""

from __future__ import annotations

import pandas as pd


# ═══════════════════════════════════════════════════════════════════
# kline.daily_kline — 日K线
# ═══════════════════════════════════════════════════════════════════

def fetch_kline(conn, stock_code: str, start: str, end: str) -> pd.DataFrame:
    """单只股票日K线（OHLCV）。"""
    return conn.execute(
        "SELECT * FROM kline.daily_kline "
        "WHERE stock_code = ? AND trade_date BETWEEN ? AND ? "
        "ORDER BY trade_date",
        [stock_code, start, end],
    ).fetchdf()


def fetch_kline_with_indicators(conn, stock_code: str, start: str, end: str) -> pd.DataFrame:
    """单只股票日K线 + 25 项预计算技术指标（LEFT JOIN derived.technical_indicator）。"""
    return conn.execute(
        "SELECT k.*, "
        "  t.ma5, t.ma10, t.ma20, t.ma60, t.ma120, t.ma250, "
        "  t.rsi6, t.rsi14, t.atr14, "
        "  t.macd_dif, t.macd_dea, t.macd_bar, "
        "  t.kdj_k, t.kdj_d, t.kdj_j, "
        "  t.boll_upper, t.boll_mid, t.boll_lower, "
        "  t.high_20, t.high_60, t.low_20, t.amplitude_20, "
        "  t.consecutive_low_vol_days "
        "FROM kline.daily_kline k "
        "LEFT JOIN derived.technical_indicator t "
        "  ON k.stock_code = t.stock_code AND k.trade_date = t.trade_date "
        "WHERE k.stock_code = ? AND k.trade_date BETWEEN ? AND ? "
        "ORDER BY k.trade_date",
        [stock_code, start, end],
    ).fetchdf()


def fetch_kline_amount_sum(conn, trade_date: str) -> float:
    """全市场某日成交额汇总（用于跨源交叉验证）。"""
    result = conn.execute(
        "SELECT SUM(amount) FROM kline.daily_kline WHERE trade_date = ?",
        [trade_date],
    ).fetchone()[0]
    return float(result) if result else 0.0


def fetch_kline_trade_dates(conn, end_date: str) -> pd.DataFrame:
    """获取 end_date 及之前的所有交易日（用于采样）。"""
    return conn.execute(
        "SELECT DISTINCT trade_date FROM kline.daily_kline "
        "WHERE trade_date <= ? ORDER BY trade_date DESC",
        [end_date],
    ).fetchdf()


def fetch_forward_return(conn, trade_date: str, horizon: int) -> pd.DataFrame:
    """trade_date 之后第 horizon 个交易日的 forward return。"""
    return conn.execute(
        "WITH current AS ("
        "  SELECT stock_code, close AS close_t0 "
        "  FROM kline.daily_kline WHERE trade_date = ?"
        "), "
        "ranked AS ("
        "  SELECT stock_code, trade_date, close, "
        "    ROW_NUMBER() OVER (PARTITION BY stock_code ORDER BY trade_date) AS rn "
        "  FROM kline.daily_kline WHERE trade_date > ?"
        "), "
        "future AS ("
        "  SELECT stock_code, close AS close_tn FROM ranked WHERE rn = ?"
        ") "
        "SELECT c.stock_code, "
        "  (f.close_tn - c.close_t0) / NULLIF(c.close_t0, 0) AS fwd_ret "
        "FROM current c LEFT JOIN future f ON c.stock_code = f.stock_code",
        [trade_date, trade_date, horizon],
    ).df()


# ── binary_scorer 专用查询 ──

def fetch_bases(conn, trade_date: str) -> pd.DataFrame:
    """计算 binary_scorer 所需的所有基值列（250 日回溯窗口 CTE）。"""
    return conn.execute(_BASES_SQL, [trade_date, trade_date, trade_date]).fetchdf()


_BASES_SQL = """
WITH latest_raw AS (
    SELECT stock_code, trade_date, open, high, low, close, volume, amount
    FROM kline.daily_kline
    WHERE trade_date::DATE >= ?::DATE - 250
      AND trade_date::DATE <= ?::DATE
),
with_gl AS (
    SELECT *,
        close - LAG(close, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS delta,
        CASE WHEN close > LAG(close, 1) OVER (PARTITION BY stock_code ORDER BY trade_date)
             THEN close - LAG(close, 1) OVER (PARTITION BY stock_code ORDER BY trade_date)
             ELSE 0 END AS gain,
        CASE WHEN close < LAG(close, 1) OVER (PARTITION BY stock_code ORDER BY trade_date)
             THEN LAG(close, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) - close
             ELSE 0 END AS loss
    FROM latest_raw
),
with_indicators AS (
    SELECT *,
        AVG(close) OVER w5   AS ma5,
        AVG(close) OVER w10  AS ma10,
        AVG(close) OVER w20  AS ma20,
        AVG(close) OVER w60  AS ma60,
        AVG(close) OVER w120 AS ma120,
        AVG(volume) OVER w20 AS avg_vol_20,
        STDDEV_SAMP(close) OVER w20 AS std_20,
        AVG(gain) OVER w14   AS avg_gain_14,
        AVG(loss) OVER w14   AS avg_loss_14,
        MAX(close) OVER w20  AS max_close_20,
        MAX(close) OVER w120 AS max_close_120,
        MIN(close) OVER w20  AS min_close_20,
        AVG(volume) OVER w5  AS avg_vol_5d,
        (high + low + close) / 3.0 AS typical_price,
        (high - low) / NULLIF(close, 0) AS daily_range,
        (high + low + close) / 3.0 * volume AS money_flow,
        MAX(high) OVER w14 AS highest_high_14,
        MIN(low) OVER w14  AS lowest_low_14,
        (high + low + close) / 3.0 AS tp,
        LAG(close, 1) OVER pw AS close_prev,
        LAG(close, 2) OVER pw AS close_prev2,
        LAG(close, 3) OVER pw AS close_prev3,
        LAG(close, 20) OVER pw AS close_20d_ago,
        LAG(volume, 1) OVER pw AS vol_prev,
        LAG(volume, 2) OVER pw AS vol_prev2,
        LAG(volume, 3) OVER pw AS vol_prev3
    FROM with_gl
    WINDOW
        w5   AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
        w10  AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 9 PRECEDING AND CURRENT ROW),
        w20  AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
        w60  AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW),
        w120 AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 119 PRECEDING AND CURRENT ROW),
        w14  AS (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 13 PRECEDING AND CURRENT ROW),
        pw   AS (PARTITION BY stock_code ORDER BY trade_date)
),
with_ma_lags AS (
    SELECT *,
        LAG(ma20, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS ma20_prev,
        LAG(ma20, 5) OVER (PARTITION BY stock_code ORDER BY trade_date) AS ma20_5d_ago,
        LAG(ma5, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS ma5_prev,
        LAG(ma60, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS ma60_prev
    FROM with_indicators
),
with_mfi AS (
    SELECT *,
        CASE WHEN delta > 0 THEN money_flow ELSE 0 END AS pos_mf,
        CASE WHEN delta < 0 THEN money_flow ELSE 0 END AS neg_mf
    FROM with_ma_lags
),
with_mfi_14 AS (
    SELECT *,
        SUM(pos_mf) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 13 PRECEDING AND CURRENT ROW) AS pos_mf_14,
        SUM(neg_mf) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 13 PRECEDING AND CURRENT ROW) AS neg_mf_14
    FROM with_mfi
),
with_tp AS (
    SELECT *,
        AVG(tp) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS tp_ma20
    FROM with_mfi_14
),
with_tp_dev AS (
    SELECT *,
        AVG(ABS(tp - tp_ma20)) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS tp_mean_dev_20
    FROM with_tp
),
with_rsi AS (
    SELECT *,
        CASE WHEN avg_loss_14 IS NULL OR avg_loss_14 = 0 THEN
            CASE WHEN avg_gain_14 IS NULL OR avg_gain_14 = 0 THEN 50 ELSE 100 END
        ELSE 100 - 100 / (1 + avg_gain_14 / NULLIF(avg_loss_14, 0))
        END AS rsi14
    FROM with_tp_dev
),
with_mfi_final AS (
    SELECT *,
        CASE WHEN neg_mf_14 IS NULL OR neg_mf_14 = 0 THEN
            CASE WHEN pos_mf_14 IS NULL OR pos_mf_14 = 0 THEN 50 ELSE 100 END
        ELSE 100 - 100 / (1 + pos_mf_14 / NULLIF(neg_mf_14, 0))
        END AS mfi14
    FROM with_rsi
),
with_willr AS (
    SELECT *,
        CASE WHEN highest_high_14 = lowest_low_14 THEN -50
        ELSE (highest_high_14 - close) / NULLIF(highest_high_14 - lowest_low_14, 0) * -100
        END AS willr14
    FROM with_mfi_final
),
with_cci AS (
    SELECT *,
        CASE WHEN tp_mean_dev_20 IS NULL OR tp_mean_dev_20 = 0 THEN 0
        ELSE (tp - tp_ma20) / (0.015 * tp_mean_dev_20)
        END AS cci14
    FROM with_willr
),
with_atr AS (
    SELECT *,
        AVG(daily_range) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 13 PRECEDING AND CURRENT ROW) AS atr_pct
    FROM with_cci
),
with_obv AS (
    SELECT *,
        SUM(CASE WHEN close > close_prev THEN volume
                 WHEN close < close_prev THEN -volume
                 ELSE 0 END)
            OVER (PARTITION BY stock_code ORDER BY trade_date) AS obv
    FROM with_atr
),
with_macd AS (
    SELECT *,
        AVG(close) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 9 PRECEDING AND CURRENT ROW) AS ema10_v,
        AVG(close) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ema20_v
    FROM with_obv
),
with_macd_dea AS (
    SELECT *,
        ema10_v - ema20_v AS macd_dif,
        AVG(ema10_v - ema20_v) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 7 PRECEDING AND CURRENT ROW) AS macd_dea
    FROM with_macd
),
with_macd_lags AS (
    SELECT *,
        LAG(macd_dif, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS macd_dif_prev,
        LAG(macd_dea, 1) OVER (PARTITION BY stock_code ORDER BY trade_date) AS macd_dea_prev
    FROM with_macd_dea
),
with_obv_high AS (
    SELECT *,
        MAX(obv) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS obv_20d_high,
        MAX(obv) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 119 PRECEDING AND CURRENT ROW) AS obv_120d_high
    FROM with_macd_lags
),
with_price_low AS (
    SELECT *,
        MIN(close) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS min_close_in_20d,
        MIN(close) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 119 PRECEDING AND CURRENT ROW) AS min_close_in_120d,
        MIN(mfi14) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS min_mfi_in_20d,
        MAX(close) OVER (PARTITION BY stock_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS max_close_in_20d
    FROM with_obv_high
),
latest AS (
    SELECT
        stock_code,
        trade_date,
        close, open, high, low, volume, amount,
        ROUND(ma5, 2) AS ma5,
        ROUND(ma10, 2) AS ma10,
        ROUND(ma20, 2) AS ma20,
        ROUND(ma60, 2) AS ma60,
        ROUND(ma120, 2) AS ma120,
        ROUND(avg_vol_20, 0) AS avg_vol_20,
        ROUND(avg_vol_5d, 0) AS avg_vol_5d,
        ROUND(std_20, 2) AS std_20,
        ROUND(max_close_20, 2) AS max_close_20,
        ROUND(max_close_120, 2) AS max_close_120,
        ROUND(min_close_20, 2) AS min_close_20,
        ROUND(rsi14, 1) AS rsi14,
        ROUND(mfi14, 1) AS mfi14,
        ROUND(willr14, 1) AS willr14,
        ROUND(cci14, 1) AS cci14,
        ROUND(atr_pct, 4) AS atr_pct,
        ROUND(macd_dif, 4) AS macd_dif,
        ROUND(macd_dea, 4) AS macd_dea,
        ROUND(macd_dif_prev, 4) AS macd_dif_prev,
        ROUND(macd_dea_prev, 4) AS macd_dea_prev,
        ROUND(obv, 0) AS obv,
        ROUND(obv_20d_high, 0) AS obv_20d_high,
        ROUND(obv_120d_high, 0) AS obv_120d_high,
        close_prev, close_prev2, close_prev3,
        close_20d_ago,
        vol_prev, vol_prev2, vol_prev3,
        ROUND(ma20_prev, 2) AS ma20_prev,
        ROUND(ma20_5d_ago, 2) AS ma20_5d_ago,
        ROUND(ma5_prev, 2) AS ma5_prev,
        ROUND(ma60_prev, 2) AS ma60_prev,
        min_close_in_20d, min_close_in_120d, min_mfi_in_20d,
        max_close_in_20d,
        PERCENT_RANK() OVER (ORDER BY (close - max_close_120) / NULLIF(close, 0)) AS high120_dist_pct,
        PERCENT_RANK() OVER (ORDER BY (close - ma20) / NULLIF(ma20, 0)) AS ma20_dev_pct,
        PERCENT_RANK() OVER (ORDER BY volume / NULLIF(avg_vol_20, 0)) AS vol_ratio_pct,
        PERCENT_RANK() OVER (ORDER BY atr_pct) AS atr_pct_rank,
        PERCENT_RANK() OVER (ORDER BY (close - ma20) / NULLIF(std_20, 0)) AS boll_position_pct,
        PERCENT_RANK() OVER (ORDER BY rsi14) AS rsi_pct,
        PERCENT_RANK() OVER (ORDER BY willr14) AS willr_pct,
        PERCENT_RANK() OVER (ORDER BY (close - min_close_20) / NULLIF(close, 0)) AS low20_dist_pct,
        PERCENT_RANK() OVER (ORDER BY (close - close_20d_ago) / NULLIF(close_20d_ago, 0)) AS cum_return_20d_pct,
        PERCENT_RANK() OVER (ORDER BY avg_vol_5d / NULLIF(avg_vol_20, 0)) AS vol_ratio_5d_pct,
        PERCENT_RANK() OVER (ORDER BY cci14) AS cci_pct,
        PERCENT_RANK() OVER (ORDER BY (ma20 - ma20_5d_ago) / NULLIF(ma20_5d_ago, 0) * 100) AS ma20_slope_pct
    FROM with_price_low
    WHERE trade_date = ?
      AND close IS NOT NULL AND volume > 0
)
SELECT * FROM latest
"""


def fetch_kline_streaks(conn, trade_date: str) -> pd.DataFrame:
    """获取近 15 日 K 线数据，用于计算连涨/放量 streaks。"""
    return conn.execute(
        "SELECT stock_code, trade_date, close, volume "
        "FROM kline.daily_kline "
        "WHERE trade_date::DATE >= ?::DATE - 15 "
        "  AND trade_date::DATE <= ?::DATE "
        "  AND close IS NOT NULL AND volume > 0 "
        "ORDER BY stock_code, trade_date",
        [trade_date, trade_date],
    ).fetchdf()


def fetch_kline_days_since_high(conn, trade_date: str) -> pd.DataFrame:
    """每只股票距 120 日高点的交易日天数。"""
    return conn.execute(
        "WITH max120 AS ("
        "  SELECT stock_code, MAX(close) AS max120 "
        "  FROM kline.daily_kline "
        "  WHERE trade_date >= ?::DATE - INTERVAL 120 DAY AND trade_date <= ? "
        "  GROUP BY stock_code"
        "), "
        "latest AS ("
        "  SELECT stock_code, close FROM kline.daily_kline WHERE trade_date = ?"
        "), "
        "days_since AS ("
        "  SELECT lp.stock_code, "
        "    COALESCE("
        "      DATEDIFF('day', "
        "        (SELECT MAX(k2.trade_date) FROM kline.daily_kline k2 "
        "         WHERE k2.stock_code = lp.stock_code "
        "           AND k2.trade_date >= ?::DATE - INTERVAL 200 DAY "
        "           AND k2.trade_date <= ? "
        "           AND k2.close >= m.max120 * 0.99), "
        "        ?::DATE), "
        "      200"
        "    ) AS days_since_120high "
        "  FROM latest lp JOIN max120 m ON lp.stock_code = m.stock_code"
        ") "
        "SELECT * FROM days_since",
        [trade_date, trade_date, trade_date, trade_date, trade_date, trade_date],
    ).fetchdf()


# ═══════════════════════════════════════════════════════════════════
# kline.index_kline — 指数/行业 K 线
# ═══════════════════════════════════════════════════════════════════

def fetch_index_kline(conn, code: str, start: str, end: str) -> pd.DataFrame:
    """单只指数/行业 K 线。"""
    return conn.execute(
        "SELECT * FROM kline.index_kline "
        "WHERE stock_code = ? AND trade_date BETWEEN ? AND ? "
        "ORDER BY trade_date",
        [code, start, end],
    ).fetchdf()


def fetch_index_kline_codes(conn) -> pd.DataFrame:
    """所有可用指数代码。"""
    return conn.execute(
        "SELECT DISTINCT stock_code FROM kline.index_kline ORDER BY stock_code"
    ).fetchdf()


# ═══════════════════════════════════════════════════════════════════
# derived.* — 基础衍生特征
# ═══════════════════════════════════════════════════════════════════

def fetch_market_snapshot(conn, trade_date: str) -> pd.DataFrame:
    """全市场当日快照（价格、涨跌幅、PE/PB、量比等）。"""
    return conn.execute(
        "SELECT * FROM derived.market_snapshot WHERE trade_date = ?",
        [trade_date],
    ).fetchdf()


def fetch_market_snapshot_latest_date(conn) -> str | None:
    """市场快照最新日期。"""
    r = conn.execute("SELECT MAX(trade_date) FROM derived.market_snapshot").fetchone()
    return str(r[0]) if r and r[0] else None


def fetch_market_breadth(conn, trade_date: str | None = None) -> dict | None:
    """单日全市场广度数据，返回整行 dict。

    当 trade_date 为 None 时自动取最新日期。
    """
    if trade_date is None:
        r = conn.execute(
            "SELECT MAX(trade_date) FROM derived.market_breadth_daily"
        ).fetchone()
        if r is None or r[0] is None:
            return None
        trade_date = str(r[0])
    df = conn.execute(
        "SELECT * FROM derived.market_breadth_daily WHERE trade_date = ?",
        [trade_date],
    ).fetchdf()
    if df.empty:
        return None
    return df.iloc[0].to_dict()


def fetch_market_breadth_raw(conn, trade_date: str) -> pd.DataFrame:
    """单日市场广度（返回 DataFrame，保留所有列）。"""
    return conn.execute(
        "SELECT * FROM derived.market_breadth_daily WHERE trade_date = ?",
        [trade_date],
    ).fetchdf()


def fetch_market_breadth_with_pct(conn, trade_date: str) -> pd.DataFrame:
    """单日广度 + 252 日历史的 up_ratio/ma20_ratio/hl 百分位。"""
    return conn.execute(
        "WITH pct AS ("
        "  SELECT trade_date, up_ratio, amount_percentile_252d, above_ma20_ratio, "
        "    new_high_20d_count, new_low_20d_count, universe_count, "
        "    down_ratio, above_ma60_ratio, "
        "    PERCENT_RANK() OVER (ORDER BY up_ratio) AS up_pct, "
        "    PERCENT_RANK() OVER (ORDER BY above_ma20_ratio) AS ma20_pct, "
        "    PERCENT_RANK() OVER (ORDER BY "
        "      (new_high_20d_count * 1.0 - new_low_20d_count) "
        "      / NULLIF(universe_count, 0)"
        "    ) AS hl_pct "
        "  FROM derived.market_breadth_daily"
        ") "
        "SELECT * FROM pct WHERE trade_date = ?",
        [trade_date],
    ).df()


def fetch_market_breadth_prev_date(conn, trade_date: str) -> str | None:
    """获取 trade_date 前一个 breadth 日期。"""
    r = conn.execute(
        "SELECT MAX(trade_date) FROM derived.market_breadth_daily WHERE trade_date < ?",
        [trade_date],
    ).fetchone()
    return str(r[0]) if r and r[0] else None


def fetch_style_group_daily(conn, trade_date: str) -> pd.DataFrame:
    """单日风格板块数据（7 大风格组）。"""
    return conn.execute(
        "SELECT * FROM derived.style_group_daily "
        "WHERE trade_date = ? ORDER BY rank_ret_5d",
        [trade_date],
    ).df()


def fetch_fundamental(conn, stock_code: str) -> pd.DataFrame:
    """单只股票财务基本面（EPS、ROE、毛利率、负债率等）。"""
    return conn.execute(
        "SELECT * FROM derived.fundamental "
        "WHERE stock_code = ? ORDER BY report_date DESC",
        [stock_code],
    ).fetchdf()


# ═══════════════════════════════════════════════════════════════════
# finance.* / sector.* — 股票元数据
# ═══════════════════════════════════════════════════════════════════

def fetch_stock_info(conn, stock_code: str) -> pd.DataFrame:
    """单只股票基本信息（含名称、行业、ST、HS300 等）。"""
    return conn.execute(
        "SELECT si.*, sn.stock_name AS name_cn "
        "FROM finance.stock_info si "
        "LEFT JOIN sector.stock_names sn ON si.stock_code = sn.stock_code "
        "WHERE si.stock_code = ? "
        "ORDER BY si.trade_date DESC LIMIT 1",
        [stock_code],
    ).fetchdf()


def fetch_st_stocks(conn, trade_date: str) -> pd.DataFrame:
    """获取交易日当前 ST 股票列表。"""
    return conn.execute(
        "SELECT DISTINCT si.stock_code "
        "FROM finance.stock_info si "
        "INNER JOIN ("
        "  SELECT stock_code, MAX(trade_date) AS max_date "
        "  FROM finance.stock_info "
        "  WHERE trade_date <= ? "
        "  GROUP BY stock_code"
        ") latest ON si.stock_code = latest.stock_code AND si.trade_date = latest.max_date "
        "WHERE si.IsSTGP = '1'",
        [trade_date],
    ).fetchdf()


def fetch_stock_names(conn) -> pd.DataFrame:
    """全市场股票代码→名称映射。"""
    return conn.execute(
        "SELECT stock_code, stock_name FROM sector.stock_names"
    ).fetchdf()


# ═══════════════════════════════════════════════════════════════════
# api.* — 外部 API 数据
# ═══════════════════════════════════════════════════════════════════

def fetch_sector_spot(conn, trade_date: str) -> pd.DataFrame:
    """单日行业/板块热点。"""
    return conn.execute(
        "SELECT label, sector_name, company_count, avg_price, "
        "  change_amount, pct_change, total_volume, total_amount, "
        "  stock_code AS top_stock_code, top_pct_change, "
        "  stock_name AS top_stock_name "
        "FROM api.sector_spot WHERE trade_date = ? "
        "ORDER BY pct_change DESC",
        [trade_date],
    ).fetchdf()


def fetch_sector_spot_latest_date(conn) -> str | None:
    """行业热点最新日期。"""
    r = conn.execute("SELECT MAX(trade_date) FROM api.sector_spot").fetchone()
    return str(r[0]) if r and r[0] else None


def fetch_dividend(conn, stock_code: str | None = None, limit: int = 100) -> pd.DataFrame:
    """股票分红数据。stock_code 为空则返回前 limit 条。"""
    if stock_code:
        return conn.execute(
            "SELECT * FROM api.dividend_data WHERE stock_code = ?", [stock_code]
        ).fetchdf()
    return conn.execute(
        f"SELECT * FROM api.dividend_data LIMIT {int(limit)}"
    ).fetchdf()


def fetch_inner_trade(conn, stock_code: str | None = None,
                      start_date: str = "2020-01-01",
                      limit: int = 200) -> pd.DataFrame:
    """内部股东交易。stock_code 为空则返回全市场前 limit 条。"""
    if stock_code:
        return conn.execute(
            "SELECT * FROM api.inner_trade "
            "WHERE stock_code = ? AND transaction_date >= ? "
            "ORDER BY transaction_date DESC",
            [stock_code, start_date],
        ).fetchdf()
    return conn.execute(
        "SELECT * FROM api.inner_trade "
        "WHERE transaction_date >= ? "
        "ORDER BY transaction_date DESC "
        f"LIMIT {int(limit)}",
        [start_date],
    ).fetchdf()


def fetch_northbound_flow(conn, start: str, end: str) -> pd.DataFrame:
    """北向资金流向。"""
    return conn.execute(
        "SELECT * FROM api.northbound_flow "
        "WHERE trade_date BETWEEN ? AND ? "
        "ORDER BY trade_date DESC",
        [start, end],
    ).fetchdf()


def fetch_announcements(conn, stock_code: str | None = None,
                        date: str | None = None,
                        limit: int = 100) -> list[dict]:
    """股票公告。stock_code 为空则按日期取全市场。"""
    if stock_code:
        where = "WHERE stock_code = ?"
        params: list = [stock_code]
        if date:
            where += " AND announcement_date = ?"
            params.append(date)
        df = conn.execute(
            f"SELECT * FROM api.stock_announcements {where} "
            "ORDER BY announcement_date DESC "
            f"LIMIT {int(limit)}",
            params,
        ).fetchdf()
    else:
        if date:
            df = conn.execute(
                f"SELECT * FROM api.stock_announcements "
                "WHERE announcement_date = ? "
                "ORDER BY announcement_date DESC "
                f"LIMIT {int(limit)}",
                [date],
            ).fetchdf()
        else:
            df = conn.execute(
                f"SELECT * FROM api.stock_announcements "
                "ORDER BY announcement_date DESC "
                f"LIMIT {int(limit)}"
            ).fetchdf()
    return df.to_dict(orient="records")


def fetch_research_reports(conn, stock_code: str | None = None,
                           date: str | None = None,
                           limit: int = 50) -> list[dict]:
    """研报数据。stock_code 为空则不查研报。"""
    if not stock_code:
        return []
    where = "WHERE stock_code = ?"
    params: list = [stock_code]
    if date:
        where += " AND report_date = ?"
        params.append(date)
    df = conn.execute(
        f"SELECT stock_code, stock_name, report_title, rating, institution, "
        f"eps_fy0, pe_fy0, eps_fy1, pe_fy1, report_date "
        f"FROM api.research_reports {where} ORDER BY report_date DESC "
        f"LIMIT {int(limit)}",
        params,
    ).fetchdf()
    return df.to_dict(orient="records")


# ═══════════════════════════════════════════════════════════════════
# external.* — 外部信号数据
# ═══════════════════════════════════════════════════════════════════

def fetch_sentiment(conn, trade_date: str | None = None,
                    stock_code: str | None = None) -> pd.DataFrame:
    """投资者情绪（上涨意愿 + 关注度 + 机构参与度）。

    trade_date 为空则取最新日期，stock_code 为空则全市场（限制 200 条）。
    """
    if trade_date is None:
        r = conn.execute(
            "SELECT MAX(trade_date) FROM external.sentiment_desire"
        ).fetchone()
        trade_date = str(r[0]) if r and r[0] else None
        if trade_date is None:
            return pd.DataFrame()

    if stock_code:
        df = conn.execute(
            "SELECT sd.stock_code, sd.trade_date, sd.desire_rise, sd.avg_5d_change, "
            "  sf.focus_index, sp.institution_participation "
            "FROM external.sentiment_desire sd "
            "LEFT JOIN external.sentiment_focus sf "
            "  ON sd.stock_code = sf.stock_code AND sd.trade_date = sf.trade_date "
            "LEFT JOIN external.sentiment_participation sp "
            "  ON sd.stock_code = sp.stock_code AND sd.trade_date = sp.trade_date "
            "WHERE sd.stock_code = ? AND sd.trade_date = ? "
            "ORDER BY sd.desire_rise DESC",
            [stock_code, trade_date],
        ).fetchdf()
    else:
        df = conn.execute(
            "SELECT sd.stock_code, sd.trade_date, sd.desire_rise, sd.avg_5d_change, "
            "  sf.focus_index, sp.institution_participation "
            "FROM external.sentiment_desire sd "
            "LEFT JOIN external.sentiment_focus sf "
            "  ON sd.stock_code = sf.stock_code AND sd.trade_date = sf.trade_date "
            "LEFT JOIN external.sentiment_participation sp "
            "  ON sd.stock_code = sp.stock_code AND sd.trade_date = sp.trade_date "
            "WHERE sd.trade_date = ? "
            "ORDER BY sd.desire_rise DESC",
            [trade_date],
        ).fetchdf()
        if len(df) > 200:
            df = df.head(200)
    return df


def fetch_macro(conn, indicator: str | None = None) -> pd.DataFrame:
    """宏观经济指标。indicator 为空则返回可用指标列表。"""
    if indicator is None:
        return conn.execute(
            "SELECT DISTINCT indicator FROM external.macro_standard ORDER BY indicator"
        ).fetchdf()
    return conn.execute(
        "SELECT * FROM external.macro_standard "
        "WHERE LOWER(indicator) LIKE LOWER(?) "
        "ORDER BY date DESC",
        [f"%{indicator}%"],
    ).fetchdf()


def fetch_index_style(conn, trade_date: str) -> pd.DataFrame:
    """单日风格指数数据（8 只代理指数）。"""
    return conn.execute(
        "SELECT * FROM external.index_style_daily WHERE trade_date = ?",
        [trade_date],
    ).df()


# ═══════════════════════════════════════════════════════════════════
# reference.* — 参考数据
# ═══════════════════════════════════════════════════════════════════

def fetch_trade_calendar_latest(conn) -> str | None:
    """最近一个交易日。"""
    r = conn.execute(
        "SELECT MAX(trade_date) FROM reference.trade_calendar"
    ).fetchone()
    return str(r[0]) if r and r[0] else None


def fetch_trade_calendar_recent(conn, end_date: str, limit: int = 5) -> pd.DataFrame:
    """end_date 及之前最近 limit 个交易日。"""
    return conn.execute(
        "SELECT trade_date FROM reference.trade_calendar "
        "WHERE trade_date <= ? ORDER BY trade_date DESC "
        f"LIMIT {int(limit)}",
        [end_date],
    ).fetchdf()


def fetch_data_quality_check(conn, table_name: str, trade_date: str) -> str | None:
    """检查指定表在请求日期的数据状态。

    返回最新可用日期，若数据存在则返回 None（表示 OK）。
    """
    df = conn.execute(
        f"SELECT MAX(trade_date) FROM {table_name} WHERE trade_date = ?",
        [trade_date],
    ).fetchdf()
    if df.empty or df.iloc[0, 0] is None:
        r = conn.execute(
            f"SELECT MAX(trade_date) FROM {table_name}"
        ).fetchone()
        return str(r[0]) if r and r[0] else None
    return None
