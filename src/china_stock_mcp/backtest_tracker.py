#!/usr/bin/env python
"""交易回测追踪模块 —— QMT 标准回测逻辑。

成交通则（依据迅投 QMT quickTrade=0 默认模式 + 券商回测参数指南，2025-2026）：
  1. 建仓价 = T 日信号 → T+1 日开盘价成交（防未来函数，QMT 逐K线确认模式）
  2. 平仓价 = 止损/止盈价 × (1 - 滑点系数)，模拟盘口滑点
     开盘跳空直接用开盘价（市场跳空本身就是滑点，不重复扣）
  3. 交易成本 = 佣金(万2.5双向,最低5元) + 印花税(0.05%卖出) + 过户费(沪市万0.1双向)
     假设持仓规模 = 1手(100股)，A股最小交易单位
  4. 跌停日不得止损平仓（QMT algoParam.m_nStopTradeForOwnHiLow=1）
     涨停日允许止盈（涨停板有买方排队，可以卖出）

用法:
  python -m china_stock_mcp backtest-record 2026-06-05   # 建仓
  python -m china_stock_mcp backtest-check 2026-06-10    # 逐日盯市
  python -m china_stock_mcp backtest-summary              # 收益汇总
  python -m china_stock_mcp backtest-closed               # 已平仓明细
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional

from .data_access import get_project_root, get_conn
from . import _queries

# ── QMT 标准回测参数（可配置）──────────────────────────────────
# 参考: 迅投 QMT 回测参数指南 / 叩富网券商文档 (2025-2026)

SLIPPAGE = 0.001           # 滑点 0.1%（中小盘标准；大盘建议 0.05%，小盘 0.15-0.3%）
COMMISSION_RATE = 0.00025  # 佣金万2.5（买卖双向）
COMMISSION_MIN = 5.0       # 最低佣金 5 元/笔
STAMP_TAX_RATE = 0.0005    # 印花税 0.05%（2023.8.28 起减半，仅卖出单向）
TRANSFER_FEE_RATE = 0.00001  # 过户费万0.1（沪市双向；深市免收）
LOT_SIZE = 100             # A股最小交易单位 1手=100股


def _positions_path() -> Path:
    return Path(get_project_root()) / "data" / "backtest_positions.json"


def _dashboard_path(trade_date: str) -> Path:
    """从 MCP_OUTPUT_DIR 读取 dashboard JSON（_save_dashboard_file 产出）。"""
    return _output_dir() / f"dashboard_{trade_date}.json"


# ── 持仓读写 ──────────────────────────────────────────────────

def load_positions() -> list[dict]:
    f = _positions_path()
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _output_dir() -> Path:
    """MCP_OUTPUT_DIR 或默认 mcp/output/，与 _dashboard_path 同源。"""
    d = os.environ.get("MCP_OUTPUT_DIR")
    if d:
        return Path(d)
    return Path(os.path.dirname(get_project_root())) / "output"


def save_positions(positions: list[dict]):
    content = json.dumps(positions, ensure_ascii=False, indent=2)
    f = _positions_path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content, encoding="utf-8")
    # 同步到 MCP_OUTPUT_DIR，供 UI sync 脚本搬运
    try:
        out = _output_dir() / "backtest_positions.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
    except OSError:
        pass


# ── QMT 辅助函数 ──────────────────────────────────────────────

def _next_trade_date_open(conn, symbol: str, trade_date: str) -> float | None:
    """获取 T 日之后第一个交易日的开盘价。

    QMT quickTrade=0（默认）：T 日收盘产生信号 → T+1 开盘成交。
    查询窗口覆盖 +15 个日历日，确保长假（春节/国庆）也能找到下一个交易日。
    返回 None 表示下一交易日 K 线尚不存在（如当前最新日期）。
    """
    end_date = (datetime.strptime(trade_date, "%Y-%m-%d") + timedelta(days=15)).strftime("%Y-%m-%d")
    df = _queries.fetch_kline(conn, symbol, trade_date, end_date)
    if df.empty:
        return None
    after = df[df["trade_date"] > trade_date]
    if after.empty:
        return None
    return float(after["open"].iloc[0])


def _apply_slippage(price: float, is_stop: bool) -> float:
    """对止损/止盈价施加滑点。

    止损卖出: 成交价 = 止损价 × (1 - SLIPPAGE)，成交价比止损价更差
    止盈卖出: 成交价 = 止盈价 × (1 - SLIPPAGE)，成交价略低于目标价
    开盘跳空场景不调用此函数——跳空本身就是市场滑点的体现。
    """
    return price * (1.0 - SLIPPAGE)


def _net_cost_pct(entry_price: float, exit_price: float, symbol: str) -> float:
    """计算交易成本占建仓金额的百分比。

    包含: 佣金(万2.5双向,最低5元) + 印花税(0.05%卖出) + 过户费(沪市万0.1双向)
    假设持仓规模 = LOT_SIZE 股（A股 1手=100股），成本按建仓金额归一化为百分比。

    返回正数，从毛利中扣除。
    """
    entry_value = entry_price * LOT_SIZE
    exit_value = exit_price * LOT_SIZE

    # 佣金（双向，最低 5 元）
    comm_buy = max(entry_value * COMMISSION_RATE, COMMISSION_MIN)
    comm_sell = max(exit_value * COMMISSION_RATE, COMMISSION_MIN)

    # 印花税（仅卖出，0.05%）
    stamp = exit_value * STAMP_TAX_RATE

    # 过户费（沪市双向，深市免收）
    is_shanghai = symbol.startswith("60")
    transfer = (entry_value + exit_value) * TRANSFER_FEE_RATE if is_shanghai else 0.0

    total_cost = comm_buy + comm_sell + stamp + transfer
    return total_cost / entry_value * 100  # 转为百分比


def _is_limit_down(close: float, low: float, prev_close: float, symbol: str) -> bool:
    """判断当日是否为跌停日（无法卖出止损）。

    涨跌幅限制:
      - 主板 (600/000/001/002/003): ±10%
      - 创业板 (300/301): ±20%
      - 科创板 (688): ±20%
    跌停判断: close == low（价格未从最低点反弹）且 close 接近理论跌停价。
    """
    if close != low or prev_close <= 0:
        return False

    # 区分板块涨跌停幅度
    if symbol.startswith(("300", "301", "688")):
        limit_rate = 0.20
    else:
        limit_rate = 0.10

    limit_down_price = prev_close * (1.0 - limit_rate)
    # 允许 0.5% 的舍入容差（A 股涨跌停价按 0.01 元取整）
    return close <= limit_down_price * 1.005


# ── 建仓 ──────────────────────────────────────────────────────

def record(trade_date: str) -> int:
    """从 dashboard JSON 提取 top 5 价值 + top 5 成长，写入持仓。

    QMT quickTrade=0: 以 T+1 日开盘价建仓（而非 T 日收盘价）。
    若 T+1 日 K 线尚不存在（最新日期），回退为 T 日收盘价并标记。

    返回新增建仓数量。
    """
    dp = _dashboard_path(trade_date)
    if not dp.exists():
        print(f"[回测] 无 dashboard 数据: {dp}", file=sys.stderr)
        return 0

    raw = json.loads(dp.read_text(encoding="utf-8"))
    rankings = raw.get("rankings", {})
    value_list = rankings.get("value", [])
    growth_list = rankings.get("growth", [])

    positions = load_positions()
    existing = {(p["entry_date"], p["symbol"], p["strategy"]) for p in positions}
    added = 0

    conn = get_conn(read_only=True)
    try:
        def _add(strategy: str, stocks: list[dict], top_n: int = 5):
            nonlocal added
            for i, s in enumerate(stocks[:top_n]):
                key = (trade_date, s["stock_code"], strategy)
                if key in existing:
                    continue

                symbol = s["stock_code"]
                next_open = _next_trade_date_open(conn, symbol, trade_date)
                if next_open is not None:
                    entry_price = round(next_open, 2)
                else:
                    print(f"[回测] ⚠ {symbol} T+1 开盘价不可得，跳过（待数据到位后重跑 record 补建仓）", file=sys.stderr)
                    continue

                # SL/TP 百分比从 dashboard 取，用 entry_price 重算绝对价位
                _sl_pct = s.get("sl_pct")
                _tp_pct = s.get("tp_pct")
                if _sl_pct is None:
                    _sl_pct = (s["close"] - s["stop_loss"]) / s["close"] * 100
                if _tp_pct is None:
                    _tp_pct = (s["take_profit"] - s["close"]) / s["close"] * 100

                positions.append({
                    "entry_date": trade_date,
                    "symbol": symbol,
                    "name": s.get("stock_name", ""),
                    "strategy": strategy,
                    "rank": i + 1,
                    "entry_price": entry_price,
                    "stop_loss": round(entry_price * (1 - _sl_pct / 100), 2),
                    "take_profit": round(entry_price * (1 + _tp_pct / 100), 2),
                    "status": "open",
                    "exit_date": None,
                    "exit_price": None,
                    "exit_reason": None,
                    "return_pct": None,
                    "hold_days": None,
                })
                existing.add(key)
                added += 1

        _add("value", value_list)
        _add("growth", growth_list)
    finally:
        conn.close()

    save_positions(positions)
    close_count = sum(1 for _ in value_list[:5]) + sum(1 for _ in growth_list[:5])
    print(f"[回测] {trade_date} 建仓 {added} 只 (价值 {min(len(value_list), 5)} / 成长 {min(len(growth_list), 5)})")
    return added


# ── 盯市 ──────────────────────────────────────────────────────

def check(trade_date: str) -> dict:
    """逐日盯市：对所有未平仓标的，用 K 线最低/最高价比对止损/止盈。

    返回 {"closed": N, "open": N}
    """
    positions = load_positions()
    open_positions = [p for p in positions if p["status"] == "open"]
    if not open_positions:
        print(f"[回测] {trade_date} 无未平仓标的")
        return {"closed": 0, "open": 0}

    conn = get_conn(read_only=True)
    closed_count = 0

    try:
        for p in open_positions:
            result = _check_single(conn, p, trade_date)
            if result["status"] != "open":
                p.update(result)
                closed_count += 1
    finally:
        conn.close()

    save_positions(positions)
    open_remaining = sum(1 for p in positions if p["status"] == "open")
    print(f"[回测] {trade_date} 平仓 {closed_count} 只, 仍持仓 {open_remaining} 只")
    return {"closed": closed_count, "open": open_remaining}


def _check_single(conn, p: dict, trade_date: str) -> dict:
    """检查单只标的是否触发止损/止盈（QMT 标准滑点 + 涨跌停过滤）。

    规则（按优先级）：
      1. 开盘跳空跌破止损 → 以开盘价止损（跳空即滑点，不另扣）
      2. 开盘跳空突破止盈 → 以开盘价止盈
      3. 日内最低 ≤ 止损 → 止损价×滑点系数平仓（除跌停日外）
      4. 日内最高 ≥ 止盈 → 止盈价×滑点系数平仓
      5. 同日触发 → 开盘价更接近哪边算哪边
      6. 跌停日（close=low≈跌停价）→ 止损无效，继续持仓
    """
    df = _queries.fetch_kline(conn, p["symbol"], p["entry_date"], trade_date)
    if df.empty:
        return {"status": "open"}

    df = df[df["trade_date"] > p["entry_date"]]
    if df.empty:
        return {"status": "open"}

    entry = p["entry_price"]
    stop = p["stop_loss"]
    target = p["take_profit"]
    prev_close = entry  # 初始值：首行之前的收盘价 = 建仓价

    for _, row in df.iterrows():
        opn, high, low, close = row["open"], row["high"], row["low"], row["close"]
        dt = str(row["trade_date"])[:10]

        # ── 开盘跳空（不扣滑点：跳空本身即为市场滑点）──
        if opn <= stop:
            return _exit(p, dt, opn, "stop_loss")
        if opn >= target:
            return _exit(p, dt, opn, "take_profit")

        hit_stop = low <= stop
        hit_target = high >= target

        if hit_stop and hit_target:
            dist_stop = abs(opn - stop)
            dist_target = abs(target - opn)
            if dist_stop <= dist_target:
                # 跌停日止损无效
                if _is_limit_down(close, low, prev_close, p["symbol"]):
                    prev_close = close
                    continue
                exit_price = _apply_slippage(stop, is_stop=True)
                return _exit(p, dt, exit_price, "stop_loss")
            else:
                exit_price = _apply_slippage(target, is_stop=False)
                return _exit(p, dt, exit_price, "take_profit")
        elif hit_stop:
            if _is_limit_down(close, low, prev_close, p["symbol"]):
                prev_close = close
                continue  # 跌停日不得止损
            exit_price = _apply_slippage(stop, is_stop=True)
            return _exit(p, dt, exit_price, "stop_loss")
        elif hit_target:
            exit_price = _apply_slippage(target, is_stop=False)
            return _exit(p, dt, exit_price, "take_profit")

        prev_close = close

    return {"status": "open"}


def _exit(p: dict, exit_date: str, exit_price: float, reason: str) -> dict:
    """生成平仓记录，扣除交易成本后计算净收益。

    处理顺序: 滑点调整已在 _check_single 中完成 → 此处扣交易成本 → 计算净 return_pct。
    """
    entry_price = p["entry_price"]
    gross_ret = (exit_price - entry_price) / entry_price
    cost_pct = _net_cost_pct(entry_price, exit_price, p["symbol"])
    net_ret = gross_ret * 100 - cost_pct  # 转为百分比后扣成本

    entry_dt = datetime.strptime(p["entry_date"], "%Y-%m-%d")
    exit_dt = datetime.strptime(exit_date, "%Y-%m-%d")
    hold_days = (exit_dt - entry_dt).days

    return {
        "status": "stopped_out" if reason == "stop_loss" else "taken_profit",
        "exit_date": exit_date,
        "exit_price": round(exit_price, 2),
        "exit_reason": reason,
        "return_pct": round(net_ret, 2),  # 净收益（已扣滑点+交易成本）
        "hold_days": hold_days,
    }


# ── 汇总 ──────────────────────────────────────────────────────

def _latest_close(conn, symbol: str, from_date: str) -> float | None:
    """获取某标的在 from_date 之后的最新收盘价，用于浮动盈亏计算。"""
    from datetime import date
    today = date.today().strftime("%Y-%m-%d")
    df = _queries.fetch_kline(conn, symbol, from_date, today)
    if df.empty:
        return None
    after_entry = df[df["trade_date"] > from_date]
    if after_entry.empty:
        return None
    return float(after_entry["close"].iloc[-1])


def summary() -> dict:
    """按建仓日期 × 策略分组汇总收益。

    返回:
      {"2026-06-05": {"value": {...}, "growth": {...}}, ...}

    每个策略组包含:
      - realized_return_pct: 已实现盈亏（已平仓标的的止盈/止损合计）
      - unrealized_return_pct: 浮动盈亏（持仓中标的最新收盘价 vs 建仓价）
      - total_return_pct: 总盈亏 = 已实现 + 浮动
    """
    positions = load_positions()
    if not positions:
        return {}

    open_positions = [p for p in positions if p["status"] == "open"]
    conn = None
    floating_map = {}  # (entry_date, symbol, strategy) → return_pct
    if open_positions:
        conn = get_conn(read_only=True)
        try:
            for p in open_positions:
                latest = _latest_close(conn, p["symbol"], p["entry_date"])
                if latest is not None:
                    ret = (latest - p["entry_price"]) / p["entry_price"] * 100
                    floating_map[(p["entry_date"], p["symbol"], p["strategy"])] = round(ret, 2)
        finally:
            conn.close()

    dates = sorted(set(p["entry_date"] for p in positions))
    result = {}
    for dt in dates:
        day_positions = [p for p in positions if p["entry_date"] == dt]
        day_result = {}
        for strategy in ("value", "growth"):
            subs = [p for p in day_positions if p["strategy"] == strategy]
            if not subs:
                day_result[strategy] = None
                continue
            closed = [p for p in subs if p["status"] != "open"]
            open_subs = [p for p in subs if p["status"] == "open"]
            wins = [p for p in closed if p["return_pct"] > 0]

            realized = sum(p["return_pct"] for p in closed)
            unrealized = sum(
                floating_map.get((p["entry_date"], p["symbol"], p["strategy"]), 0.0)
                for p in open_subs
            )

            day_result[strategy] = {
                "total": len(subs),
                "open": len(open_subs),
                "closed": len(closed),
                "stopped_out": sum(1 for p in closed if p["exit_reason"] == "stop_loss"),
                "taken_profit": sum(1 for p in closed if p["exit_reason"] == "take_profit"),
                "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0,
                "avg_return_pct": round(sum(p["return_pct"] for p in closed) / len(closed), 2) if closed else 0,
                "realized_return_pct": round(realized, 2),
                "unrealized_return_pct": round(unrealized, 2),
                "total_return_pct": round(realized + unrealized, 2),
                "avg_hold_days": round(sum(p["hold_days"] for p in closed) / len(closed), 1) if closed else 0,
            }
        result[dt] = day_result
    return result


def print_summary():
    """控制台打印收益汇总。"""
    s = summary()
    print("\n" + "=" * 60)
    print("  交易回测 · 收益汇总")
    print("=" * 60)

    totals = {"value": 0.0, "growth": 0.0, "value_unrealized": 0.0, "growth_unrealized": 0.0}

    for dt in sorted(s.keys()):
        day_data = s[dt]
        day_realized = 0.0
        day_total = 0.0
        print(f"\n── {dt} ──")
        for strategy in ("value", "growth"):
            data = day_data.get(strategy)
            if data is None:
                print(f"  [{strategy}] 无数据")
                continue
            print(f"  [{strategy}策略]")
            print(f"    总建仓: {data['total']} 只")
            print(f"    已平仓: {data['closed']} 只 (持仓中: {data['open']})")
            print(f"    止盈: {data['taken_profit']}  |  止损: {data['stopped_out']}")
            print(f"    胜率: {data['win_rate']}%")
            print(f"    平均收益: {data['avg_return_pct']}%")
            print(f"    已实现盈亏: {data['realized_return_pct']}%")
            print(f"    浮动盈亏:   {data['unrealized_return_pct']}%")
            print(f"    总盈亏:     {data['total_return_pct']}%")
            print(f"    平均持仓: {data['avg_hold_days']} 天")
            totals[strategy] += data["realized_return_pct"]
            totals[f"{strategy}_unrealized"] += data["unrealized_return_pct"]
            day_realized += data["realized_return_pct"]
            day_total += data["total_return_pct"]
        print(f"  ──────────────────")
        print(f"  当日已实现: {round(day_realized, 2)}%  |  当日总盈亏: {round(day_total, 2)}%")

    # 全周期汇总
    grand_realized = totals["value"] + totals["growth"]
    grand_unrealized = totals["value_unrealized"] + totals["growth_unrealized"]
    grand_total = grand_realized + grand_unrealized
    print("\n" + "=" * 60)
    print("  全周期汇总")
    print("=" * 60)
    print(f"  价值策略: 已实现 {round(totals['value'], 2)}%  +  浮动 {round(totals['value_unrealized'], 2)}%  =  {round(totals['value'] + totals['value_unrealized'], 2)}%")
    print(f"  成长策略: 已实现 {round(totals['growth'], 2)}%  +  浮动 {round(totals['growth_unrealized'], 2)}%  =  {round(totals['growth'] + totals['growth_unrealized'], 2)}%")
    print(f"  ─────────────────────────────────────────────")
    print(f"  总收益:   已实现 {round(grand_realized, 2)}%  +  浮动 {round(grand_unrealized, 2)}%  =  {round(grand_total, 2)}%")
    print()
    return s


def closed_positions() -> list[dict]:
    """返回所有已平仓标的，按平仓日期倒序。"""
    positions = load_positions()
    closed = [p for p in positions if p["status"] != "open"]
    closed.sort(key=lambda p: (p.get("exit_date") or "", p["entry_date"]), reverse=True)
    return closed


def print_closed():
    """控制台打印已平仓明细。"""
    closed = closed_positions()
    if not closed:
        print("\n暂无已平仓标的\n")
        return

    print("\n" + "=" * 80)
    print("  已平仓明细")
    print("=" * 80)
    print(f"  {'建仓日':<12} {'平仓日':<12} {'代码':<12} {'名称':<10} {'策略':<6} {'原因':<6} {'收益':>8} {'持仓天':>6}")
    print("  " + "-" * 76)

    total_return = 0.0
    for p in closed:
        reason_cn = "止损" if p["exit_reason"] == "stop_loss" else "止盈"
        strategy_cn = "价值" if p["strategy"] == "value" else "成长"
        ret = p["return_pct"] or 0
        total_return += ret
        print(f"  {p['entry_date']:<12} {p.get('exit_date','-'):<12} {p['symbol']:<12} {p['name']:<10} {strategy_cn:<6} {reason_cn:<6} {ret:>+7.2f}% {p.get('hold_days',0):>5}天")

    print("  " + "-" * 76)
    print(f"  {'合计':<12} {'':<12} {'':<12} {'':<10} {'':<6} {'':<6} {total_return:>+7.2f}%")
    print(f"\n  共 {len(closed)} 只: 止盈 {sum(1 for p in closed if p['exit_reason']=='take_profit')} 只 / 止损 {sum(1 for p in closed if p['exit_reason']=='stop_loss')} 只\n")
    return closed
