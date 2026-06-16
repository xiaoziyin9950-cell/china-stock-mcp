#!/usr/bin/env python
"""Dashboard JSON 构建器 —— 将管线产出组装为 UI 看板格式。

server.py 和 __main__.py 共享此模块，避免重复逻辑。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


# ── 信号条件中文翻译 ──────────────────────────────────────────
CONDITION_CN = {
    # 价值网 12 条件
    "v1_high120": "距120日高<15%",
    "v3_ma20_dev": "MA20偏离<20%",
    "v4_ma_align": "均线空头排列",
    "v7_up_streak": "连涨中断",
    "v8_vol_ratio": "缩量",
    "v12_vol_price_div": "量价背离",
    "v13_mfi_div": "MFI底背离",
    "v14_atr_low": "低波动",
    "v15_boll_lower": "布林下轨",
    "v20_rsi": "RSI超卖",
    "v22_willr": "W%R超卖",
    "v23_days_since_high": "长期回调≥90天",
    # 成长网 17 条件
    "g1_high120": "距120日高<30%",
    "g2_low20": "距20日低<30%",
    "g3_ma20_dev": "MA20偏离适中",
    "g4_ma_align": "均线多头排列",
    "g5_ma20_slope": "MA20上升斜率",
    "g6_new_high": "创20日新高",
    "g7_up_streak": "连涨≥2天",
    "g8_vol_ratio": "放量",
    "g9_vol_streak": "持续放量",
    "g10_obv_lead": "OBV领先价格",
    "g11_vol_price_sync": "量价同步",
    "g15_boll_mid": "站上MA20",
    "g16_cci": "CCI强势",
    "g17_ma_cross": "均线金叉",
    "g18_macd_golden": "MACD金叉",
    "g20_rsi": "RSI强势",
    "g23_days_since_high": "长期强势≥90天",
}

STYLE_LABEL_CN = {
    "value_leading": "价值领先",
    "growth_leading": "成长领先",
    "value_dominant": "价值主导",
    "growth_dominant": "成长主导",
    "value": "价值",
    "growth": "成长",
    "value_short": "短期价值",
    "growth_short": "短期成长",
    "balanced": "均衡",
    "neutral": "中性",
}

SIZE_LABEL_CN = {
    "large_leading": "大盘领先",
    "mid_leading": "中盘领先",
    "small_leading": "小盘领先",
    "balanced": "均衡",
}

SENTIMENT_LABEL_CN = {
    "ice": "冰点",
    "fever": "过热",
    "cold": "偏冷",
    "warm": "偏暖",
    "normal": "中性",
    "structural_ice": "结构冰点",
    "structural_fever": "结构过热",
    "polarized": "两极分化",
    "cautious": "谨慎",
    "optimistic": "乐观",
}


def _translate_hits(hits: list[str]) -> list[str]:
    """将条件 ID 列表翻译为中文标签"""
    if not hits:
        return []
    return [CONDITION_CN.get(h, h) for h in hits]


def build(*,
    trade_date: str,
    style_diag: dict,
    engine_output: dict,
    breadth: dict,
    amount_divergence: float = 0.0,
    sector_hot: list[dict] | None = None,
    contradictions: list[dict] | None = None,
    data_warnings: list[dict] | None = None,
) -> dict:
    """组装 UI 看板 dict，不依赖 MCP 协议。"""

    vg = style_diag.get("value_growth", {})
    sz = style_diag.get("size", {})
    sentiment = style_diag.get("sentiment", {})
    sector = style_diag.get("sector_theme", {})
    st = vg.get("short_term", {})
    mt = vg.get("medium_term", {})
    diag_meta = engine_output.get("scorer_meta", {})
    sp = engine_output.get("structural_polarization")
    sent_label = sentiment.get("label", "normal")

    if contradictions is None:
        contradictions = []
    if data_warnings is None:
        data_warnings = []
    if sector_hot is None:
        sector_hot = []

    # ── 置信度 ──
    conf_discounts = []
    if contradictions:
        conf_discounts.append(f"{len(contradictions)} 个矛盾信号")
    if data_warnings:
        conf_discounts.append("数据滞后")
    if not (amount_divergence < 0.10):
        conf_discounts.append(f"跨源验证差异 {amount_divergence:.1%}")
    confidence = (
        "高" if len(conf_discounts) == 0
        else "中" if len(conf_discounts) <= 1
        else "低"
    )

    # ── 市场状态 ──
    if sent_label == "ice":
        state = (
            "结构性分化（伪冰点）"
            if any(c.get("type") == "structural_polarization" for c in contradictions)
            else "冰点 — 关注均值回归"
        )
    elif sent_label == "fever":
        state = "过热 — 注意风险控制"
    elif sentiment.get("score", 50) <= 40:
        state = "偏冷 — 适度关注价值"
    elif sentiment.get("score", 50) >= 60:
        state = "偏暖 — 成长占优"
    else:
        state = "中性 — 无明确方向"

    # ── 建议标签 ──
    suggestions = _generate_suggestions(sent_label, diag_meta, sentiment)

    # ── 双榜提取 ──
    def _extract_rank(df, n=30):
        if df is None or (hasattr(df, "empty") and df.empty):
            return []
        cols = [
            c for c in [
                "stock_code", "stock_name", "close",
                "value_score", "growth_score", "value_fit", "growth_fit",
                "take_profit", "stop_loss",
                "sl_source", "tp_source", "tp_warning", "max_slippage_pct",
                "sl_pct", "tp_pct",
                "value_hits", "growth_hits",
            ] if c in df.columns
        ]
        records = df[cols].head(n).to_dict(orient="records")
        for r in records:
            if "value_hits" in r:
                r["value_hits"] = _translate_hits(r["value_hits"])
            if "growth_hits" in r:
                r["growth_hits"] = _translate_hits(r["growth_hits"])
        return records

    return {
        "trade_date": trade_date,
        "generated_at": datetime.now().astimezone().isoformat(),
        "data_freshness": {
            "breadth_date": trade_date,
            "is_stale": False,
            "data_quality": breadth.get("data_quality", "unknown"),
            "source": breadth.get("source", "unknown"),
            "warnings": data_warnings,
        },
        "header": {
            "dominant_style": STYLE_LABEL_CN.get(
                style_diag.get("dominant_style", ""),
                style_diag.get("dominant_style", ""),
            ),
            "sentiment_label": SENTIMENT_LABEL_CN.get(sent_label, sent_label),
            "sentiment_score": sentiment.get("score"),
            "confidence": confidence,
            "confidence_discounts": conf_discounts,
            "market_state": state,
        },
        "market_breadth": {
            "universe": int(breadth.get("universe_count", 0)),
            "up_pct": round(float(breadth.get("up_ratio", 0)) * 100, 1),
            "down_pct": round(float(breadth.get("down_ratio", 0)) * 100, 1),
            "median_ret_1d": round(float(breadth.get("median_return_1d", 0)), 2),
            "median_ret_5d": round(float(breadth.get("median_return_5d", 0)), 2),
            "above_ma20_pct": round(float(breadth.get("above_ma20_ratio", 0)) * 100, 1),
            "new_high_20d": int(breadth.get("new_high_20d_count", 0)),
            "new_low_20d": int(breadth.get("new_low_20d_count", 0)),
            "limit_up": int(breadth.get("limit_up_count", 0)),
            "limit_down": int(breadth.get("limit_down_count", 0)),
            "total_amount_yi": round(float(breadth.get("total_amount", 0)) / 1e8, 2),
            "amount_pct_rank": round(float(breadth.get("amount_percentile_252d", 0)), 1),
            "amount_verified": amount_divergence < 0.10,
        },
        "style_panels": {
            "value_growth": {
                "label": STYLE_LABEL_CN.get(vg.get("label", ""), vg.get("label", "")),
                "ratio": round(vg.get("ratio", 1), 3),
                "confidence": round(vg.get("confidence", 0), 3),
                "short_term": {
                    "label": STYLE_LABEL_CN.get(st.get("label", ""), st.get("label", "")),
                    "ratio": st.get("ratio"),
                    "value_ret5_pct": st.get("value_ret5_pct"),
                    "growth_ret5_pct": st.get("growth_ret5_pct"),
                },
                "medium_term": {
                    "label": STYLE_LABEL_CN.get(mt.get("label", ""), mt.get("label", "")),
                    "ratio": mt.get("ratio"),
                    "value_strength": mt.get("value_strength"),
                    "growth_strength": mt.get("growth_strength"),
                },
            },
            "size": {
                "label": SIZE_LABEL_CN.get(sz.get("label", ""), sz.get("label", "")),
                "large_ret_5d": sz.get("large_ret_5d"),
                "mid_ret_5d": sz.get("mid_ret_5d"),
                "small_ret_5d": sz.get("small_ret_5d"),
            },
            "sentiment": {
                "label": SENTIMENT_LABEL_CN.get(sent_label, sent_label),
                "score": sentiment.get("score"),
                "context": sentiment.get("context", "broad"),
                "up_pct": round(sentiment.get("up_ratio", 0) * 100, 1),
                "amount_pct": sentiment.get("amount_pct_rank"),
                "ma20_pct": round(sentiment.get("above_ma20_ratio", 0) * 100, 1),
                "new_high": sentiment.get("new_high_20d_count"),
                "new_low": sentiment.get("new_low_20d_count"),
            },
            "sector_theme": {
                "bias": sector.get("sector_bias"),
                "bias_score": sector.get("bias_score"),
                "top_groups": sector.get("short_term", {}).get("top_groups", []),
            },
        },
        "rankings": {
            "value": _extract_rank(engine_output.get("value_rank")),
            "growth": _extract_rank(engine_output.get("growth_rank")),
            "meta": {
                "total_stocks": diag_meta.get("total_stocks", 0),
                "value_avg_score": diag_meta.get("value_avg_score", 0),
                "value_top_score": diag_meta.get("value_top_score", 0),
                "growth_avg_score": diag_meta.get("growth_avg_score", 0),
                "growth_top_score": diag_meta.get("growth_top_score", 0),
            },
        },
        "sector_heat": sector_hot,
        "contradictions": contradictions,
        "structural_polarization": {
            "detected": sp is not None,
            "label": sp.get("label") if sp else None,
            "description": sp.get("description", "") if sp else "",
        },
        "assessment": {
            "state": state,
            "confidence": confidence,
            "suggestions": suggestions,
        },
    }


def _generate_suggestions(sent_label: str, diag_meta: dict, sentiment: dict) -> list[dict]:
    suggestions = []
    v_top = diag_meta.get("value_top_score", 0)
    g_top = diag_meta.get("growth_top_score", 0)

    if sent_label == "ice" and v_top >= 8:
        suggestions.append({"tag": "价值机会", "text": "冰点+价值高分，关注超跌均值回归", "priority": "high"})
    if g_top >= 13:
        suggestions.append({"tag": "成长强势", "text": "成长网高分，趋势延续概率大", "priority": "high"})
    if sentiment.get("context") == "structural":
        suggestions.append({"tag": "结构分化", "text": "按板块分别判断，不宜统一覆写", "priority": "medium"})
    if sent_label == "normal" and sentiment.get("score", 50) <= 40:
        suggestions.append({"tag": "偏冷观望", "text": "情绪偏低但未到冰点，适度关注", "priority": "low"})
    if sent_label == "normal" and sentiment.get("score", 50) >= 60:
        suggestions.append({"tag": "偏暖参与", "text": "情绪偏暖，成长策略占优", "priority": "low"})
    if not suggestions:
        suggestions.append({"tag": "观望", "text": "信号不明确，建议观望", "priority": "low"})
    return suggestions
