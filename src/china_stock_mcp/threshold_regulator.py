#!/usr/bin/env python
"""阈值调节模块 —— 辅助栏诊断 → 条件阈值覆盖。

读取 index_style_detector 的 5 栏输出，按 MCP_BINARY_DICTIONARY_SPEC.md
的辅助栏调节规则，生成 threshold_overrides dict。

规则:
  情绪恐慌 → 价值侧 RSI 从 35 收紧到 30, 距120高点从 -0.30 收紧到 -0.35,
             布林下轨从 1.5σ 收紧到 1.8σ, 量比从 0.60 放宽到 0.70
  情绪过热 → 成长侧 RSI 上限从 75 收紧到 65, 量比下限从 1.50 收紧到 1.80
  行业撕裂 → 全部阈值放松 10%
  风格极化 → 强势侧条件放松 10%, 弱势侧条件收紧 10%
"""

from __future__ import annotations

import math


# ── 条件键 → 默认阈值（分位值版本，0-1 之间）──
# 每个值附带 relax_dir:
#   "up"   = 放宽 = 数值变大（×factor），收紧 = 数值变小（÷factor）
#   "down" = 放宽 = 数值变小（÷factor），收紧 = 数值变大（×factor）
#
# 判定规则:
#   对于 ≤X 条件（max）: 放宽 = X 变大 → "up"
#   对于 ≥X 条件（min）: 放宽 = X 变小 → "down"
#   对于范围条件: min → "down", max → "up"
CONDITION_DEFAULTS = {
    # 价值侧（全部为 ≤percentile 条件）
    "v1_high120":     {"max": (0.15, "up")},
    "v3_ma20_dev":    {"max": (0.20, "up")},
    "v8_vol_ratio":   {"max": (0.20, "up")},
    "v12_vol_price_div": {"cum_return_max": (0.15, "up"), "vol_ratio_5d_max": (0.25, "up")},
    "v14_atr_low":    {"max": (0.20, "up")},
    "v15_boll_lower": {"max": (0.15, "up")},
    "v20_rsi":        {"max": (0.25, "up")},
    "v22_willr":      {"max": (0.20, "up")},
    "v23_days_since_high": {"min_days": (90, "down")},  # 自然天数，非分位
    # 成长侧（≥percentile 条件用 min, 范围条件用 min+max）
    "g1_high120":     {"min": (0.70, "down")},
    "g2_low20":       {"min": (0.70, "down")},
    "g3_ma20_dev":    {"min": (0.50, "down"), "max": (0.85, "up")},
    "g5_ma20_slope":  {"min": (0.50, "down"), "max": (0.85, "up")},
    "g8_vol_ratio":   {"min": (0.80, "down")},
    "g9_vol_streak":  {"min_days": (2, "down")},        # 自然天数，非分位
    "g11_vol_price_sync": {"min": (0.70, "down")},
    "g16_cci":        {"min": (0.80, "down")},
    "g20_rsi":        {"min": (0.60, "down"), "max": (0.90, "up")},
    "g23_days_since_high": {"max_days": (5, "up")},     # 自然天数，非分位
}

# ── 价值侧条件 ID 列表（用于全局调节和极化）──
VALUE_CONDITION_IDS = [
    "v1_high120", "v3_ma20_dev", "v4_ma_align", "v7_up_streak",
    "v8_vol_ratio", "v12_vol_price_div", "v13_mfi_div", "v14_atr_low",
    "v15_boll_lower", "v20_rsi", "v22_willr", "v23_days_since_high",
]

# ── 成长侧条件 ID 列表 ──
GROWTH_CONDITION_IDS = [
    "g1_high120", "g2_low20", "g3_ma20_dev", "g4_ma_align",
    "g5_ma20_slope", "g6_new_high", "g7_up_streak", "g8_vol_ratio",
    "g9_vol_streak", "g10_obv_lead", "g11_vol_price_sync",
    "g15_boll_mid", "g16_cci", "g17_ma_cross", "g18_macd_golden",
    "g20_rsi", "g23_days_since_high",
]

# 极化判定：实际使用双阈值（绝对差 ≥2pp 且 相对比 ≥1.5x），见 _detect_polarization()

# 硬上限：单值偏离默认值不超过 ±30%
HARD_CAP_DEVIATION = 0.30

# ── 情绪极端值目标（冰点/过热的极值，用于连续插值）──
# 线性插值: effective = default + strength × (target - default)
# strength=1.0 → 完全使用极值; strength=0.0 → 使用默认值
ICE_OVERRIDE_TARGETS = {
    "v20_rsi":        {"max": 0.10},
    "v1_high120":     {"max": 0.08},
    "v15_boll_lower": {"max": 0.08},
    "v8_vol_ratio":   {"max": 0.30},
}
FEVER_OVERRIDE_TARGETS = {
    "g20_rsi":        {"max": 0.80},
    "g8_vol_ratio":   {"min": 0.88},
}


def _interpolate_emotion_overrides(targets: dict, strength: float, source_label: str) -> dict:
    """在 CONDITION_DEFAULTS 和情绪极值之间按 strength 线性插值。

    Args:
        targets: {condition_id: {param: extreme_value}}
        strength: 0.0 (默认) ~ 1.0 (极值)
        source_label: 覆盖来源标记

    strength ≥ 0.5 (即 score ≤ 25 冰点 / score ≥ 75 过热) 时标记 _intentional
    以绕过硬上限钳制——保持"极端情绪时大幅收紧阈值"的设计意图。
    中等强度 (strength < 0.5) 不标记，硬上限正常生效。
    """
    result = {}
    for cid, params in targets.items():
        defaults = CONDITION_DEFAULTS.get(cid, {})
        adjusted = {}
        for key, target_val in params.items():
            if key in defaults:
                default_val, _dir = defaults[key]
                effective = round(default_val + strength * (target_val - default_val), 4)
            else:
                effective = target_val
            adjusted[key] = effective
        adjusted["_source"] = source_label
        adjusted["_strength"] = round(strength, 4)
        if strength >= 0.5:
            adjusted["_intentional"] = True
        result[cid] = adjusted
    return result


def _apply_sentiment_overrides(sentiment: dict) -> dict:
    """情绪栏 → 阈值覆盖（连续强度版本）。

    score 在 [0, 100] 上连续映射到覆写强度，消除二值悬崖:
      - score ≤ 50: ice_strength = 1 - score/50  (0→1.0, 25→0.5, 50→0.0)
      - score ≥ 50: fever_strength = score/50 - 1 (50→0.0, 75→0.5, 100→1.0)

    结构性冰点/过热不施加覆写（弱势源于轮动而非恐慌，收紧阈值可能"接飞刀"）。
    """
    score = sentiment.get("score", 50.0)
    context = sentiment.get("context", "broad")

    # 连续强度
    if score <= 50:
        ice_strength = max(0.0, 1.0 - score / 50.0)
    else:
        ice_strength = 0.0

    if score >= 50:
        fever_strength = max(0.0, score / 50.0 - 1.0)
    else:
        fever_strength = 0.0

    overrides = {}

    if ice_strength > 0.01:
        if context == "structural_ice":
            overrides["_structural_ice_note"] = (
                "价值板块弱势源于结构性轮动（资金向成长迁移），"
                "非全面恐慌——保持默认价值阈值，不主动寻找超跌"
            )
        else:
            ice_ov = _interpolate_emotion_overrides(ICE_OVERRIDE_TARGETS, ice_strength, "continuous_ice")
            overrides.update(ice_ov)

    if fever_strength > 0.01:
        if context == "structural_fever":
            overrides["_structural_fever_note"] = (
                "成长板块强势源于结构性轮动（资金从传统板块迁移），"
                "非全面狂热——保持默认成长阈值，不主动限制强势股"
            )
        else:
            fever_ov = _interpolate_emotion_overrides(FEVER_OVERRIDE_TARGETS, fever_strength, "continuous_fever")
            overrides.update(fever_ov)

    return overrides


def _detect_style_sector_divergence(value_growth: dict, sector_theme: dict) -> bool:
    """检测风格栏与行业栏是否背离。

    背离 = 风格栏判 growth_leading 但行业栏偏 value（或反之）。
    """
    vg_label = value_growth.get("label", "balanced")
    sector_bias = sector_theme.get("sector_bias", "neutral")

    if vg_label == "growth_leading" and sector_bias == "value":
        return True
    if vg_label == "value_leading" and sector_bias == "growth":
        return True
    return False


def _detect_polarization(value_growth: dict, sector_theme: dict) -> str | None:
    """检测风格极化。

    基于行业栏 top 2 组的实际收益差距判断，避免 rank 倒数导致的固定触发。
    需同时满足绝对收益差和相对比值两个条件。

    Returns:
        "value" — 价值侧极化, "growth" — 成长侧极化, None — 未极化
    """
    top_groups = sector_theme.get("short_term", {}).get("top_groups", [])
    if len(top_groups) < 2:
        return None

    g1, g2 = top_groups[0], top_groups[1]
    bias = g1.get("bias")
    if bias not in ("value", "growth"):
        return None

    ret1_raw = float(g1.get("avg_ret_5d", 0))
    ret2_raw = float(g2.get("avg_ret_5d", 0))

    # 第一名收益绝对值过低时不判定极化（缺乏实际意义）
    if abs(ret1_raw) < 1.0:
        return None

    abs_gap = abs(ret1_raw - ret2_raw)

    # 比值仅在两者同号时有意义，异号时自动满足比值条件
    if ret1_raw * ret2_raw > 0:
        ratio_gap = abs(ret1_raw) / max(abs(ret2_raw), 1e-6)
    else:
        ratio_gap = 999.0

    # 双阈值：绝对差 ≥2pp 且 相对比 ≥1.5x
    if abs_gap >= 2.0 and ratio_gap >= 1.5:
        return bias

    return None


def _relax_condition(value: float, factor: float, direction: str) -> float:
    """放松阈值（让条件更容易满足）。

    "up":   数值变大 = ×factor
    "down": 数值变小 = ÷factor
    """
    if direction == "up":
        return round(value * factor, 4)
    else:  # "down"
        return round(value / factor, 4)


def _tighten_condition(value: float, factor: float, direction: str) -> float:
    """收紧阈值（让条件更难满足）。与 _relax_condition 反向。"""
    if direction == "up":
        return round(value / factor, 4)
    else:  # "down"
        return round(value * factor, 4)


def _default_threshold_values(side: str) -> dict:
    """提取一侧条件的默认阈值（不带方向标记）。"""
    cond_ids = VALUE_CONDITION_IDS if side == "value" else GROWTH_CONDITION_IDS
    result = {}
    for cid in cond_ids:
        defaults = CONDITION_DEFAULTS.get(cid)
        if defaults is None:
            continue
        vals = {}
        for key, (val, _dir) in defaults.items():
            vals[key] = val
        result[cid] = vals
    return result


def _apply_global_relax(overrides: dict, side: str, factor: float) -> None:
    """将全局放宽应用到指定侧已有覆盖的条件。

    从 CONDITION_DEFAULTS 读取方向标记，对已有覆盖按正确方向放宽。
    """
    cond_ids = VALUE_CONDITION_IDS if side == "value" else GROWTH_CONDITION_IDS

    for cid in cond_ids:
        if cid not in overrides:
            continue
        defaults = CONDITION_DEFAULTS.get(cid, {})
        for key in list(overrides[cid]):
            if key.startswith("_"):
                continue
            direction = "up"  # 安全默认值
            if key in defaults:
                _val, direction = defaults[key]
            overrides[cid][key] = _relax_condition(
                overrides[cid][key], factor, direction
            )


def _default_override_for_side(side: str, factor: float, operation: str = "tighten") -> dict:
    """生成一侧数值条件的默认覆盖（用于极化调节）。

    从 CONDITION_DEFAULTS 读取方向标记进行收紧或放松。
    """
    cond_ids = VALUE_CONDITION_IDS if side == "value" else GROWTH_CONDITION_IDS
    result = {}
    for cid in cond_ids:
        defaults = CONDITION_DEFAULTS.get(cid)
        if defaults is None:
            continue
        adjusted = {}
        for key, (val, direction) in defaults.items():
            if operation == "tighten":
                adjusted[key] = _tighten_condition(val, factor, direction)
            else:
                adjusted[key] = _relax_condition(val, factor, direction)
        result[cid] = adjusted
    return result


def _apply_hard_cap(overrides: dict, max_deviation: float = HARD_CAP_DEVIATION) -> int:
    """对每个覆盖值施加 ±max_deviation 硬上限。

    防止情绪→撕裂→极化三层复合后，单值偏离默认值过度。
    跳过带 _intentional 标记的覆写（如冰点/过热情绪覆写）——这些是
    有意设置的极端值。安全理由：后续 divergence 层是全局放宽（×1.10），
    将极端值向默认方向回拉；极化弱侧收紧（÷1.10）的额外偏离极小（~4pp）。
    若钳制情绪覆写则"恐慌时收紧找最深超跌"的设计意图失效。
    """
    capped_count = 0
    for cid in list(overrides.keys()):
        if cid.startswith("_"):
            continue
        if overrides[cid].get("_intentional"):
            continue
        defaults = CONDITION_DEFAULTS.get(cid)
        if defaults is None:
            continue
        for key in list(overrides[cid].keys()):
            if key not in defaults:
                continue
            default_val, _dir = defaults[key]
            adjusted = overrides[cid][key]
            if default_val == 0:
                continue
            deviation = abs(adjusted - default_val) / abs(default_val)
            if deviation > max_deviation:
                if adjusted > default_val:
                    overrides[cid][key] = round(default_val * (1 + max_deviation), 4)
                else:
                    overrides[cid][key] = round(default_val * (1 - max_deviation), 4)
                capped_count += 1
    return capped_count


def regulate(style_diag: dict) -> dict:
    """根据风格诊断生成阈值覆盖。

    Args:
        style_diag: index_style_detector.detect() 的返回 dict

    Returns:
        threshold_overrides: 条件键 → {参数: 新阈值} 的 dict
            特殊键 "_meta" 包含调节理由
    """
    overrides: dict = {}
    meta: list[str] = []

    sentiment = style_diag.get("sentiment", {})
    value_growth = style_diag.get("value_growth", {})
    sector_theme = style_diag.get("sector_theme", {})

    # ── 第1层：情绪调节 ──
    sent_overrides = _apply_sentiment_overrides(sentiment)
    if sent_overrides:
        overrides.update(sent_overrides)
        cond_keys = [k for k in sent_overrides if not k.startswith("_")]
        context = sentiment.get("context", "broad")
        score = sentiment.get("score", 50.0)

        # 提取强度信息用于元报告
        ice_strength = 0.0
        fever_strength = 0.0
        for v in sent_overrides.values():
            if isinstance(v, dict):
                s = v.get("_strength", 0)
                src = v.get("_source", "")
                if "ice" in src:
                    ice_strength = max(ice_strength, s)
                elif "fever" in src:
                    fever_strength = max(fever_strength, s)

        if context == "structural_ice":
            meta.append(f"情绪=结构性冰点 (score={score:.1f}): 无覆盖——弱势源于轮动非恐慌")
        elif context == "structural_fever":
            meta.append(f"情绪=结构性过热 (score={score:.1f}): 无覆盖——强势源于轮动非恐慌")
        elif ice_strength > 0:
            label = sentiment.get("label", "normal")
            meta.append(f"情绪={label} ice_strength={ice_strength:.2f} (score={score:.1f}): {cond_keys}")
        elif fever_strength > 0:
            label = sentiment.get("label", "normal")
            meta.append(f"情绪={label} fever_strength={fever_strength:.2f} (score={score:.1f}): {cond_keys}")
        else:
            meta.append(f"情绪={sentiment.get('label', 'normal')} (score={score:.1f}): 无覆盖")

    # ── 第2层：行业撕裂检测 → 全局放宽 10% ──
    is_divergent = _detect_style_sector_divergence(value_growth, sector_theme)
    if is_divergent:
        relax_factor = 1.10
        # 对已有覆盖的条件放宽
        _apply_global_relax(overrides, "value", relax_factor)
        _apply_global_relax(overrides, "growth", relax_factor)
        # 对尚未覆盖的条件，从 CONDITION_DEFAULTS 生成默认值并放宽
        for side in ("value", "growth"):
            side_defaults = _default_override_for_side(side, relax_factor, "relax")
            for cid, vals in side_defaults.items():
                if cid not in overrides:
                    overrides[cid] = vals
                else:
                    for k, v in vals.items():
                        if k not in overrides[cid]:
                            overrides[cid][k] = v
        overrides["_global_relax"] = {"factor": relax_factor, "reason": "style_sector_divergence"}
        meta.append(f"行业撕裂: 全局放宽 {relax_factor-1:.0%}")

    # ── 第3层：风格极化 → 不对称调节 ──
    polarization = _detect_polarization(value_growth, sector_theme)
    if polarization:
        rel_factor = 1.10
        if polarization == "value":
            # 强侧（价值）: 已有覆盖放宽 + 未覆盖条件从默认值生成放宽
            _apply_global_relax(overrides, "value", rel_factor)
            value_relaxed = _default_override_for_side("value", rel_factor, "relax")
            for cid, vals in value_relaxed.items():
                if cid not in overrides:
                    overrides[cid] = vals
                else:
                    for k, v in vals.items():
                        if k not in overrides[cid]:
                            overrides[cid][k] = v
            # 弱侧（成长）: 已有覆盖收紧 + 未覆盖条件从默认值生成收紧
            growth_tightened = _default_override_for_side("growth", rel_factor)
            for cid, vals in growth_tightened.items():
                if cid not in overrides:
                    overrides[cid] = vals
                else:
                    for k, v in vals.items():
                        if k not in overrides[cid]:
                            overrides[cid][k] = v
            overrides["_polarization"] = {"direction": "value", "factor": rel_factor}
            meta.append(f"风格极化(价值): 价值放宽{rel_factor-1:.0%}, 成长收紧{rel_factor-1:.0%}")
        else:
            # 强侧（成长）: 已有覆盖放宽 + 未覆盖条件从默认值生成放宽
            _apply_global_relax(overrides, "growth", rel_factor)
            growth_relaxed = _default_override_for_side("growth", rel_factor, "relax")
            for cid, vals in growth_relaxed.items():
                if cid not in overrides:
                    overrides[cid] = vals
                else:
                    for k, v in vals.items():
                        if k not in overrides[cid]:
                            overrides[cid][k] = v
            # 弱侧（价值）: 已有覆盖收紧 + 未覆盖条件从默认值生成收紧
            value_tightened = _default_override_for_side("value", rel_factor)
            for cid, vals in value_tightened.items():
                if cid not in overrides:
                    overrides[cid] = vals
                else:
                    for k, v in vals.items():
                        if k not in overrides[cid]:
                            overrides[cid][k] = v
            overrides["_polarization"] = {"direction": "growth", "factor": rel_factor}
            meta.append(f"风格极化(成长): 成长放宽{rel_factor-1:.0%}, 价值收紧{rel_factor-1:.0%}")

    # ── 第4层：±30% 硬上限钳制 ──
    capped = _apply_hard_cap(overrides)
    if capped > 0:
        meta.append(f"硬上限钳制: {capped} 个阈值被限制在 ±{HARD_CAP_DEVIATION:.0%} 以内")

    # 清理空覆盖
    for cid in list(overrides.keys()):
        if cid.startswith("_"):
            continue
        if not overrides[cid]:
            del overrides[cid]

    overrides["_meta"] = meta
    return overrides
