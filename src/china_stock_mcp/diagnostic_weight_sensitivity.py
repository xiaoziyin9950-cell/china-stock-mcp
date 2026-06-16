#!/usr/bin/env python
"""权重参数平原检验 —— 验证 index_style_detector 中权重系数的稳定性。

对 6 个权重参数做网格扫描，在 20 个采样日上检验主导风格标签是否稳定。
不依赖回测——只检验"参数 ±0.1 范围内标签是否翻转"。

输出：
  - 每个权重维度的"平原宽度"（标签稳定的参数范围）
  - 当前值是否落在平原内
  - 如果当前值在悬崖上，建议调整到最近平原中心
"""

from __future__ import annotations

import itertools
from datetime import date, timedelta

import pandas as pd

from . import _queries


# ── 待检验权重 ──────────────────────────────────────────────
# 仅 medium 权重影响 dominant_style（short_term 无权重参数，
# dominant_style = short + medium 联合判定）。
# composite 权重只影响 value_growth.label（展示值），不参与
# dominant_style 判定，故不在本检验范围内。
WEIGHT_GRID = {
    "medium_ret20_w":    (0.55, 0.35, 0.75, 0.05),
    "medium_ma60_w":     (0.45, 0.25, 0.65, 0.05),
}

# 采样日数量
SAMPLE_DAYS = 20
# 每 N 个交易日取一天
SAMPLE_INTERVAL = 6


def _get_sample_dates(conn, start_date: str, n: int = SAMPLE_DAYS,
                      interval: int = SAMPLE_INTERVAL) -> list[str]:
    """从 start_date 向前取均匀间隔的交易日。"""
    calendar = _queries.fetch_kline_trade_dates(conn, start_date)

    if calendar.empty:
        return []

    dates = sorted(calendar["trade_date"].values, reverse=True)
    sampled = []
    for i, d in enumerate(dates):
        if i % interval == 0:
            sampled.append(str(d)[:10])
        if len(sampled) >= n:
            break
    return sampled


def _norm_label(dominant_style: str) -> str:
    """将 dominant_style 归一到 value/growth/balanced。
    value_short → value, growth_short → growth。"""
    if dominant_style.startswith("value"):
        return "value"
    elif dominant_style.startswith("growth"):
        return "growth"
    return "balanced"


def _safe_ratio(value_st: float, growth_st: float) -> float:
    """计算 value/growth 比值，处理零除。"""
    if growth_st == 0 and value_st == 0:
        return 1.0
    elif growth_st == 0:
        return float("inf") if value_st > 0 else 1.0
    elif value_st == 0:
        return 0.0
    return value_st / growth_st


def _compute_dominant(sample_dates: list[str], conn,
                      ret20_w: float, ma60_w: float) -> list[str]:
    """在给定权重下，返回每个采样日的主导风格标签。

    复刻 index_style_detector.detect() 的判定逻辑：
      short_term (_short_score) → medium_term (_medium_score, 使用 ret20_w/ma60_w)
      → 联合判定 dominant_style（短期优先，中期辅助确认）。
    """
    from functools import partial
    from .index_style_detector import fetch_data, _short_score, _medium_score, _team_stats

    VALUE_LEADING_THRESHOLD = 1.15
    GROWTH_LEADING_THRESHOLD = 0.85

    labels = []

    for trade_date in sample_dates:
        try:
            style_df, _, _, _, _ = fetch_data(trade_date, conn)

            value_mask = style_df["style_role"].str.contains("value_proxy", na=False)
            growth_mask = style_df["style_role"].str.contains("growth_proxy", na=False)
            value_df = style_df[value_mask]
            growth_df = style_df[growth_mask]

            ret5_all = style_df["ret_5d"]
            ret20_all = style_df["ret_20d"]
            ret5_pct = ret5_all.rank(pct=True)
            ret20_pct = ret20_all.rank(pct=True)

            # 短期维度：纯 ret_5d 百分位
            v_st_short, _ = _team_stats(value_df, partial(_short_score, ret5_pct=ret5_pct))
            g_st_short, _ = _team_stats(growth_df, partial(_short_score, ret5_pct=ret5_pct))
            st_ratio = _safe_ratio(v_st_short, g_st_short)
            if st_ratio == float("inf") or st_ratio > VALUE_LEADING_THRESHOLD:
                st_label = "value_leading"
            elif st_ratio < GROWTH_LEADING_THRESHOLD:
                st_label = "growth_leading"
            else:
                st_label = "balanced"

            # 中期维度：ret_20d + ma60，使用 medium 权重（关键：ret20_w, ma60_w 终被使用）
            v_st_med, _ = _team_stats(
                value_df,
                partial(_medium_score, ret20_pct=ret20_pct, ret20_w=ret20_w, ma60_w=ma60_w),
            )
            g_st_med, _ = _team_stats(
                growth_df,
                partial(_medium_score, ret20_pct=ret20_pct, ret20_w=ret20_w, ma60_w=ma60_w),
            )
            mt_ratio = _safe_ratio(v_st_med, g_st_med)
            if mt_ratio == float("inf") or mt_ratio > VALUE_LEADING_THRESHOLD:
                mt_label = "value_leading"
            elif mt_ratio < GROWTH_LEADING_THRESHOLD:
                mt_label = "growth_leading"
            else:
                mt_label = "balanced"

            # 主导风格：短期优先，中期辅助确认（与 detect() 一致）
            if st_label == "value_leading" and mt_label == "value_leading":
                dominant = "value"
            elif st_label == "growth_leading" and mt_label == "growth_leading":
                dominant = "growth"
            elif st_label == "value_leading":
                dominant = "value_short"
            elif st_label == "growth_leading":
                dominant = "growth_short"
            elif mt_label == "value_leading":
                dominant = "value"
            elif mt_label == "growth_leading":
                dominant = "growth"
            else:
                dominant = "balanced"

            labels.append(_norm_label(dominant))

        except Exception:
            labels.append("error")

    return labels


def run(conn, trade_date: str) -> dict:
    """运行权重敏感性检验。

    Args:
        conn: DuckDB 连接
        trade_date: 基准交易日（从此日期向前采样）

    Returns:
        {"weight_analysis": {...}, "recommendations": [...]}
    """
    sample_dates = _get_sample_dates(conn, trade_date)
    if len(sample_dates) < 5:
        return {"error": "采样日不足", "sample_dates": sample_dates}

    # ── 基线：当前权重下的标签 ──
    from .index_style_detector import detect as baseline_detect
    baseline_labels = []

    for d in sample_dates:
        try:
            diag = baseline_detect(d, conn)
            baseline_labels.append(_norm_label(diag["dominant_style"]))
        except Exception:
            baseline_labels.append("error")

    # ── 单参数敏感性扫描 ──
    results = {}

    for param_name, (current, lo, hi, step) in WEIGHT_GRID.items():
        values = []
        v = lo
        while v <= hi + 1e-9:
            values.append(round(v, 2))
            v += step

        stability = {}
        for val in values:
            # 构造参数：非扫描参数保持当前值
            kwargs = {
                "ret20_w": WEIGHT_GRID["medium_ret20_w"][0],
                "ma60_w": WEIGHT_GRID["medium_ma60_w"][0],
            }
            kwargs[param_name] = val

            labels = _compute_dominant(
                sample_dates, conn,
                kwargs["ret20_w"], kwargs["ma60_w"],
            )

            # 统计与基线一致的日数
            match_count = sum(1 for b, l in zip(baseline_labels, labels) if b == l)
            stability[val] = {
                "match_rate": round(match_count / len(labels), 4) if labels else 0,
                "labels": labels[:5],  # 前5日样本
            }

        results[param_name] = {
            "current": current,
            "stability": stability,
        }

    # ── 生成建议 ──
    recommendations = []
    for param_name, info in results.items():
        current = info["current"]
        stability = info["stability"]

        # 找平原：最长连续 match_rate >= 0.9 的区间
        sorted_vals = sorted(stability.keys())
        best_lo = current
        best_hi = current
        best_len = 0

        i = 0
        while i < len(sorted_vals):
            if stability[sorted_vals[i]].get("match_rate", 0) >= 0.9:
                j = i
                while j < len(sorted_vals) and stability[sorted_vals[j]].get("match_rate", 0) >= 0.9:
                    j += 1
                seg_len = j - i
                if seg_len > best_len:
                    best_len = seg_len
                    best_lo = sorted_vals[i]
                    best_hi = sorted_vals[j - 1]
                i = j
            else:
                i += 1

        best_rate = stability.get(current, {}).get("match_rate", 0)

        # 当前值稳定性
        if best_rate >= 0.9:
            recommendations.append(
                f"[OK] {param_name}={current}: 稳定平原 [{best_lo},{best_hi}], "
                f"一致率 {best_rate:.0%}"
            )
        elif best_rate >= 0.7:
            recommendations.append(
                f"[边缘] {param_name}={current}: 一致率 {best_rate:.0%}, "
                f"建议移到平原中心 {round((best_lo + best_hi) / 2, 2)}"
            )
        else:
            recommendations.append(
                f"[悬崖] {param_name}={current}: 一致率仅 {best_rate:.0%}, "
                f"强烈建议调整为 {round((best_lo + best_hi) / 2, 2)}"
            )

    return {
        "sample_dates": sample_dates,
        "baseline_labels": baseline_labels,
        "weight_analysis": results,
        "recommendations": recommendations,
    }
