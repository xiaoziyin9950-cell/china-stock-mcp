#!/usr/bin/env python
"""阈值漂移自检模块 —— 策略的"免疫系统"。

每运行日对比各条件命中率与基线，输出漂移报告。

核心原则：
  - 只报告，不自动修改阈值
  - 基线首次建立，后续滑动窗口跟踪
  - 告警分为"过松"(条件正在失效)和"过紧"(条件过于严苛)

基线来源：
  - 已验证条件：使用 DuckDB 验证时的命中率作为初始基线
  - 其余条件：首次运行时记录为基线
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

import pandas as pd


# ── 全量条件基线命中率（2026-06-01 5日 normal 采样中位数校准）──
# 采样日: 2026-05-28, 2026-05-19, 2026-05-11, 2026-04-30, 2026-04-22
# 方法: binary_scorer.score() 在 amount≥5000万 + 无ST 股票池上运行
VERIFIED_BASELINES = {
    # 价值侧
    "v1_high120": 0.3105,
    "v3_ma20_dev": 0.2200,
    "v4_ma_align": 0.2579,
    "v7_up_streak": 0.4382,
    "v8_vol_ratio": 0.0961,
    "v12_vol_price_div": 0.0012,
    "v13_mfi_div": 0.0083,
    "v14_atr_low": 0.1798,
    "v15_boll_lower": 0.1154,
    "v20_rsi": 0.1352,
    "v22_willr": 0.2010,
    "v23_days_since_high": 0.3561,
    # 成长侧
    "g1_high120": 0.1381,
    "g2_low20": 0.6320,
    "g3_ma20_dev": 0.3488,
    "g4_ma_align": 0.1934,
    "g5_ma20_slope": 0.2661,
    "g6_new_high": 0.2050,
    "g7_up_streak": 0.2912,
    "g8_vol_ratio": 0.1836,
    "g9_vol_streak": 0.0640,
    "g10_obv_lead": 0.1325,
    "g11_vol_price_sync": 0.0527,
    "g15_boll_mid": 0.6096,
    "g16_cci": 0.2032,
    "g17_ma_cross": 0.0980,
    "g18_macd_golden": 0.0153,
    "g20_rsi": 0.3949,
    "g23_days_since_high": 0.1628,
}

# ── 统计过程控制 (SPC) 参数 ──
SPC_SIGMA_LIMIT = 3.0          # 3σ 控制限（覆盖 99.7% 正常波动）
SPC_WARMING_MIN_N = 5          # 最少 5 个样本点才开始计算 σ
SPC_FULL_ACTIVATION_N = 20     # 20 个样本点后全功能激活
SPC_MIN_HIT_RATE = 0.02        # 基线命中率低于 2% 的条件标记为低信号，SPC 置信度下降

# ── 历史窗口长度 ──
MAX_HISTORY_LEN = 20


def _compute_hit_rates(condition_hits: dict, universe_count: int) -> dict:
    """计算各条件命中率。

    Args:
        condition_hits: {condition_id: pd.Series[bool]}
        universe_count: 总股票数

    Returns:
        {condition_id: float}
    """
    rates = {}
    for cid, hits in condition_hits.items():
        if isinstance(hits, pd.Series):
            rates[cid] = float(hits.sum() / len(hits)) if len(hits) > 0 else 0.0
        elif isinstance(hits, (int, float)):
            rates[cid] = float(hits)
        else:
            rates[cid] = 0.0
    return rates


def _compute_rolling_stats(history: list, cid: str, max_window: int = MAX_HISTORY_LEN) -> dict:
    """从历史快照中提取某条件的滚动均值和标准差。

    Args:
        history: 基线中的历史快照列表
        cid: 条件 ID
        max_window: 最大窗口长度

    Returns:
        {"mean": float | None, "std": float | None, "n": int}
    """
    rates = []
    for snap in history[-max_window:]:
        cond = snap.get("conditions", {}).get(cid, {})
        rate = cond.get("hit_rate")
        if rate is not None:
            rates.append(rate)

    n = len(rates)
    if n < 2:
        return {"mean": sum(rates) / n if n == 1 else None, "std": None, "n": n}

    mean = sum(rates) / n
    std = (sum((r - mean) ** 2 for r in rates) / (n - 1)) ** 0.5
    if std == 0:
        std = 0.001  # 防止除零
    return {"mean": mean, "std": std, "n": n}


def _diagnose_condition(cid: str, hit_rate: float, rolling_stats: dict,
                       verified_baseline: float | None = None,
                       universe_count: int = 100) -> dict:
    """诊断单个条件的漂移状态（3σ SPC 控制限）。

    双锚点联合判定：
      - rolling_sigma: 对滚动 20 日均值的偏离，检测短期异常（主信号）
      - static_sigma: 对 VERIFIED_BASELINES 的偏离，检测长期体制漂移（辅助信号）
        使用二项分布标准误 + SE floor（≥0.03），防止大 universe 下 trivial 触发。
        静态独发降级为 watch，不与滚动信号叠加。
    """
    n = rolling_stats.get("n", 0)
    result = {
        "hit_rate": round(hit_rate, 4),
        "baseline_mean": round(rolling_stats["mean"], 4) if rolling_stats.get("mean") is not None else None,
        "baseline_std": round(rolling_stats["std"], 4) if rolling_stats.get("std") is not None else None,
        "sigma": None,
        "static_baseline": verified_baseline,
        "sigma_static": None,
        "status": "ok",
        "activation": "full" if n >= SPC_FULL_ACTIVATION_N else f"warming_{n}",
    }

    mean = rolling_stats.get("mean")
    std = rolling_stats.get("std")

    # 低命中率条件标记：正态近似假设弱，SPC 置信度下降
    if mean is not None and mean < SPC_MIN_HIT_RATE:
        result["low_signal"] = True

    # ── 静态基线：SE floor ≥ 0.03，独立计算不直接写入 status ──
    static_status = None
    if verified_baseline is not None:
        n_eff = max(universe_count, 1)
        p0 = verified_baseline
        raw_se = (p0 * (1 - p0) / n_eff) ** 0.5
        static_se = max(raw_se, 0.03)
        static_sigma = (hit_rate - p0) / static_se
        result["sigma_static"] = round(static_sigma, 2)
        if abs(static_sigma) > SPC_SIGMA_LIMIT:
            if static_sigma > SPC_SIGMA_LIMIT:
                static_status = "drift_loose"
            else:
                static_status = "drift_tight"

    # ── 滚动窗口：检测短期异常 ──
    rolling_status = None
    if mean is not None and std is not None and std > 0:
        sigma = (hit_rate - mean) / std
        result["sigma"] = round(sigma, 2)

        if n >= SPC_WARMING_MIN_N:
            if n >= SPC_FULL_ACTIVATION_N:
                if sigma > SPC_SIGMA_LIMIT:
                    rolling_status = "drift_loose"
                elif sigma < -SPC_SIGMA_LIMIT:
                    rolling_status = "drift_tight"
            else:
                if abs(sigma) > SPC_SIGMA_LIMIT:
                    rolling_status = "watch"

    # ── 双锚点联合判定 ──
    # 滚动漂移 = 主信号，直接采用
    if rolling_status in ("drift_loose", "drift_tight"):
        result["status"] = rolling_status
    elif rolling_status == "watch":
        result["status"] = "watch"
    elif static_status in ("drift_loose", "drift_tight"):
        # 静态独发降级为 watch，防止大 universe 下二项分布 SE 过敏
        result["status"] = "watch"
        result["static_only"] = True

    return result


def _build_warnings(conditions: dict) -> list[str]:
    """从条件诊断结果生成人类可读告警。"""
    warnings = []
    for cid, diag in conditions.items():
        status = diag["status"]
        sigma = diag.get("sigma")
        sigma_static = diag.get("sigma_static")
        sigma_str = f" ({sigma:.1f}σ)" if sigma is not None else ""
        activation = diag.get("activation", "full")
        static_bl = diag.get("static_baseline")
        low_signal = " [低信号,SPC置信度不足]" if diag.get("low_signal") else ""
        if status == "drift_loose":
            detail = f"滚动{sigma_str}"
            if sigma_static is not None and abs(sigma_static) > SPC_SIGMA_LIMIT:
                detail += f", 静态基线={static_bl:.1%} ({sigma_static:.1f}σ)"
            warnings.append(
                f"[过松] {cid}: 命中率 {diag['hit_rate']:.1%}, "
                f"基线均值 {diag['baseline_mean']:.1%}{sigma_str}, "
                f"激活状态={activation} — 条件正在失效，阈值可能需收紧. {detail}{low_signal}"
            )
        elif status == "drift_tight":
            detail = f"滚动{sigma_str}"
            if sigma_static is not None and abs(sigma_static) > SPC_SIGMA_LIMIT:
                detail += f", 静态基线={static_bl:.1%} ({sigma_static:.1f}σ)"
            warnings.append(
                f"[过紧] {cid}: 命中率 {diag['hit_rate']:.1%}, "
                f"基线均值 {diag['baseline_mean']:.1%}{sigma_str}, "
                f"激活状态={activation} — 条件过于严苛，阈值可能需放宽. {detail}{low_signal}"
            )
        elif status == "watch":
            static_note = " [静态基线独发]" if diag.get("static_only") else ""
            warnings.append(
                f"[预警] {cid}: 命中率 {diag['hit_rate']:.1%}{sigma_str}, "
                f"激活状态={activation} — 异常但窗口不足，继续观察{static_note}{low_signal}"
            )
    return warnings


def _overall_status(conditions: dict) -> str:
    """综合判断整体健康度。"""
    drift_count = sum(1 for d in conditions.values() if d["status"] in ("drift_loose", "drift_tight"))
    watch_count = sum(1 for d in conditions.values() if d["status"] == "watch")
    total = len(conditions)

    if total == 0:
        return "cold_start"

    warming_count = sum(1 for d in conditions.values() if d.get("activation", "full") != "full")

    if warming_count == total:
        return "cold_start"
    elif warming_count > total * 0.5:
        drift_ratio = drift_count / total
        if drift_ratio > 0.15:
            return "watch"
        return "healthy"

    drift_ratio = drift_count / total

    if drift_ratio > 0.30:
        return "action_required"
    elif drift_ratio > 0.15 or watch_count > total * 0.20:
        return "watch"
    return "healthy"


def _baseline_path(project_root: str) -> str:
    return os.path.join(project_root, "data", "threshold_baseline.json")


def load_baseline(filepath: str) -> dict | None:
    """加载基线文件。损坏或不可读时返回 None。"""
    if not os.path.exists(filepath):
        return None
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def save_baseline(baseline: dict, filepath: str) -> None:
    """保存基线文件（原子写入：先写临时文件再 rename，防止写一半/并发覆盖）。"""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    tmp = filepath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(baseline, f, indent=2, ensure_ascii=False, default=str)
    os.replace(tmp, filepath)


def update_history(history: list, snapshot: dict, max_len: int = MAX_HISTORY_LEN) -> list:
    """追加快照到历史窗口，维持最大长度。相同 trade_date 替换而非重复。"""
    trade_date = snapshot.get("trade_date")
    for i, existing in enumerate(history):
        if existing.get("trade_date") == trade_date:
            history[i] = snapshot
            return history
    history.append(snapshot)
    if len(history) > max_len:
        history = history[-max_len:]
    return history


# ═══════════════════════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════════════════════

def monitor(condition_hits: dict,
            trade_date: str,
            universe_count: int,
            baseline: dict | None = None) -> dict:
    """运行阈值漂移自检（3σ SPC 控制限）。

    Args:
        condition_hits: {condition_id: pd.Series[bool]} — binary_scorer 标注结果
        trade_date: 当前交易日
        universe_count: 股票总数
        baseline: 历史基线数据（首次运行时为 None，含 history 列表）

    Returns:
        {"conditions": {...},
         "warnings": [...],
         "overall_status": "healthy" | "watch" | "action_required",
         "trade_date": str,
         "universe_count": int}
    """
    hit_rates = _compute_hit_rates(condition_hits, universe_count)

    # 从历史快照中提取滚动统计
    history = baseline.get("history", []) if baseline else []

    # 诊断每个条件（双锚点：滚动窗口 + 静态基线）
    conditions = {}
    for cid, rate in sorted(hit_rates.items()):
        rolling = _compute_rolling_stats(history, cid)
        verified = VERIFIED_BASELINES.get(cid)
        conditions[cid] = _diagnose_condition(cid, rate, rolling, verified, universe_count)

    warnings = _build_warnings(conditions)
    status = _overall_status(conditions)

    return {
        "trade_date": trade_date,
        "universe_count": universe_count,
        "conditions": conditions,
        "warnings": warnings,
        "overall_status": status,
    }


def build_snapshot(monitor_result: dict, trade_date: str) -> dict:
    """从 monitor 结果构建历史快照 dict（纯计算，无 I/O）。"""
    return {
        "trade_date": trade_date,
        "recorded_at": str(date.today()),
        "overall_status": monitor_result["overall_status"],
        "conditions": {
            cid: {"hit_rate": d["hit_rate"], "status": d["status"]}
            for cid, d in monitor_result["conditions"].items()
            if d["hit_rate"] is not None
        },
    }


def build_and_save_snapshot(monitor_result: dict, baseline: dict | None,
                            trade_date: str, project_root: str) -> dict:
    """构建历史快照并持久化。

    将本次监测结果追加到基线历史中，保存到文件。
    返回更新后的基线 dict。
    """
    filepath = _baseline_path(project_root)

    if baseline is None:
        baseline = {
            "created_at": str(date.today()),
            "history": [],
        }

    snapshot = build_snapshot(monitor_result, trade_date)
    history = baseline.get("history", [])
    history = update_history(history, snapshot)

    # 一次性清理修复前累积的重复（按 trade_date 去重，保留最新）
    seen = {}
    deduped = []
    for h in reversed(history):
        td = h.get("trade_date")
        if td not in seen:
            seen[td] = True
            deduped.append(h)
    deduped.reverse()
    history = deduped

    baseline["history"] = history
    baseline["last_trade_date"] = trade_date

    save_baseline(baseline, filepath)
    return baseline
