#!/usr/bin/env python
"""市场引擎 —— 完整框架入口。

串联风格检测 → 阈值调节 → 二元评分 → 阈值自检，一站式输出。

数据流:
  index_style_detector.detect() → style_diag
    → threshold_regulator.regulate(style_diag) → overrides
    → binary_scorer.score(..., threshold_overrides=overrides) → 双榜 + hits
    → threshold_monitor.monitor(hits, ...) → drift_report
    → 组装输出
"""

from __future__ import annotations

import os
from typing import Any

import duckdb
import pandas as pd

from .data_access import get_project_root
from .index_style_detector import detect
from .threshold_regulator import regulate
from .binary_scorer import score
from .threshold_monitor import monitor, build_and_save_snapshot, load_baseline


def run(conn: duckdb.DuckDBPyConnection,
        trade_date: str, *,
        min_amount: float = 5000,
        top_n: int = 30,
        filter_st: bool = True,
        enable_regulation: bool = True,
        enable_monitor: bool = True,
        project_root: str | None = None) -> dict:
    """完整框架入口。

    Args:
        conn: DuckDB 连接
        trade_date: 交易日 (YYYY-MM-DD)
        min_amount: 最低日成交额（万元）
        top_n: 每榜返回前 N 只
        filter_st: 是否排除 ST
        enable_regulation: 是否启用阈值调节
        enable_monitor: 是否启用阈值漂移自检
        project_root: 项目根目录（baseline 文件存储位置）

    Returns:
        {"style_diagnosis": {...},
         "threshold_overrides": {...} | None,
         "threshold_monitor": {...} | None,
         "scorer_meta": {...},
         "value_rank": DataFrame (top_n),
         "growth_rank": DataFrame (top_n)}
    """
    if project_root is None:
        project_root = get_project_root()

    errors: list[dict] = []
    output: dict[str, Any] = {}

    # ── 第1步：风格检测 ──
    try:
        style_diag = detect(trade_date, conn)
        output["style_diagnosis"] = style_diag
    except Exception as e:
        errors.append({"step": "style_detection", "error": str(e)})
        output["style_diagnosis"] = {"dominant_style": "error", "error": str(e)}
        output["errors"] = errors
        return output

    # ── 第2步：阈值调节 ──
    overrides = None
    if enable_regulation:
        try:
            overrides = regulate(style_diag)
            if overrides:
                overrides.pop("_meta", None)
            output["threshold_overrides"] = overrides
        except Exception as e:
            errors.append({"step": "threshold_regulation", "error": str(e)})
            overrides = None
            output["threshold_overrides"] = None

    # ── 第3步：二元评分 ──
    try:
        result = score(
            conn, trade_date,
            min_amount=min_amount,
            top_n=top_n,
            filter_st=filter_st,
            threshold_overrides=overrides,
        )
        output["scorer_meta"] = result["meta"]
        output["value_rank"] = result["value_rank"]
        output["growth_rank"] = result["growth_rank"]
    except Exception as e:
        errors.append({"step": "scoring", "error": str(e)})
        output["scorer_meta"] = {"trade_date": trade_date, "error": str(e)}
        output["value_rank"] = None
        output["growth_rank"] = None
        output["errors"] = errors
        return output

    # ── 第4步：阈值自检 ──
    monitor_result = None
    if enable_monitor and result.get("condition_hits"):
        try:
            baseline = load_baseline(
                os.path.join(project_root, "data", "threshold_baseline.json")
            )
            monitor_result = monitor(
                condition_hits=result["condition_hits"],
                trade_date=trade_date,
                universe_count=result["meta"]["total_stocks"],
                baseline=baseline,
            )
            output["threshold_monitor"] = monitor_result

            build_and_save_snapshot(
                monitor_result=monitor_result,
                baseline=baseline,
                trade_date=trade_date,
                project_root=project_root,
            )
        except Exception as e:
            errors.append({"step": "monitor", "error": str(e)})
            output["threshold_monitor"] = None
    else:
        output["threshold_monitor"] = None

    if errors:
        output["errors"] = errors

    # ── 结构性撕裂检测 ──
    try:
        output["structural_polarization"] = _detect_structural_polarization(output)
    except Exception:
        output["structural_polarization"] = None

    return output


def _detect_structural_polarization(output: dict) -> dict | None:
    """检测风格诊断与评分产出之间的结构性矛盾。

    当情绪栏判定冰点但成长网产出高分，或情绪栏判定过热但价值网
    产出高分时，说明市场存在结构性撕裂（不同板块处于相反状态），
    而非全面恐慌/狂热。

    Returns:
        None 若无不一致，否则 {"type": "ice_with_strong_growth"|"fever_with_deep_value",
        "sentiment_label": str, "growth_top_score": int, "value_top_score": int,
        "description": str}
    """
    diag = output.get("style_diagnosis", {})
    meta = output.get("scorer_meta", {})

    if meta.get("error"):
        return None

    sentiment_label = diag.get("sentiment", {}).get("label", "normal")
    growth_top = meta.get("growth_top_score", 0)
    value_top = meta.get("value_top_score", 0)
    growth_avg = meta.get("growth_avg_score", 0)
    value_avg = meta.get("value_avg_score", 0)

    # 冰点 + 成长高分 → 结构性撕裂（科技强、传统弱）
    if sentiment_label == "ice" and growth_top >= 11:
        return {
            "type": "ice_with_strong_growth",
            "sentiment_label": "ice",
            "growth_top_score": growth_top,
            "value_top_score": value_top,
            "growth_avg_score": growth_avg,
            "value_avg_score": value_avg,
            "description": (
                "情绪栏判定为冰点，但成长网产出高分 "
                f"(TOP {growth_top}/17)，市场可能存在结构性撕裂——"
                "多数股票弱势，但少数成长股技术形态强劲。"
                "此非全面恐慌，而是资金从传统板块向科技板块迁移所致。"
            ),
        }

    # 过热 + 价值极高分 → 反向撕裂（过热市场价值异常强劲）
    if sentiment_label == "fever" and value_top >= 11:
        return {
            "type": "fever_with_deep_value",
            "sentiment_label": "fever",
            "growth_top_score": growth_top,
            "value_top_score": value_top,
            "growth_avg_score": growth_avg,
            "value_avg_score": value_avg,
            "description": (
                "情绪栏判定为过热，但价值网产出高分 "
                f"(TOP {value_top}/12)，市场可能存在结构性撕裂——"
                "多数股票强势，但仍有深度价值机会。"
            ),
        }

    return None


def run_summary(output: dict) -> str:
    """生成人类可读的运行摘要。

    依赖 output 中的以下键名（由 run() 组装）:
      style_diagnosis: {"dominant_style", "value_growth", "size", "sentiment", "sector_theme"}
        value_growth: {"label", "value_strength", "growth_strength", "ratio"}
        size:          {"label", "large_ret_5d", "small_ret_5d"}
        sentiment:     {"label", "up_ratio", "amount_pct_rank"}
        sector_theme:  {"sector_bias"}
      scorer_meta:     {"trade_date", "total_stocks", "value_avg_score", "growth_avg_score",
                        "value_top_score", "growth_top_score"}
      threshold_overrides: 可选，含 "_global_relax", "_polarization" 等
      threshold_monitor:   可选，含 "overall_status", "warnings"
    """
    diag = output["style_diagnosis"]
    meta = output["scorer_meta"]
    monitor = output.get("threshold_monitor")

    # 无数据兜底：binary_scorer 返回错误 meta 时提前退出
    if meta.get("error"):
        return f"  市场引擎运行摘要 — {meta.get('trade_date', '?')}\n  错误: {meta['error']}"

    lines = [
        "=" * 60,
        f"  市场引擎运行摘要 — {meta.get('trade_date', '?')}",
        "=" * 60,
    ]

    # ── 数据质量告警（醒目优先）──
    dq = diag.get("data_quality", {})
    stale_items = []
    for key, info in dq.items():
        if info.get("status") == "stale":
            label = {"market_breadth": "情绪栏(广度)", "style_group": "行业栏(风格组)"}.get(key, key)
            stale_items.append(f"    !! {label}: 请求 {info['requested']}, 最新仅到 {info.get('latest_available', '?')}")

    if stale_items:
        lines += [
            "",
            "[!! 数据质量告警 !!]",
            "  以下数据源落后于请求日期，相关栏位判断依据不足：",
        ] + stale_items + [
            "  请通知数据侧更新 derived.market_breadth_daily / derived.style_group_daily",
        ]

    lines += [
        "",
        "[风格诊断]",
        f"  主导风格: {diag['dominant_style']}",
        f"  风格栏: {diag['value_growth']['label']} "
        f"(V={diag['value_growth']['value_strength']:.3f} "
        f"G={diag['value_growth']['growth_strength']:.3f} "
        f"ratio={diag['value_growth']['ratio']:.3f})",
        f"  规模: {diag['size']['label']} "
        f"(large={diag['size']['large_ret_5d']:.2f}% "
        f"small={diag['size']['small_ret_5d']:.2f}%)",
        f"  情绪: {diag['sentiment']['label']}"
        f"{' (结构性)' if diag['sentiment'].get('context', 'broad') != 'broad' else ''}"
        f" (up={diag['sentiment']['up_ratio']:.1%} "
        f"amount_pct={diag['sentiment']['amount_pct_rank']:.1f})",
    ]

    # 行业级情绪分解
    sp_diag = diag['sentiment'].get('structural_polarization', {})
    if sp_diag.get('label') not in (None, 'normal') and 'value_ret_5d' in sp_diag:
        lines.append(
            f"  板块分解: 价值板块 {sp_diag['value_ret_5d']:+.1f}% | "
            f"成长板块 {sp_diag['growth_ret_5d']:+.1f}% "
            f"(gap={sp_diag['gap']:+.1f}pp)"
        )
        if sp_diag.get('description'):
            lines.append(f"  !! {sp_diag['description']}")

    lines += [
        f"  行业偏向: {diag['sector_theme']['sector_bias']}",
        "",
        "[阈值调节]",
    ]

    if output.get("threshold_overrides"):
        ov = output["threshold_overrides"]
        if "_global_relax" in ov:
            lines.append(f"  全局放宽: {ov['_global_relax']['factor']:.0%} "
                         f"({ov['_global_relax']['reason']})")
        if "_polarization" in ov:
            lines.append(f"  风格极化: {ov['_polarization']['direction']} "
                         f"({ov['_polarization']['factor']:.0%})")
        count = sum(1 for k in ov if not k.startswith("_"))
        lines.append(f"  覆盖条件数: {count}")
    else:
        lines.append("  无调节 (使用默认阈值)")

    lines += [
        "",
        "[评分结果]",
        f"  全市场: {meta.get('total_stocks', '?')} 只",
        f"  价值榜 avg={meta.get('value_avg_score', 0):.2f}/12 "
        f"top={meta.get('value_top_score', '?')}",
        f"  成长榜 avg={meta.get('growth_avg_score', 0):.2f}/17 "
        f"top={meta.get('growth_top_score', '?')}",
    ]

    # ── 结构性撕裂告警 ──
    sp = output.get("structural_polarization")
    if sp:
        lines += [
            "",
            "[!! 结构性撕裂告警 !!]",
            f"  {sp['description']}",
        ]

    lines += [
        "",
        "[阈值自检]",
    ]

    if monitor:
        lines.append(f"  状态: {monitor['overall_status']}")
        for w in monitor.get("warnings", []):
            lines.append(f"  {w}")
        if not monitor.get("warnings"):
            lines.append("  无漂移告警")
    else:
        lines.append("  未启用")

    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)
