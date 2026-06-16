#!/usr/bin/env python
"""市场风格检测模块 —— 4 栏独立诊断。

基于指数日度数据 (external.index_style_daily) 和全市场广度数据
(derived.market_breadth_daily) 输出四栏独立判断：

  风格栏 — 市场在奖励价值还是成长（含短期/中期分维）
  规模栏 — 大盘、中盘还是小盘领先
  情绪栏 — 0-100 连续评分（label 仅展示，regulator 用 score 连续插值）
  行业栏 — 领涨风格组及其倾向（含短期/中期分维）

每栏独立诊断，互相印证。不做加权合成。
"""

from __future__ import annotations

import pandas as pd

from . import _queries


# ── 指数风格角色 ──────────────────────────────────────────────
# 数据库中 style_role 字段使用英文标签，这里做常量映射
价值指数 = "value_proxy"     # 含 value_proxy;defensive, value_proxy;dividend 等
成长指数 = "growth_proxy"    # 含 growth_proxy;momentum 等
大盘指数 = "large_cap"       # 含 large_cap;value_proxy, large_cap;growth_proxy 等
小盘指数 = "small_cap"       # 含 small_cap;growth_proxy 等
中盘指数 = "mid_cap"         # mid_cap 或 large_mid_cap，不含 large_cap 或 small_cap 前缀

# ── 风格组 → 价值/成长倾向 ──────────────────────────────────────
价值倾向板块 = {"defensive_yield", "cyclical_resource"}
成长倾向板块 = {"growth_tech", "new_energy", "defense_security"}
# consumption_healthcare, other → 中性

# 英文别名（供 _detect_sector_theme 使用）
VALUE_STYLE_GROUPS = 价值倾向板块
GROWTH_STYLE_GROUPS = 成长倾向板块

# ── 风格判定阈值 ─────────────────────────────────────────────────
价值主导阈值 = 1.15
成长主导阈值 = 0.85


def fetch_data(trade_date: str, conn) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """一次性拉取 detect 所需的全部数据（包内公共 API，诊断模块共享）。"""
    style_df = _queries.fetch_index_style(conn, trade_date)

    # 情绪栏：单日广度 + 252 日历史百分位，一次查询完成
    breadth_all = _queries.fetch_market_breadth_with_pct(conn, trade_date)

    breadth_row = breadth_all if not breadth_all.empty else pd.DataFrame()

    # 提取百分位快照供情绪栏使用
    sent_pct = {}
    if not breadth_all.empty:
        r = breadth_all.iloc[0]
        sent_pct = {
            "up_pct": float(r["up_pct"]),
            "ma20_pct": float(r["ma20_pct"]),
            "hl_pct": float(r["hl_pct"]),
        }

    style_group_df = _queries.fetch_style_group_daily(conn, trade_date)

    # ── 数据质量：标记各数据源新鲜度 ──
    data_quality = {}
    for table, df, label in [
        ("derived.market_breadth_daily", breadth_row, "market_breadth"),
        ("derived.style_group_daily", style_group_df, "style_group"),
    ]:
        if df.empty:
            latest_str = _queries.fetch_data_quality_check(conn, table, trade_date)
            data_quality[label] = {
                "status": "stale",
                "requested": trade_date,
                "latest_available": latest_str,
            }
        else:
            data_quality[label] = {"status": "ok"}

    return style_df, breadth_row, style_group_df, sent_pct, data_quality


# ═══════════════════════════════════════════════════════════════════
# 风格栏：价值 vs 成长
# ═══════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════
# 风格得分函数（模块级，供 diagnostic_weight_sensitivity 复用）
# ═══════════════════════════════════════════════════════════════════

def _short_score(row: pd.Series, ret5_pct: pd.Series) -> float:
    """短期得分：纯 ret_5d 截面百分位。"""
    i = row.name
    return float(ret5_pct.loc[i]) if i in ret5_pct.index else 0.5


def _medium_score(row: pd.Series, ret20_pct: pd.Series,
                  ret20_w: float = 0.55, ma60_w: float = 0.45) -> float:
    """中期得分：ret_20d 百分位 × ret20_w + above_ma60 × ma60_w。"""
    i = row.name
    r20 = float(ret20_pct.loc[i]) if i in ret20_pct.index else 0.5
    above_ma60 = 1.0 if row["above_ma60"] else 0.0
    return r20 * ret20_w + above_ma60 * ma60_w


def _composite_score(row: pd.Series, ret5_pct: pd.Series, ret20_pct: pd.Series,
                     ret5_w: float = 0.30, ret20_w: float = 0.40,
                     ma60_w: float = 0.30) -> float:
    """综合得分：ret_5d × ret5_w + ret_20d × ret20_w + above_ma60 × ma60_w。"""
    i = row.name
    r5 = float(ret5_pct.loc[i]) if i in ret5_pct.index else 0.5
    r20 = float(ret20_pct.loc[i]) if i in ret20_pct.index else 0.5
    above_ma60 = 1.0 if row["above_ma60"] else 0.0
    return r5 * ret5_w + r20 * ret20_w + above_ma60 * ma60_w


def _team_stats(df: pd.DataFrame, score_fn) -> tuple[float, list]:
    """计算一组指数的平均得分和明细。"""
    if df.empty:
        return 0.0, []
    df = df.copy()
    df["_score"] = df.apply(score_fn, axis=1)
    strength = float(df["_score"].mean())
    indices = [f"{r['index_code']}({r['_score']:.3f})" for _, r in df.iterrows()]
    return strength, indices


# ═══════════════════════════════════════════════════════════════════
# 风格栏：价值 vs 成长
# ═══════════════════════════════════════════════════════════════════

def _detect_value_growth(style_df: pd.DataFrame) -> dict:
    """判定市场在奖励价值还是成长。

    算法:
      价值强度 = Σ 价值代理指数加权得分 / 价值代理数量
      成长强度 = Σ 成长代理指数加权得分 / 成长代理数量

    拆分为两个时间维度:
      short_term: ret_5d 百分位，反映近一周资金偏好
      medium_term: ret_20d × 0.55 + above_ma60 × 0.45，反映中期趋势
      composite: ret_5d × 0.30 + ret_20d × 0.40 + above_ma60 × 0.30（向后兼容）

    比值 > 1.15 → value_leading
    比值 < 0.85 → growth_leading
    其他 → balanced
    """
    value_mask = style_df["style_role"].str.contains(价值指数, na=False)
    growth_mask = style_df["style_role"].str.contains(成长指数, na=False)

    value_df = style_df[value_mask]
    growth_df = style_df[growth_mask]

    empty_result = {
        "label": "balanced", "score": 0.0, "confidence": 0.0,
        "value_strength": 0.0, "growth_strength": 0.0, "ratio": 1.0,
        "value_indices": [], "growth_indices": [],
        "short_term": {"label": "balanced", "ratio": 1.0,
                       "value_ret5": 0.0, "growth_ret5": 0.0},
        "medium_term": {"label": "balanced", "ratio": 1.0,
                        "value_strength": 0.0, "growth_strength": 0.0},
    }

    if value_df.empty and growth_df.empty:
        empty_result["_error"] = "no_value_or_growth_proxy_indices"
        return empty_result

    # 截面百分位
    ret5_all = style_df["ret_5d"]
    ret20_all = style_df["ret_20d"]
    ret5_pct = ret5_all.rank(pct=True)
    ret20_pct = ret20_all.rank(pct=True)

    from functools import partial

    value_st, value_idx = _team_stats(
        value_df, partial(_composite_score, ret5_pct=ret5_pct, ret20_pct=ret20_pct))
    growth_st, growth_idx = _team_stats(
        growth_df, partial(_composite_score, ret5_pct=ret5_pct, ret20_pct=ret20_pct))

    # ── 短期维度 ──
    v_st_short, _ = _team_stats(value_df, partial(_short_score, ret5_pct=ret5_pct))
    g_st_short, _ = _team_stats(growth_df, partial(_short_score, ret5_pct=ret5_pct))
    if g_st_short == 0 and v_st_short == 0:
        st_ratio = 1.0
    elif g_st_short == 0:
        st_ratio = float("inf") if v_st_short > 0 else 1.0
    elif v_st_short == 0:
        st_ratio = 0.0
    else:
        st_ratio = v_st_short / g_st_short

    if st_ratio == float("inf") or st_ratio > 价值主导阈值:
        st_label = "value_leading"
    elif st_ratio < 成长主导阈值:
        st_label = "growth_leading"
    else:
        st_label = "balanced"

    short_term = {
        "label": st_label,
        "ratio": round(float(st_ratio) if st_ratio != float("inf") else 999.0, 4),
        "value_ret5_pct": round(v_st_short, 4),
        "growth_ret5_pct": round(g_st_short, 4),
    }

    # ── 中期维度 ──
    v_st_med, _ = _team_stats(value_df, partial(_medium_score, ret20_pct=ret20_pct))
    g_st_med, _ = _team_stats(growth_df, partial(_medium_score, ret20_pct=ret20_pct))
    if g_st_med == 0 and v_st_med == 0:
        mt_ratio = 1.0
    elif g_st_med == 0:
        mt_ratio = float("inf") if v_st_med > 0 else 1.0
    elif v_st_med == 0:
        mt_ratio = 0.0
    else:
        mt_ratio = v_st_med / g_st_med

    if mt_ratio == float("inf") or mt_ratio > 价值主导阈值:
        mt_label = "value_leading"
    elif mt_ratio < 成长主导阈值:
        mt_label = "growth_leading"
    else:
        mt_label = "balanced"

    medium_term = {
        "label": mt_label,
        "ratio": round(float(mt_ratio) if mt_ratio != float("inf") else 999.0, 4),
        "value_strength": round(v_st_med, 4),
        "growth_strength": round(g_st_med, 4),
    }

    # ── 综合（向后兼容）──
    if growth_st == 0 and value_st == 0:
        ratio = 1.0
    elif growth_st == 0:
        ratio = float("inf") if value_st > 0 else 1.0
    elif value_st == 0:
        ratio = 0.0
    else:
        ratio = value_st / growth_st

    if ratio == float("inf") or ratio > 价值主导阈值:
        label = "value_leading"
    elif ratio < 成长主导阈值:
        label = "growth_leading"
    else:
        label = "balanced"

    score_gap = abs(value_st - growth_st)
    max_score = max(value_st, growth_st)
    confidence = min(score_gap / max(max_score, 1e-8), 1.0)

    return {
        "label": label,
        "score": round(abs(value_st - growth_st), 4),
        "confidence": round(float(confidence), 4),
        "value_strength": round(value_st, 4),
        "growth_strength": round(growth_st, 4),
        "ratio": round(float(ratio) if ratio != float("inf") else 999.0, 4),
        "value_indices": value_idx,
        "growth_indices": growth_idx,
        "short_term": short_term,
        "medium_term": medium_term,
    }


# ═══════════════════════════════════════════════════════════════════
# 规模栏：大盘 vs 小盘
# ═══════════════════════════════════════════════════════════════════

def _detect_size(style_df: pd.DataFrame) -> dict:
    """判定市场在奖励大盘、中盘还是小盘。

    大盘代理: style_role 含 large_cap，排除含 value_proxy/growth_proxy 的双角色指数
    中盘代理: style_role 含 mid_cap，同上排除
    小盘代理: style_role 含 small_cap，同上排除
    比较 ret_5d 均值。
    """
    dual_tag = "value_proxy|growth_proxy"
    large_mask = style_df["style_role"].str.contains(大盘指数, na=False) & \
        ~style_df["style_role"].str.contains(dual_tag, na=False)
    mid_mask = style_df["style_role"].str.contains(中盘指数, na=False) & \
        ~style_df["style_role"].str.contains("large_cap", na=False) & \
        ~style_df["style_role"].str.contains(dual_tag, na=False)
    small_mask = style_df["style_role"].str.contains(小盘指数, na=False) & \
        ~style_df["style_role"].str.contains(dual_tag, na=False)

    large_df = style_df[large_mask]
    mid_df = style_df[mid_mask]
    small_df = style_df[small_mask]

    large_ret5 = float(large_df["ret_5d"].mean()) if not large_df.empty else 0.0
    mid_ret5 = float(mid_df["ret_5d"].mean()) if not mid_df.empty else 0.0
    small_ret5 = float(small_df["ret_5d"].mean()) if not small_df.empty else 0.0

    # 三者比较：最高分减最低分
    rets = {"large": large_ret5, "mid": mid_ret5, "small": small_ret5}
    leader = max(rets, key=rets.get)
    laggard = min(rets, key=rets.get)
    gap = rets[leader] - rets[laggard]

    if gap <= 1.0:
        label = "balanced"
    elif leader == "large":
        label = "large_leading"
    elif leader == "mid":
        label = "mid_leading"
    else:
        label = "small_leading"

    return {
        "label": label,
        "score": round(gap, 4),
        "leader": leader,
        "laggard": laggard,
        "large_ret_5d": round(large_ret5, 4),
        "mid_ret_5d": round(mid_ret5, 4),
        "small_ret_5d": round(small_ret5, 4),
        "large_indices": [r["index_code"] for _, r in large_df.iterrows()],
        "mid_indices": [r["index_code"] for _, r in mid_df.iterrows()],
        "small_indices": [r["index_code"] for _, r in small_df.iterrows()],
    }


# ═══════════════════════════════════════════════════════════════════
# 情绪栏：恐慌 / 正常 / 过热
# ═══════════════════════════════════════════════════════════════════

def _detect_sentiment(breadth_df: pd.DataFrame, sent_pct: dict | None = None) -> dict:
    """四指标综合情绪评分 0-100（连续值，非二值开关）。

    四个等权指标（均在 252 日历史百分位上归一化）:
      - up_ratio 百分位（全市场上涨比例）
      - amount_percentile_252d / 100（成交额分位——强度参考，非方向）
      - above_ma20_ratio 百分位（站上 20 日均线比例）
      - (new_high - new_low) / universe_count 百分位（新高新低差）

    label 仅用于展示，threshold_regulator 直接使用 score 做连续插值。
    """
    if breadth_df.empty:
        return {"label": "normal", "score": 50.0, "sub_label": "unknown",
                "up_ratio": 0.0, "amount_pct_rank": 0.0, "above_ma20_ratio": 0.0,
                "new_high_20d_count": 0, "new_low_20d_count": 0}

    if sent_pct is None:
        sent_pct = {}

    row = breadth_df.iloc[0]
    up_ratio = float(row["up_ratio"])
    amount_pct = float(row["amount_percentile_252d"])
    ma20_ratio = float(row["above_ma20_ratio"])
    hi = int(row["new_high_20d_count"])
    lo = int(row["new_low_20d_count"])

    up_pct = sent_pct.get("up_pct", up_ratio)
    ma20_pct = sent_pct.get("ma20_pct", ma20_ratio)
    hl_pct = sent_pct.get("hl_pct", 0.5)
    amt_pct_norm = amount_pct / 100.0

    score = round((up_pct + amt_pct_norm + ma20_pct + hl_pct) / 4.0 * 100, 2)
    score = max(0.0, min(100.0, score))

    # label/sub_label 仅用于人类可读展示，不作控制流判断
    # 阈值调节器直接使用连续 score，不依赖 label
    if score <= 25:
        label = "ice"
        sub_label = "ice"
    elif score >= 75:
        label = "fever"
        sub_label = "fever"
    else:
        label = "normal"
        if up_ratio < 0.40:
            sub_label = "cautious"
        elif up_ratio > 0.60:
            sub_label = "optimistic"
        else:
            sub_label = "neutral"

    return {
        "label": label,
        "sub_label": sub_label,
        "score": score,
        "up_ratio": round(up_ratio, 4),
        "down_ratio": round(float(row["down_ratio"]), 4),
        "amount_pct_rank": round(amount_pct, 4),
        "above_ma20_ratio": round(ma20_ratio, 4),
        "new_high_20d_count": hi,
        "new_low_20d_count": lo,
    }


# ═══════════════════════════════════════════════════════════════════
# 行业栏：领涨风格组
# ═══════════════════════════════════════════════════════════════════

def _detect_sector_theme(style_group_df: pd.DataFrame) -> dict:
    """返回 top 3 领涨风格组，拆分为短期(5日)和中期(20日)两个时间维度。

    风格组 → 倾向映射:
      defensive_yield, cyclical_resource → value
      growth_tech, new_energy, defense_security → growth
      consumption_healthcare, other → neutral
    """
    if style_group_df.empty:
        return {
            "short_term": {"top_groups": [], "sector_bias": "neutral", "bias_score": 0.0},
            "medium_term": {"top_groups": [], "sector_bias": "neutral", "bias_score": 0.0},
            "sector_bias": "neutral", "bias_score": 0.0,
        }

    def _parse_style_group(sg: str) -> str:
        """从 style_group 列提取纯风格组名。

        derived.style_group_daily 的 style_group 列可能存 dict 字符串
        （如 {'style_group': cyclical_resource, ...}），需要解析提取。
        若已是纯字符串则直接返回。
        """
        if not isinstance(sg, str):
            return str(sg)
        s = sg.strip()
        if s.startswith("{") and "style_group" in s:
            import re
            m = re.search(r"'style_group'\s*:\s*(\w+)", s)
            if m:
                return m.group(1)
        return s

    def _bias_for_group(sg: str) -> str:
        if sg in VALUE_STYLE_GROUPS:
            return "value"
        elif sg in GROWTH_STYLE_GROUPS:
            return "growth"
        return "neutral"

    def _compute_dimension(df: pd.DataFrame, rank_col: str, ret5_col: str, ret20_col: str) -> dict:
        """按指定排名列计算 top3 及偏向。"""
        ranked = df.sort_values(rank_col)
        top3 = ranked.head(3)
        groups = []
        value_weight = 0.0
        growth_weight = 0.0
        total_w = 0

        for _, row in top3.iterrows():
            sg = _parse_style_group(row["style_group"])
            rank = int(row[rank_col])
            ret5 = float(row[ret5_col])
            ret20 = float(row[ret20_col])
            up_ratio = float(row["breadth_up_ratio"])
            bias = _bias_for_group(sg)

            groups.append({
                "group": sg,
                "rank": rank,
                "avg_ret_5d": round(ret5, 4),
                "avg_ret_20d": round(ret20, 4),
                "breadth_up_ratio": round(up_ratio, 4),
                "bias": bias,
            })

            w = 1.0 / rank
            if bias == "value":
                value_weight += w
            elif bias == "growth":
                growth_weight += w
            total_w += w

        if total_w > 0:
            net_bias = (growth_weight - value_weight) / total_w
        else:
            net_bias = 0.0

        if net_bias > 0.3:
            sector_bias = "growth"
        elif net_bias < -0.3:
            sector_bias = "value"
        else:
            sector_bias = "neutral"

        return {
            "top_groups": groups,
            "sector_bias": sector_bias,
            "bias_score": round(net_bias, 4),
        }

    short_term = _compute_dimension(style_group_df, "rank_ret_5d", "avg_ret_5d", "avg_ret_20d")
    medium_term = _compute_dimension(style_group_df, "rank_ret_20d", "avg_ret_5d", "avg_ret_20d")

    return {
        "short_term": short_term,
        "medium_term": medium_term,
        # 向后兼容
        "sector_bias": short_term["sector_bias"],
        "bias_score": short_term["bias_score"],
    }


# ═══════════════════════════════════════════════════════════════════
# 结构性撕裂检测：价值板块 vs 成长板块情绪分解
# ═══════════════════════════════════════════════════════════════════

def _detect_structural_polarization(style_group_df: pd.DataFrame) -> dict:
    """检测价值板块与成长板块之间的结构性撕裂。

    分别计算价值倾向板块和成长倾向板块的等权平均收益，
    当两者差距过大时判定为结构性撕裂而非全面牛/熊。

    这解决了全市场四指标聚合情绪评分的关键盲区：
    冰点可能是"所有板块都弱"（全面恐慌），也可能是
    "价值板块暴跌 + 成长板块暴涨"（结构性轮动）。
    两者对应完全不同的投资策略。

    Returns:
        {"label": "structural_ice"|"structural_fever"|"polarized"|"normal",
         "value_ret_5d": float, "growth_ret_5d": float, "gap": float,
         "description": str}
    """
    if style_group_df.empty:
        return {"label": "normal", "value_ret_5d": 0.0, "growth_ret_5d": 0.0,
                "gap": 0.0, "description": ""}

    def _parse_sg(sg: str) -> str:
        if not isinstance(sg, str):
            return str(sg)
        s = sg.strip()
        if s.startswith("{") and "style_group" in s:
            import re
            m = re.search(r"'style_group'\s*:\s*(\w+)", s)
            if m:
                return m.group(1)
        return s

    value_rets = []
    growth_rets = []

    for _, row in style_group_df.iterrows():
        sg = _parse_sg(row["style_group"])
        ret5 = float(row["avg_ret_5d"])

        # NaN 防御：部分子行业缺失收益数据时跳过
        if ret5 != ret5:
            continue

        if sg in 价值倾向板块:
            value_rets.append(ret5)
        elif sg in 成长倾向板块:
            growth_rets.append(ret5)

    if not value_rets or not growth_rets:
        return {"label": "normal", "value_ret_5d": 0.0, "growth_ret_5d": 0.0,
                "gap": 0.0, "description": ""}

    avg_value_ret = sum(value_rets) / len(value_rets)
    avg_growth_ret = sum(growth_rets) / len(growth_rets)
    gap = avg_growth_ret - avg_value_ret

    # 结构性撕裂：gap ≥ 5pp 且弱势侧收益为负
    STRUCTURAL_THRESHOLD = 5.0

    if gap > STRUCTURAL_THRESHOLD and avg_value_ret < -2.0:
        label = "structural_ice"
        desc = (
            f"价值板块({avg_value_ret:.1f}%)与成长板块({avg_growth_ret:.1f}%)严重分化"
            f"(gap={gap:.1f}pp)，当前冰点为结构性轮动而非全面恐慌——"
            f"资金从传统板块向科技板块大规模迁移"
        )
    elif gap < -STRUCTURAL_THRESHOLD and avg_growth_ret < -2.0:
        label = "structural_fever"
        desc = (
            f"价值板块({avg_value_ret:.1f}%)与成长板块({avg_growth_ret:.1f}%)严重分化"
            f"(gap={gap:.1f}pp)，当前过热为结构性而非全面狂热——"
            f"资金从科技板块向传统板块大规模迁移"
        )
    elif abs(gap) > STRUCTURAL_THRESHOLD:
        label = "polarized"
        desc = (
            f"价值板块({avg_value_ret:.1f}%)与成长板块({avg_growth_ret:.1f}%)显著分化"
            f"(gap={gap:.1f}pp)"
        )
    else:
        label = "normal"
        desc = ""

    return {
        "label": label,
        "value_ret_5d": round(avg_value_ret, 2),
        "growth_ret_5d": round(avg_growth_ret, 2),
        "gap": round(gap, 2),
        "description": desc,
    }


# ═══════════════════════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════════════════════

def detect(trade_date: str, conn) -> dict:
    """4 栏市场风格检测。

    Args:
        trade_date: 交易日，格式 YYYY-MM-DD
        conn: DuckDB 连接（只读或读写均可）

    Returns:
        {"value_growth": {...}, "size": {...}, "sentiment": {...},
         "sector_theme": {...}, "dominant_style": str, "style_confidence": float}
    """
    style_df, breadth_df, style_group_df, sent_pct, data_quality = fetch_data(trade_date, conn)

    value_growth = _detect_value_growth(style_df)
    size = _detect_size(style_df)
    sentiment = _detect_sentiment(breadth_df, sent_pct)
    sector_theme = _detect_sector_theme(style_group_df)
    structural_pol = _detect_structural_polarization(style_group_df)

    # 将结构性撕裂上下文注入情绪诊断
    sentiment["structural_polarization"] = structural_pol
    if structural_pol["label"] == "structural_ice":
        sentiment["context"] = "structural_ice"
    elif structural_pol["label"] == "structural_fever":
        sentiment["context"] = "structural_fever"
    else:
        sentiment["context"] = "broad"

    # 综合置信度：情绪越极端，风格信号置信度越打折（连续）
    extremity = abs(sentiment["score"] - 50.0) / 50.0  # 0(中性) ~ 1.0(极端)
    confidence_modifier = round(1.0 - extremity * 0.3, 4)  # 1.0 ~ 0.7

    style_confidence = round(value_growth["confidence"] * confidence_modifier, 4)

    # 主导风格：优先短期信号，中期辅助确认
    st = value_growth.get("short_term", {})
    mt = value_growth.get("medium_term", {})
    if st.get("label") == "value_leading" and mt.get("label") == "value_leading":
        dominant = "value"
    elif st.get("label") == "growth_leading" and mt.get("label") == "growth_leading":
        dominant = "growth"
    elif st.get("label") == "value_leading":
        dominant = "value_short"  # 短期切价值，中期未确认
    elif st.get("label") == "growth_leading":
        dominant = "growth_short"
    else:
        # 短期均衡时看中期
        if mt.get("label") == "value_leading":
            dominant = "value"
        elif mt.get("label") == "growth_leading":
            dominant = "growth"
        elif sector_theme["sector_bias"] == "value":
            dominant = "value"
        elif sector_theme["sector_bias"] == "growth":
            dominant = "growth"
        else:
            dominant = "balanced"

    return {
        "trade_date": trade_date,
        "dominant_style": dominant,
        "style_confidence": style_confidence,
        "value_growth": value_growth,
        "size": size,
        "sentiment": sentiment,
        "sector_theme": sector_theme,
        "data_quality": data_quality,
    }
