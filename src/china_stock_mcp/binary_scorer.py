#!/usr/bin/env python
"""二元词典评分引擎。

SQL 段：产出全部基值列（技术指标 + 极值 + 滞后序列）
pandas 段：29 条条件布尔标注 → value_score/12、growth_score/17

AND 标注规则：
  - 所有入网条件平权，不做顺序、不做权重
  - 价值吻合度 = 价值网得分 / 12
  - 成长吻合度 = 成长网得分 / 17
  - 两张网互不干扰

参考：docs/MCP_BINARY_DICTIONARY_SPEC.md
"""

import warnings

import pandas as pd

from . import _queries

# ── 条件定义 ──────────────────────────────────────────────────

VALUE_CONDITIONS_CORE = {
    "v1_high120": lambda r: r["high120_dist_pct"] <= 0.15,
    "v3_ma20_dev": lambda r: r["ma20_dev_pct"] <= 0.20,
    "v4_ma_align": lambda r: r["ma5"] < r["ma10"] < r["ma20"],
    "v7_up_streak": lambda r: r["up_streak"] == 0,
    "v8_vol_ratio": lambda r: r["vol_ratio_pct"] <= 0.20,
    "v12_vol_price_div": lambda r: (r["cum_return_20d_pct"] <= 0.15) and (r["vol_ratio_5d_pct"] <= 0.25),
    "v13_mfi_div": lambda r: r["price_new_low_20d"] and (not r["mfi_new_low_20d"]),
    "v14_atr_low": lambda r: r["atr_pct_rank"] <= 0.20,
    "v15_boll_lower": lambda r: r["boll_position_pct"] <= 0.15,
    "v20_rsi": lambda r: r["rsi_pct"] <= 0.25,
    "v22_willr": lambda r: r["willr_pct"] <= 0.20,
}

GROWTH_CONDITIONS_CORE = {
    "g1_high120": lambda r: r["high120_dist_pct"] >= 0.70,
    "g2_low20": lambda r: r["low20_dist_pct"] >= 0.70,
    "g3_ma20_dev": lambda r: 0.50 <= r["ma20_dev_pct"] <= 0.85,
    "g4_ma_align": lambda r: r["ma5"] > r["ma10"] > r["ma20"] > r["ma60"],
    "g5_ma20_slope": lambda r: 0.50 <= r["ma20_slope_pct"] <= 0.85,
    "g6_new_high": lambda r: r["close"] >= r["max_close_20"],
    "g7_up_streak": lambda r: r["up_streak"] >= 2,
    "g8_vol_ratio": lambda r: r["vol_ratio_pct"] >= 0.80,
    "g9_vol_streak": lambda r: r["vol_streak"] >= 2,
    "g10_obv_lead": lambda r: r["obv_new_high_20d"] and (not r["price_new_high_20d"]),
    "g11_vol_price_sync": lambda r: r["vol_price_sync_pct"] >= 0.70,
    "g15_boll_mid": lambda r: r["close"] >= r["ma20"],
    "g16_cci": lambda r: r["cci_pct"] >= 0.80,
    "g17_ma_cross": lambda r: r["cross_ma20"] or r["cross_ma60"] or r["cross_ma5_ma20"],
    "g18_macd_golden": lambda r: r["macd_golden_cross"] and r["macd_dif"] > 0,
    "g20_rsi": lambda r: 0.60 <= r["rsi_pct"] <= 0.90,
}

VALUE_COUNT = 12
GROWTH_COUNT = 17


def _compute_streaks(conn, trade_date: str) -> pd.DataFrame:
    """从最近10+个交易日计算连涨天数和放量持续天数。"""
    df = _queries.fetch_kline_streaks(conn, trade_date)
    if df.empty:
        return pd.DataFrame()

    def _calc_streaks(group: pd.DataFrame) -> pd.Series:
        group = group.sort_values("trade_date")
        group["up"] = group["close"] > group["close"].shift(1)
        group["vol_qual"] = (
            group["volume"]
            / group["volume"].shift(1).rolling(20, min_periods=5).mean()
        ) >= 1.5

        up_arr = group["up"].values
        up_streak = 0
        for i in range(len(up_arr) - 1, -1, -1):
            if up_arr[i]:
                up_streak += 1
            else:
                break

        vq_arr = group["vol_qual"].values
        vol_streak = 0
        for i in range(len(vq_arr) - 1, -1, -1):
            if vq_arr[i]:
                vol_streak += 1
            else:
                break

        last3 = group.tail(3)
        if len(last3) >= 3:
            sync_count = sum(
                (last3["close"].values[i] > last3["close"].values[i - 1])
                and (last3["volume"].values[i] > last3["volume"].values[i - 1])
                for i in range(1, len(last3))
            )
            sync_ratio = sync_count / 2.0
        else:
            sync_ratio = 0.0

        return pd.Series({
            "up_streak": up_streak,
            "vol_streak": vol_streak,
            "vol_price_sync_ratio": sync_ratio,
        })

    streaks = df.groupby("stock_code", sort=False).apply(_calc_streaks).reset_index()
    return streaks


def compute_bases(conn, trade_date: str) -> pd.DataFrame:
    """SQL 段：计算所有基值列，返回每只股票一行的 DataFrame。"""
    return _queries.fetch_bases(conn, trade_date)


def _rebuild_value_condition(cond_id: str, overrides: dict):
    """用覆盖阈值重建价值侧条件 lambda（分位值版本）。"""
    ov = overrides.get(cond_id, {})

    if cond_id == "v1_high120":
        t = ov.get("max", 0.15)
        return lambda r: r["high120_dist_pct"] <= t
    elif cond_id == "v3_ma20_dev":
        t = ov.get("max", 0.20)
        return lambda r: r["ma20_dev_pct"] <= t
    elif cond_id == "v8_vol_ratio":
        t = ov.get("max", 0.20)
        return lambda r: r["vol_ratio_pct"] <= t
    elif cond_id == "v12_vol_price_div":
        cr = ov.get("cum_return_max", 0.15)
        vr = ov.get("vol_ratio_5d_max", 0.25)
        return lambda r: (r["cum_return_20d_pct"] <= cr) and (r["vol_ratio_5d_pct"] <= vr)
    elif cond_id == "v14_atr_low":
        t = ov.get("max", 0.20)
        return lambda r: r["atr_pct_rank"] <= t
    elif cond_id == "v15_boll_lower":
        t = ov.get("max", 0.15)
        return lambda r: r["boll_position_pct"] <= t
    elif cond_id == "v20_rsi":
        t = ov.get("max", 0.25)
        return lambda r: r["rsi_pct"] <= t
    elif cond_id == "v22_willr":
        t = ov.get("max", 0.20)
        return lambda r: r["willr_pct"] <= t
    return None


def _rebuild_growth_condition(cond_id: str, overrides: dict):
    """用覆盖阈值重建成长侧条件 lambda（分位值版本）。"""
    ov = overrides.get(cond_id, {})

    if cond_id == "g1_high120":
        t = ov.get("min", 0.70)
        return lambda r: r["high120_dist_pct"] >= t
    elif cond_id == "g2_low20":
        t = ov.get("min", 0.70)
        return lambda r: r["low20_dist_pct"] >= t
    elif cond_id == "g3_ma20_dev":
        lo = ov.get("min", 0.50)
        hi = ov.get("max", 0.85)
        return lambda r: lo <= r["ma20_dev_pct"] <= hi
    elif cond_id == "g5_ma20_slope":
        lo = ov.get("min", 0.50)
        hi = ov.get("max", 0.85)
        return lambda r: lo <= r["ma20_slope_pct"] <= hi
    elif cond_id == "g8_vol_ratio":
        t = ov.get("min", 0.80)
        return lambda r: r["vol_ratio_pct"] >= t
    elif cond_id == "g9_vol_streak":
        t = ov.get("min_days", 2)
        return lambda r: r["vol_streak"] >= t
    elif cond_id == "g11_vol_price_sync":
        t = ov.get("min", 0.70)
        return lambda r: r["vol_price_sync_pct"] >= t
    elif cond_id == "g16_cci":
        t = ov.get("min", 0.80)
        return lambda r: r["cci_pct"] >= t
    elif cond_id == "g20_rsi":
        lo = ov.get("min", 0.60)
        hi = ov.get("max", 0.90)
        return lambda r: lo <= r["rsi_pct"] <= hi
    return None


def _apply_overrides(value_conds: dict, growth_conds: dict,
                     overrides: dict | None) -> tuple[dict, dict]:
    """应用阈值覆盖，返回调整后的条件 dict。"""
    if not overrides:
        return dict(value_conds), dict(growth_conds)

    v = dict(value_conds)
    g = dict(growth_conds)

    for cond_id in overrides:
        if cond_id.startswith("_"):
            continue
        new_fn = _rebuild_value_condition(cond_id, overrides)
        if new_fn is not None and cond_id in v:
            v[cond_id] = new_fn
        new_fn = _rebuild_growth_condition(cond_id, overrides)
        if new_fn is not None and cond_id in g:
            g[cond_id] = new_fn

    return v, g


def label_conditions(bases_df: pd.DataFrame, streaks_df: pd.DataFrame,
                     threshold_overrides: dict | None = None) -> pd.DataFrame:
    """pandas 段：对基值 DataFrame 应用 29 条条件布尔标注。

    Args:
        bases_df: SQL 产出的基值 DataFrame
        streaks_df: 连涨/连放量计算 DataFrame
        threshold_overrides: 可选，条件阈值覆盖 dict

    Returns:
        DataFrame 增加了 29 个布尔列 + value_score + growth_score +
        value_hits / growth_hits (命中的条件编号列表)
    """
    df = bases_df.copy()

    # ── 合并 streaks ──
    if not streaks_df.empty:
        df = df.merge(streaks_df, on="stock_code", how="left")
    else:
        df["up_streak"] = 0
        df["vol_streak"] = 0
        df["vol_price_sync_ratio"] = 0.0

    # ── g11 量价同步分位（横截面，不在 SQL 中）──
    df["vol_price_sync_pct"] = df["vol_price_sync_ratio"].rank(pct=True)

    # ── 衍生列 ──
    df["vol_ratio"] = df["volume"] / df["avg_vol_20"].replace(0, None)
    df["cum_return_20d"] = (
        (df["close"] - df["close_20d_ago"]) / df["close_20d_ago"].replace(0, None)
    )
    df["vol_ratio_5d"] = df["avg_vol_5d"] / df["avg_vol_20"].replace(0, None)
    df["ma20_slope"] = (
        (df["ma20"] - df["ma20_5d_ago"]) / df["ma20_5d_ago"].replace(0, None) * 100
    )

    # MFI 背离
    df["price_new_low_20d"] = df["min_close_in_20d"] <= df["min_close_in_120d"]
    df["mfi_new_low_20d"] = df["min_mfi_in_20d"] <= df["mfi14"]

    # OBV 领先
    df["obv_new_high_20d"] = df["obv_20d_high"] >= df["obv_120d_high"]
    df["price_new_high_20d"] = df["max_close_in_20d"] >= df["max_close_120"]

    # 上穿 MA
    df["cross_ma20"] = (df["close_prev"] <= df["ma20_prev"]) & (df["close"] > df["ma20"])
    df["cross_ma60"] = (df["close_prev"] <= df["ma60_prev"]) & (df["close"] > df["ma60"])
    df["cross_ma5_ma20"] = (df["ma5_prev"] <= df["ma20_prev"]) & (df["ma5"] > df["ma20"])

    # MACD 金叉
    df["macd_golden_cross"] = (
        (df["macd_dif"] > df["macd_dea"]) & (df["macd_dif_prev"] <= df["macd_dea_prev"])
    )

    # ── 填充 NaN ──
    for col in ["vol_ratio", "cum_return_20d", "vol_ratio_5d", "ma20_slope"]:
        df[col] = df[col].fillna(0)
    for col in ["cross_ma20", "cross_ma60", "cross_ma5_ma20", "macd_golden_cross",
                "price_new_low_20d", "mfi_new_low_20d",
                "obv_new_high_20d", "price_new_high_20d"]:
        df[col] = df[col].fillna(False)

    # ── 应用价值网 11 条核心条件 ──
    value_conds, growth_conds = _apply_overrides(
        VALUE_CONDITIONS_CORE, GROWTH_CONDITIONS_CORE, threshold_overrides
    )

    for label, func in value_conds.items():
        try:
            df[label] = df.apply(func, axis=1).astype(bool)
        except Exception:
            warnings.warn(f"价值条件 {label} 执行失败，全部设为 False", stacklevel=2)
            df[label] = False
    df["value_score_core"] = df[list(value_conds.keys())].sum(axis=1)

    # ── 应用成长网 16 条核心条件 ──
    for label, func in growth_conds.items():
        try:
            df[label] = df.apply(func, axis=1).astype(bool)
        except Exception:
            warnings.warn(f"成长条件 {label} 执行失败，全部设为 False", stacklevel=2)
            df[label] = False
    df["growth_score_core"] = df[list(growth_conds.keys())].sum(axis=1)

    return df


def score(conn, trade_date: str, *,
          min_amount: float = 5000,
          top_n: int = 30,
          filter_st: bool = True,
          threshold_overrides: dict | None = None) -> dict:
    """主入口：一次调用完成 基值计算 → 条件标注 → 双榜排名。

    Args:
        conn: DuckDB 只读连接
        trade_date: 交易日 (YYYY-MM-DD)
        min_amount: 最低日成交额（万元），默认 5000
        top_n: 每榜返回前 N 只
        filter_st: 是否排除 ST
        threshold_overrides: 可选，条件阈值覆盖 dict。
            格式: {"v20_rsi": {"max": 30}, "v1_high120": {"threshold": -0.35}, ...}

    Returns:
        {"meta": {...}, "value_rank": DataFrame, "growth_rank": DataFrame,
         "condition_hits": {cond_id: bool_series}}
    """
    from .data_access import validate_trade_date
    validate_trade_date(trade_date)

    # ── ST 过滤 ──
    st_codes = set()
    meta_warnings: list[str] = []
    if filter_st:
        try:
            st_df = _queries.fetch_st_stocks(conn, trade_date)
            st_codes = set(st_df["stock_code"].values)
        except Exception as e:
            meta_warnings.append(f"ST过滤查询失败: {e}")

    # ── SQL 基值计算 ──
    bases_df = compute_bases(conn, trade_date)
    if bases_df.empty:
        return {"meta": {"error": "无数据", "trade_date": trade_date},
                "value_rank": pd.DataFrame(), "growth_rank": pd.DataFrame()}

    # ── 成交额过滤 ──
    bases_df = bases_df[bases_df["amount"] >= min_amount].copy()

    # ── ST 过滤 ──
    if st_codes:
        bases_df = bases_df[~bases_df["stock_code"].isin(st_codes)]

    # ── streaks 计算 ──
    streaks_df = _compute_streaks(conn, trade_date)

    # ── 条件标注 ──
    df = label_conditions(bases_df, streaks_df, threshold_overrides)

    # ── 距新高天数 → 补算条件23 ──
    try:
        days_df = _queries.fetch_kline_days_since_high(conn, trade_date)
        if not days_df.empty:
            df = df.merge(days_df, on="stock_code", how="left")
        else:
            df["days_since_120high"] = 200
    except Exception:
        df["days_since_120high"] = 200
    df["days_since_120high"] = df["days_since_120high"].fillna(200)

    # 条件 23 布尔 — 支持 overrides
    v23_min_days = 90
    g23_max_days = 5
    if threshold_overrides:
        if "v23_days_since_high" in threshold_overrides:
            v23_min_days = threshold_overrides["v23_days_since_high"].get("min_days", 90)
        if "g23_days_since_high" in threshold_overrides:
            g23_max_days = threshold_overrides["g23_days_since_high"].get("max_days", 5)

    df["v23_days_since_high"] = df["days_since_120high"] >= v23_min_days
    df["g23_days_since_high"] = df["days_since_120high"] <= g23_max_days

    # 最终得分 = 核心得分 + 条件23
    df["value_score"] = df["value_score_core"] + df["v23_days_since_high"].astype(int)
    df["growth_score"] = df["growth_score_core"] + df["g23_days_since_high"].astype(int)

    # hits 列表
    value_keys = list(VALUE_CONDITIONS_CORE.keys())
    df["value_hits"] = df.apply(
        lambda r: [k for k in value_keys if r.get(k, False)] + (["v23_days_since_high"] if r["v23_days_since_high"] else []),
        axis=1,
    )
    growth_keys = list(GROWTH_CONDITIONS_CORE.keys())
    df["growth_hits"] = df.apply(
        lambda r: [k for k in growth_keys if r.get(k, False)] + (["g23_days_since_high"] if r["g23_days_since_high"] else []),
        axis=1,
    )

    # ── condition_hits 提取 ──
    all_cond_keys = value_keys + growth_keys + ["v23_days_since_high", "g23_days_since_high"]
    condition_hits = {}
    for k in all_cond_keys:
        if k in df.columns:
            condition_hits[k] = df[k]

    # 吻合度
    df["value_fit"] = df["value_score"] / VALUE_COUNT
    df["growth_fit"] = df["growth_score"] / GROWTH_COUNT

    # 清理中间列
    df = df.drop(columns=["value_score_core", "growth_score_core"], errors="ignore")

    # ── 关联股票名称 ──
    try:
        names_df = _queries.fetch_stock_names(conn)
        df = df.merge(names_df, on="stock_code", how="left")
    except Exception:
        df["stock_name"] = ""

    # ── 止损/止盈价位（v2: 价格结构 + R:R + 板块钳制）──
    from .price_levels import compute_all as compute_price_levels
    levels_df = compute_price_levels(df)
    tp_resistance = levels_df["tp_resistance"]
    atr_pct = levels_df["atr_pct"]
    close = df["close"]

    # 分类：吻合度比较（价值满分12，成长满分17）
    is_value = (df["value_score"] / 12) >= (df["growth_score"] / 17)

    # 板块检测（科创688/创业300,301 涨跌停±20%，主板±10%）
    is_kcb_cyb = df["stock_code"].str[:3].isin(["688", "300", "301"])
    sl_floor = is_kcb_cyb.map({True: 0.06, False: 0.04})
    sl_ceil = is_kcb_cyb.map({True: 0.16, False: 0.10})
    tp_floor = is_kcb_cyb.map({True: 0.08, False: 0.05})
    tp_ceil = is_kcb_cyb.map({True: 0.25, False: 0.15})

    # ── 止损 ──
    df["sl_source"] = ""
    # 价值股：close × (1 - 2.5×ATR%)，均值回归需要更大容错
    value_sl = close * (1 - 2.5 * atr_pct)
    # 成长股：静态 Chandelier 近似（前20日高点 - 2×ATR）
    growth_sl = levels_df["chandelier_stop"]
    df["stop_loss"] = value_sl.where(is_value, growth_sl)
    df.loc[is_value, "sl_source"] = "atr"
    df.loc[~is_value, "sl_source"] = "chandelier"

    # 板块钳制
    sl_pct = (close - df["stop_loss"]) / close
    sl_clamped = sl_pct.clip(lower=sl_floor, upper=sl_ceil)
    clamped_mask = (sl_pct != sl_clamped)
    df["stop_loss"] = (close * (1 - sl_clamped)).round(2)
    df.loc[clamped_mask, "sl_source"] = "clamped"
    df["stop_loss"] = df["stop_loss"].fillna(close * 0.92)

    # ── 止盈（v3: 独立 ATR 乘数，证据：Turtle/VolatilityBox/MQL5）──
    df["tp_source"] = ""

    # 价值股：均值回归目标 = max(MA60, MA120)
    # 若 close 已在 MA 之上（均值回归不适用），退化为 3×ATR
    value_tp = levels_df["value_tp"]
    value_above_ma = value_tp <= close
    value_tp_final = value_tp.where(~value_above_ma, close * (1 + 3.0 * atr_pct))

    # 成长股：独立 3×ATR 乘数，阻力位仅当高于 close 时作为上限
    growth_tp_atr = close * (1 + 3.0 * atr_pct)
    resistance_valid = tp_resistance > close
    growth_tp = growth_tp_atr.where(
        ~resistance_valid | (growth_tp_atr < tp_resistance), tp_resistance
    )

    df["take_profit"] = value_tp_final.where(is_value, growth_tp)
    df.loc[is_value & ~value_above_ma, "tp_source"] = "ma_reversion"
    df.loc[is_value & value_above_ma, "tp_source"] = "atr"
    df.loc[~is_value & (~resistance_valid | (growth_tp_atr < tp_resistance)), "tp_source"] = "atr"
    df.loc[~is_value & resistance_valid & (growth_tp_atr >= tp_resistance), "tp_source"] = "resistance"

    # 板块钳制
    tp_pct = (df["take_profit"] - close) / close
    tp_clamped = tp_pct.clip(lower=tp_floor, upper=tp_ceil)
    tp_clamped_mask = (tp_pct != tp_clamped)
    df["take_profit"] = (close * (1 + tp_clamped)).round(2)
    df.loc[tp_clamped_mask, "tp_source"] = "clamped"
    df["take_profit"] = df["take_profit"].fillna(close * 1.05)

    # R:R 警告
    final_rr = ((df["take_profit"] - close) / (close - df["stop_loss"])).where(
        close > df["stop_loss"], 0
    )
    df["tp_warning"] = ""
    df.loc[is_value & value_above_ma, "tp_warning"] = "回归空间不足"
    df.loc[final_rr < 1.5, "tp_warning"] = "收益风险比不足"

    # SL/TP 百分比（基于 close，供回测用 entry 重算绝对价位）
    df["sl_pct"] = ((close - df["stop_loss"]) / close * 100).round(2)
    df["tp_pct"] = ((df["take_profit"] - close) / close * 100).round(2)

    # T+1 最坏情况滑点：板块涨跌停幅度
    df["max_slippage_pct"] = is_kcb_cyb.map({True: 20.0, False: 10.0})

    # ── 双榜排序 ──
    rank_cols = ["stock_code", "stock_name", "close", "stop_loss", "take_profit",
                 "sl_pct", "tp_pct",
                 "sl_source", "tp_source", "tp_warning", "max_slippage_pct",
                 "value_score", "growth_score", "value_fit", "growth_fit"]

    value_rank = df.nlargest(top_n, "value_score")[
        rank_cols + ["value_hits"]
    ].reset_index(drop=True)

    growth_rank = df.nlargest(top_n, "growth_score")[
        rank_cols + ["growth_hits"]
    ].reset_index(drop=True)

    # ── Meta ──
    meta = {
        "trade_date": trade_date,
        "total_stocks": len(bases_df),
        "value_avg_score": round(df["value_score"].mean(), 2),
        "growth_avg_score": round(df["growth_score"].mean(), 2),
        "value_top_score": int(df["value_score"].max()) if not df.empty else 0,
        "growth_top_score": int(df["growth_score"].max()) if not df.empty else 0,
        "min_amount": min_amount,
        "filter_st": filter_st,
        "has_overrides": bool(threshold_overrides),
        "warnings": meta_warnings,
    }

    return {
        "meta": meta,
        "value_rank": value_rank,
        "growth_rank": growth_rank,
        "condition_hits": condition_hits,
        "stock_codes": df["stock_code"].values,
    }
