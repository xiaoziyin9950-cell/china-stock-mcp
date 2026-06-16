#!/usr/bin/env python
"""价格位计算模块。

纯粹公式计算，不包含交易决策逻辑。
为 scorer 输出补充支撑/压力/止损参考位。

全部公式定义：
  - 支撑位: min(MA20, 近期回调低点)
  - 压力位: max(MA60, 近期反弹高点, 前高)
  - ATR 止损: close - 2 × ATR(14)
  - 均线止损: min(MA20, MA60)
"""

import pandas as pd


def _compute_support(bases_df: pd.DataFrame) -> pd.Series:
    return bases_df[["ma20", "min_close_20"]].min(axis=1)


def _compute_resistance(bases_df: pd.DataFrame) -> pd.Series:
    return bases_df[["ma60", "max_close_20", "max_close_120"]].max(axis=1)


def _compute_atr_stop(bases_df: pd.DataFrame, multiplier: float = 2.0) -> pd.Series:
    """止损价 = close × (1 - N × atr_pct)。"""
    return bases_df["close"] * (1 - multiplier * bases_df["atr_pct"])


def _compute_ma_stop(bases_df: pd.DataFrame, use_ma60: bool = False) -> pd.Series:
    if use_ma60:
        return bases_df["ma60"]
    return bases_df[["ma20", "ma60"]].min(axis=1)


def _compute_take_profit_atr(bases_df: pd.DataFrame, atr_multiple: float = 3.0) -> pd.Series:
    return bases_df["close"] * (1 + atr_multiple * bases_df["atr_pct"])


def _compute_take_profit_resistance(bases_df: pd.DataFrame) -> pd.Series:
    return _compute_resistance(bases_df)


def _compute_chandelier_stop(bases_df: pd.DataFrame, multiplier: float = 2.0) -> pd.Series:
    """静态 Chandelier 近似：前20日最高价 - N×ATR 绝对值。"""
    atr_abs = bases_df["close"] * bases_df["atr_pct"]
    return bases_df["max_close_20"] - multiplier * atr_abs


def _compute_value_take_profit(bases_df: pd.DataFrame) -> pd.Series:
    """价值止盈：均值回归目标 = max(MA60, MA120)。"""
    if "ma120" in bases_df.columns:
        return bases_df[["ma60", "ma120"]].max(axis=1)
    return bases_df["ma60"]


def _compute_rr_take_profit(
    close: pd.Series, stop_loss: pd.Series, rr_ratio: float = 2.0
) -> pd.Series:
    """固定 R:R 止盈：close + R × (close - stop_loss)。"""
    return close + rr_ratio * (close - stop_loss)


def compute_all(bases_df: pd.DataFrame) -> pd.DataFrame:
    """一次性计算全部价格位，返回 DataFrame。

    Columns:
        support, resistance, atr_stop, ma_stop, tp_atr, tp_resistance, atr_pct
    """
    result = pd.DataFrame(index=bases_df.index)
    result["support"] = _compute_support(bases_df).round(2)
    result["resistance"] = _compute_resistance(bases_df).round(2)
    result["atr_stop"] = _compute_atr_stop(bases_df).round(2)
    result["ma_stop"] = _compute_ma_stop(bases_df).round(2)
    result["atr_pct"] = bases_df["atr_pct"]
    result["tp_atr"] = _compute_take_profit_atr(bases_df).round(2)
    result["tp_resistance"] = _compute_take_profit_resistance(bases_df).round(2)
    result["chandelier_stop"] = _compute_chandelier_stop(bases_df).round(2)
    result["value_tp"] = _compute_value_take_profit(bases_df).round(2)
    if "ma120" in bases_df.columns:
        result["ma120"] = bases_df["ma120"]
    # NaN 兜底：极端数据（除零/空窗口）产生 NaN 时用 close 填
    for col in result.columns:
        if col != "atr_pct":
            result[col] = result[col].fillna(bases_df["close"])
        else:
            result[col] = result[col].fillna(0.03)
    return result
