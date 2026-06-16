"""管线 dict 契约集成测试。

验证 run_summary() 对上游各层产出的键名依赖不会静默断裂。
所有测试用构造的假 dict，不需要数据库。
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from china_stock_mcp.market_engine import run_summary


def _make_full_output(style_overrides=None, monitor_overrides=None):
    """构造 run() 产出的完整 output dict。"""
    style_diag = {
        "dominant_style": "value",
        "value_growth": {
            "label": "value_leading",
            "value_strength": 0.7234,
            "growth_strength": 0.5123,
            "ratio": 1.4123,
            "short_term": {"label": "value_leading"},
            "medium_term": {"label": "value_leading"},
        },
        "size": {
            "label": "small_leading",
            "large_ret_5d": 1.23,
            "small_ret_5d": 3.45,
        },
        "sentiment": {
            "label": "normal",
            "score": 50.0,
            "up_ratio": 0.55,
            "amount_pct_rank": 0.60,
        },
        "sector_theme": {
            "sector_bias": "value",
            "top3": ["defensive_yield", "cyclical_resource", "consumption_healthcare"],
        },
    }

    scorer_meta = {
        "trade_date": "2026-06-03",
        "total_stocks": 4500,
        "value_avg_score": 3.21,
        "growth_avg_score": 5.67,
        "value_top_score": 11,
        "growth_top_score": 15,
    }

    return {
        "style_diagnosis": style_diag,
        "threshold_overrides": style_overrides,
        "scorer_meta": scorer_meta,
        "value_rank": [],
        "growth_rank": [],
        "threshold_monitor": monitor_overrides,
    }


def test_run_summary_baseline():
    """最简路径：无调节、无监控。"""
    output = _make_full_output()
    result = run_summary(output)
    assert "市场引擎运行摘要" in result
    assert "value" in result
    assert "4500 只" in result


def test_run_summary_with_regulation():
    """有阈值调节时，摘要包含调节信息。"""
    overrides = {
        "_global_relax": {"factor": 1.10, "reason": "style_sector_divergence"},
        "_polarization": {"direction": "growth_leaning", "factor": 0.90},
        "v20_rsi": {"max": 0.30},
    }
    output = _make_full_output(style_overrides=overrides)
    result = run_summary(output)
    assert "全局放宽" in result
    assert "10%" in result
    assert "覆盖条件数" in result


def test_run_summary_with_monitor_warnings():
    """有监控告警时，摘要包含告警信息。"""
    monitor = {
        "overall_status": "watch",
        "warnings": ["[过松] v20_rsi: 命中率 45.0%, 基线均值 30.0% (+2.5σ)"],
    }
    output = _make_full_output(monitor_overrides=monitor)
    result = run_summary(output)
    assert "watch" in result
    assert "过松" in result


def test_run_summary_no_monitor():
    """未启用监控时不报错。"""
    output = _make_full_output(monitor_overrides=None)
    result = run_summary(output)
    assert "未启用" in result


def test_run_summary_no_regulation():
    """无调节时显示默认阈值。"""
    output = _make_full_output(style_overrides=None)
    result = run_summary(output)
    assert "无调节" in result
