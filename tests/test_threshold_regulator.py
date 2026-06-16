"""threshold_regulator 纯函数单元测试。

所有测试用构造的 dict 输入，不需要数据库。
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from china_stock_mcp.threshold_regulator import (
    regulate,
    _apply_sentiment_overrides,
    _detect_style_sector_divergence,
    _detect_polarization,
    _relax_condition,
    _tighten_condition,
    _apply_hard_cap,
    _apply_global_relax,
    _default_override_for_side,
    HARD_CAP_DEVIATION,
    CONDITION_DEFAULTS,
)


# ═══════════════════════════════════════════════════════════════════
# _apply_sentiment_overrides
# ═══════════════════════════════════════════════════════════════════

def test_sentiment_ice_produces_value_overrides():
    """score=10 → ice_strength=0.8 → 插值生效，_intentional 豁免硬上限"""
    overrides = _apply_sentiment_overrides({"label": "ice", "score": 10.0, "context": "broad"})
    assert "v20_rsi" in overrides
    # default=0.25, target=0.10, strength=0.8 → 0.25 + 0.8*(0.10-0.25) = 0.13
    assert overrides["v20_rsi"]["max"] == 0.13
    assert overrides["v20_rsi"]["_strength"] == 0.8
    assert overrides["v20_rsi"]["_intentional"] is True
    assert "v1_high120" in overrides
    # default=0.15, target=0.08, strength=0.8 → 0.15 + 0.8*(0.08-0.15) = 0.094
    assert overrides["v1_high120"]["max"] == 0.094
    assert "v15_boll_lower" in overrides
    assert "v8_vol_ratio" in overrides
    assert all("_source" in v for v in overrides.values() if isinstance(v, dict))


def test_sentiment_ice_marginal_is_weak():
    """score=27.37 → ice_strength=0.4526 → 中等插值，不触发 _intentional"""
    overrides = _apply_sentiment_overrides({"label": "normal", "score": 27.37, "context": "broad"})
    assert "v20_rsi" in overrides
    # default=0.25, target=0.10, strength=0.4526 → 0.25 + 0.4526*(0.10-0.25) ≈ 0.1821
    assert abs(overrides["v20_rsi"]["max"] - 0.1821) < 0.001
    assert overrides["v20_rsi"]["_strength"] == 0.4526
    assert "_intentional" not in overrides["v20_rsi"]  # strength < 0.5


def test_sentiment_fever_produces_growth_overrides():
    """score=90 → fever_strength=0.8 → 插值生效"""
    overrides = _apply_sentiment_overrides({"label": "fever", "score": 90.0, "context": "broad"})
    assert "g20_rsi" in overrides
    # default max=0.90, target=0.80, strength=0.8 → 0.90 + 0.8*(0.80-0.90) = 0.82
    assert overrides["g20_rsi"]["max"] == 0.82
    assert "g8_vol_ratio" in overrides
    # default min=0.80, target=0.88, strength=0.8 → 0.80 + 0.8*(0.88-0.80) = 0.864
    assert overrides["g8_vol_ratio"]["min"] == 0.864


def test_sentiment_normal_is_noop():
    overrides = _apply_sentiment_overrides({"label": "normal"})
    assert overrides == {}


def test_sentiment_missing_label_is_noop():
    overrides = _apply_sentiment_overrides({})
    assert overrides == {}


# ═══════════════════════════════════════════════════════════════════
# _detect_style_sector_divergence
# ═══════════════════════════════════════════════════════════════════

def test_divergence_growth_vs_value_sector():
    assert _detect_style_sector_divergence(
        {"label": "growth_leading"}, {"sector_bias": "value"}
    ) is True


def test_divergence_value_vs_growth_sector():
    assert _detect_style_sector_divergence(
        {"label": "value_leading"}, {"sector_bias": "growth"}
    ) is True


def test_no_divergence_when_aligned():
    assert _detect_style_sector_divergence(
        {"label": "value_leading"}, {"sector_bias": "value"}
    ) is False


def test_no_divergence_balanced():
    assert _detect_style_sector_divergence(
        {"label": "balanced"}, {"sector_bias": "value"}
    ) is False


def test_no_divergence_neutral_sector():
    assert _detect_style_sector_divergence(
        {"label": "value_leading"}, {"sector_bias": "neutral"}
    ) is False


def test_no_divergence_missing_keys():
    assert _detect_style_sector_divergence({}, {}) is False


# ═══════════════════════════════════════════════════════════════════
# _relax_condition / _tighten_condition
# ═══════════════════════════════════════════════════════════════════

def test_relax_up_multiplies():
    assert _relax_condition(0.20, 1.10, "up") == round(0.20 * 1.10, 4)


def test_relax_down_divides():
    assert _relax_condition(0.80, 1.10, "down") == round(0.80 / 1.10, 4)


def test_tighten_up_divides():
    assert _tighten_condition(0.20, 1.10, "up") == round(0.20 / 1.10, 4)


def test_tighten_down_multiplies():
    assert _tighten_condition(0.80, 1.10, "down") == round(0.80 * 1.10, 4)


# ═══════════════════════════════════════════════════════════════════
# _apply_hard_cap
# ═══════════════════════════════════════════════════════════════════

def test_hard_cap_clamps_above_max():
    overrides = {"v20_rsi": {"max": 0.50}}  # default is 0.25, +100%
    capped = _apply_hard_cap(overrides)
    assert capped >= 1
    assert overrides["v20_rsi"]["max"] == round(0.25 * (1 + HARD_CAP_DEVIATION), 4)


def test_hard_cap_clamps_below_min():
    overrides = {"v20_rsi": {"max": 0.05}}  # default is 0.25, -80%
    capped = _apply_hard_cap(overrides)
    assert capped >= 1
    assert overrides["v20_rsi"]["max"] == round(0.25 * (1 - HARD_CAP_DEVIATION), 4)


def test_hard_cap_noop_within_bounds():
    overrides = {"v20_rsi": {"max": 0.28}}  # +12%, within 30%
    capped = _apply_hard_cap(overrides)
    assert capped == 0
    assert overrides["v20_rsi"]["max"] == 0.28


def test_hard_cap_skips_meta_keys():
    overrides = {"_global_relax": {"factor": 1.50}}
    capped = _apply_hard_cap(overrides)
    assert capped == 0


def test_hard_cap_skips_zero_default():
    overrides = {"v7_up_streak": {"max": 0.50}}
    # v7_up_streak not in CONDITION_DEFAULTS (it's a streak condition)
    capped = _apply_hard_cap(overrides)
    assert capped == 0


# ═══════════════════════════════════════════════════════════════════
# _apply_global_relax
# ═══════════════════════════════════════════════════════════════════

def test_global_relax_affects_only_present_conditions():
    overrides = {"v20_rsi": {"max": 0.25}}
    _apply_global_relax(overrides, "value", 1.10)
    # v20_rsi max direction is "up", so relax = *1.10
    assert overrides["v20_rsi"]["max"] == round(0.25 * 1.10, 4)


def test_global_relax_skips_other_side():
    overrides = {"g20_rsi": {"min": 0.60}}
    _apply_global_relax(overrides, "value", 1.10)
    # g20_rsi is growth side, should NOT be affected
    assert overrides["g20_rsi"]["min"] == 0.60


# ═══════════════════════════════════════════════════════════════════
# _default_override_for_side
# ═══════════════════════════════════════════════════════════════════

def test_default_override_tighten_value():
    result = _default_override_for_side("value", 1.10)
    # v20_rsi: default max=0.25, direction="up", tighten = ÷1.10
    assert result["v20_rsi"]["max"] == round(0.25 / 1.10, 4)


def test_default_override_relax_value():
    result = _default_override_for_side("value", 1.10, operation="relax")
    assert result["v20_rsi"]["max"] == round(0.25 * 1.10, 4)


def test_default_override_skips_missing_conditions():
    result = _default_override_for_side("value", 1.10)
    # Non-numeric conditions should not appear
    assert "v4_ma_align" not in result
    assert "v7_up_streak" not in result


# ═══════════════════════════════════════════════════════════════════
# regulate: 主入口集成
# ═══════════════════════════════════════════════════════════════════

def _make_style_diag(sentiment_label="normal", sentiment_score=50.0,
                     vg_label="balanced", sector_bias="neutral", top_groups=None):
    return {
        "sentiment": {"label": sentiment_label, "score": sentiment_score, "context": "broad"},
        "value_growth": {
            "label": vg_label,
            "value_strength": 0.50,
            "growth_strength": 0.50,
            "ratio": 1.0,
        },
        "sector_theme": {
            "sector_bias": sector_bias,
            "short_term": {"top_groups": top_groups or []},
        },
    }


def test_regulate_normal_no_divergence():
    result = regulate(_make_style_diag())
    assert "_meta" in result
    # Normal, balanced, neutral → no overrides except _meta
    condition_keys = [k for k in result if not k.startswith("_")]
    assert len(condition_keys) == 0


def test_regulate_ice_only():
    """score=10 → ice_strength=0.8 → 连续插值，_intentional 豁免硬上限"""
    result = regulate(_make_style_diag(sentiment_label="ice", sentiment_score=10.0))
    assert "v20_rsi" in result
    # default=0.25, target=0.10, strength=0.8 → 0.13，_intentional 豁免硬上限
    assert result["v20_rsi"]["max"] == 0.13


def test_regulate_ice_with_divergence_triggers_relax():
    """情绪 ice + 行业背离 growth → 全局放宽叠加在情绪覆盖上。"""
    result = regulate(_make_style_diag(
        sentiment_label="ice",
        sentiment_score=10.0,  # ice_strength=0.8
        vg_label="growth_leading",
        sector_bias="value",
    ))
    assert "_global_relax" in result
    # v20_rsi 应该在 ice 收紧后又被全局放宽
    assert "v20_rsi" in result


def test_regulate_polarization_value():
    """价值极化 → 价值侧放宽，成长侧收紧。
    ret1=5.0, ret2=1.0: abs_gap=4.0≥2.0, ratio=5.0≥1.5, abs(ret1)=5.0≥1.0 → 极化。"""
    result = regulate(_make_style_diag(
        vg_label="value_leading",
        sector_bias="value",
        top_groups=[
            {"bias": "value", "avg_ret_5d": 5.0},
            {"bias": "neutral", "avg_ret_5d": 1.0},
        ],
    ))
    assert "_polarization" in result
    assert result["_polarization"]["direction"] == "value"


def test_regulate_polarization_not_triggered_when_magnitude_low():
    """ret1 绝对值 < 1.0 → 不触发极化（缺乏实际意义）。"""
    result = regulate(_make_style_diag(
        vg_label="value_leading",
        sector_bias="value",
        top_groups=[
            {"bias": "value", "avg_ret_5d": 0.5},
            {"bias": "growth", "avg_ret_5d": -0.5},
        ],
    ))
    assert "_polarization" not in result


def test_regulate_polarization_close_gap_no_polarization():
    """abs_gap=1.5 < 2.0 → 不极化。"""
    result = regulate(_make_style_diag(
        vg_label="value_leading",
        sector_bias="value",
        top_groups=[
            {"bias": "value", "avg_ret_5d": 3.0},
            {"bias": "growth", "avg_ret_5d": 1.5},
        ],
    ))
    assert "_polarization" not in result


def test_regulate_empty_style_diag():
    result = regulate({})
    assert "_meta" in result
    # No inputs → no overrides
    condition_keys = [k for k in result if not k.startswith("_")]
    assert len(condition_keys) == 0


def test_regulate_capping_prevents_excessive_deviation():
    """三层复合：非 _intentional 条件不应超 30%；_intentional 条件可豁免。"""
    result = regulate({
        "sentiment": {"label": "ice", "score": 10.0},
        "value_growth": {
            "label": "growth_leading",
            "value_strength": 0.30,
            "growth_strength": 0.70,
        },
        "sector_theme": {
            "sector_bias": "value",
            "short_term": {
                "top_groups": [
                    {"bias": "value", "avg_ret_5d": 5.0},
                    {"bias": "growth", "avg_ret_5d": 1.0},
                ],
            },
        },
    })
    for cid, vals in result.items():
        if cid.startswith("_"):
            continue
        # _intentional 条件（情绪覆写）豁免硬上限，跳过验证
        if vals.get("_intentional"):
            continue
        defaults = CONDITION_DEFAULTS.get(cid, {})
        for key, adjusted in vals.items():
            if key.startswith("_"):
                continue
            if key not in defaults:
                continue
            default_val, _dir = defaults[key]
            if default_val == 0:
                continue
            deviation = abs(adjusted - default_val) / abs(default_val)
            assert deviation <= HARD_CAP_DEVIATION + 1e-9, (
                f"{cid}.{key}: deviation {deviation:.2%} exceeds {HARD_CAP_DEVIATION:.0%}"
            )
