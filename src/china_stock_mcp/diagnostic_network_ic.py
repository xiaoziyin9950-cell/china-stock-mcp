#!/usr/bin/env python
"""价值/成长网 Rank IC 验证 —— 不依赖回测的因子有效性检验。

用一条 SQL 回答："价值网和成长网的得分是否对未来收益有预测力？"

方法：
  - 对指定交易日截面，计算 value_score/growth_score
  - 查询 forward 5/10/20 日收益
  - 计算横截面 Rank IC（Spearman 秩相关系数）
  - 跨越多个采样日，输出 IC 序列和 ICIR

不是回测——没有模拟交易、不考虑滑点费率、不计算持仓。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import _queries


def _rank_ic(scores: pd.Series, fwd_rets: pd.Series) -> float:
    """计算横截面 Rank IC（Spearman 秩相关，无 scipy 依赖）。"""
    valid = scores.notna() & fwd_rets.notna()
    if valid.sum() < 30:
        return 0.0
    s_rank = scores[valid].rank()
    r_rank = fwd_rets[valid].rank()
    return s_rank.corr(r_rank, method="pearson")


def run(conn, trade_date: str, sample_n: int = 20,
        interval: int = 5,
        forward_days: tuple[int, ...] = (5, 10, 20)) -> dict:
    """运行双网 IC 验证。

    Args:
        conn: DuckDB 连接（需可写，用于 binary_scorer）
        trade_date: 最新采样日
        sample_n: 采样日数量
        interval: 采样间隔（交易日）
        forward_days: 前向收益周期，默认 (5, 10, 20)

    Returns:
        {"value_ic": {...}, "growth_ic": {...}, "summary": str}
    """
    from .data_access import validate_trade_date
    from .binary_scorer import score

    validate_trade_date(trade_date)
    for h in forward_days:
        if h not in (5, 10, 20):
            raise ValueError(f"forward_days 必须为 (5, 10, 20) 子集，收到: {h}")

    horizons = list(forward_days)
    max_horizon = max(horizons)

    # 获取采样日列表
    calendar = _queries.fetch_kline_trade_dates(conn, trade_date)

    if calendar.empty:
        return {"error": "无交易日数据"}

    dates = sorted(calendar["trade_date"].values, reverse=True)
    sampled = []
    for i, d in enumerate(dates):
        if i < max_horizon:
            continue
        if (i - max_horizon) % interval == 0:
            sampled.append(str(d)[:10])
        if len(sampled) >= sample_n:
            break

    value_ics = {h: [] for h in horizons}
    growth_ics = {h: [] for h in horizons}
    valid_dates = []
    failed_dates: list[dict] = []

    for d in sampled:
        try:
            result = score(conn, d)
            bases = result["condition_hits"]
            if not bases:
                continue

            # 提取得分序列（Series 按 scorer 内部顺序，即 stock_code 字母序）
            value_score = None
            growth_score = None
            for key in bases:
                if key.startswith("v") and isinstance(bases[key], pd.Series):
                    if value_score is None:
                        value_score = bases[key].astype(int)
                    else:
                        value_score = value_score + bases[key].astype(int)
                elif key.startswith("g") and isinstance(bases[key], pd.Series):
                    if growth_score is None:
                        growth_score = bases[key].astype(int)
                    else:
                        growth_score = growth_score + bases[key].astype(int)

            if value_score is None or growth_score is None:
                continue

            # 股票代码由 scorer 统一过滤后返回（amount + ST），顺序与 condition_hits 对齐
            stock_codes = result.get("stock_codes")
            if stock_codes is None or len(stock_codes) != len(value_score):
                continue

            scores_df = pd.DataFrame({
                "stock_code": stock_codes,
                "value_score": value_score.values,
                "growth_score": growth_score.values,
            })

            for h in horizons:
                fwd = _queries.fetch_forward_return(conn, d, h)
                if fwd.empty:
                    continue

                # 将得分与 forward return 对齐
                merged = scores_df.merge(fwd, on="stock_code", how="inner")

                if len(merged) < 100:
                    continue

                vic = _rank_ic(merged["value_score"], merged["fwd_ret"])
                gic = _rank_ic(merged["growth_score"], merged["fwd_ret"])
                value_ics[h].append(vic)
                growth_ics[h].append(gic)

            valid_dates.append(d)

        except Exception as e:
            failed_dates.append({"date": d, "error": str(e)})

    if not valid_dates:
        return {"error": "无有效采样日", "failed_dates": failed_dates}

    # ── 汇总统计 ──
    def _stats(ic_list: list) -> dict:
        if not ic_list:
            return {"mean_ic": 0, "std_ic": 0, "icir": 0, "positive_ratio": 0, "n": 0, "ic_series": []}
        arr = np.array(ic_list)
        mean = float(np.mean(arr))
        std = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
        icir = mean / std if std > 0 else 0.0
        positive_ratio = float((arr > 0).sum() / len(arr))
        return {
            "mean_ic": round(mean, 4),
            "std_ic": round(std, 4),
            "icir": round(icir, 4),
            "positive_ratio": round(positive_ratio, 4),
            "n": len(arr),
            "ic_series": [round(float(x), 4) for x in arr],
        }

    value_result = {f"{h}d": _stats(value_ics[h]) for h in horizons}
    growth_result = {f"{h}d": _stats(growth_ics[h]) for h in horizons}

    # ── 人类可读总结 ──
    lines = [f"双网 IC 验证 ({len(valid_dates)} 个采样日, {sampled[0]} ~ {sampled[-1]})"]
    lines.append("")
    lines.append("价值网:")
    for h in horizons:
        s = value_result[f"{h}d"]
        quality = "强" if abs(s["icir"]) > 0.5 else ("中" if abs(s["icir"]) > 0.2 else "弱")
        pos_str = f", 正IC比例={s['positive_ratio']:.0%}" if s.get("positive_ratio") else ""
        lines.append(f"  {h}d: mean_IC={s['mean_ic']:.4f}, ICIR={s['icir']:.2f} ({quality}){pos_str}")
    lines.append("成长网:")
    for h in horizons:
        s = growth_result[f"{h}d"]
        quality = "强" if abs(s["icir"]) > 0.5 else ("中" if abs(s["icir"]) > 0.2 else "弱")
        pos_str = f", 正IC比例={s['positive_ratio']:.0%}" if s.get("positive_ratio") else ""
        lines.append(f"  {h}d: mean_IC={s['mean_ic']:.4f}, ICIR={s['icir']:.2f} ({quality}){pos_str}")

    return {
        "valid_dates": valid_dates,
        "failed_dates": failed_dates,
        "value_ic": value_result,
        "growth_ic": growth_result,
        "summary": "\n".join(lines),
    }
