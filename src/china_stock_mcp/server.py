"""MCP Server —— china-stock-mcp 投研工具箱。

上游消费 DuckDB 数据侧，下游暴露 MCP tools 给 UI 部署侧（Claude Desktop / Cursor 等）。

架构：DuckDB（数据层）→ MCP tools（数据+指标）→ Agent tool（分析层）

工具分组：
  【核心数据】get_hist_data, get_market_snapshot, get_stock_basic_info, get_time_info
  【市场分析】get_market_breadth, detect_style, get_sector_spot, get_index_kline
  【财务数据】get_financial_data, get_dividend_data
  【情绪/资金】get_investor_sentiment, get_inner_trade, get_northbound_flow
  【宏观/事件】get_macro_data, get_news
  【管线工具】run_engine, check_monitor
  【结构化分析】analyze_market —— 管线聚合入口
"""

import json
import os
import sys
import time
from datetime import datetime
from typing import Any

import pandas as pd
from fastmcp import FastMCP

from . import _queries
from .dashboard import build
from .data_access import get_conn, get_project_root
from .index_style_detector import detect
from .market_engine import run, run_summary
from .threshold_monitor import load_baseline

mcp = FastMCP(
    "china-stock-mcp",
    instructions="A 股量化投研工具箱。提供行情数据、技术指标、市场广度、风格诊断、财务数据、情绪数据、宏观数据，以及结构化分析和完整管线引擎。",
)


# ═══════════════════════════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════════════════════════

def _conn():
    """创建只读 DuckDB 连接。"""
    return get_conn(read_only=True)


def _df_to_str(df: pd.DataFrame, fmt: str = "json") -> str:
    """DataFrame → 字符串输出。"""
    if df is None or df.empty:
        return json.dumps([], ensure_ascii=False)
    if fmt == "markdown":
        return df.to_markdown(index=False)
    return df.to_json(orient="records", force_ascii=False)


def _error(msg: str) -> str:
    return json.dumps({"error": msg}, ensure_ascii=False)


def _baseline_path() -> str:
    return os.path.join(get_project_root(), "data", "threshold_baseline.json")


# ═══════════════════════════════════════════════════════════════════
# 【核心数据工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def get_hist_data(
    symbol: str,
    start_date: str = "2020-01-01",
    end_date: str = "2030-12-31",
    with_indicators: bool = True,
) -> str:
    """获取单只股票历史日K线及技术指标。

    从 kline.daily_kline + derived.technical_indicator 联合查询，
    返回 OHLCV + 25 项预计算技术指标（MA5-MA250、RSI6/14、ATR14、
    MACD、KDJ、BOLL、20/60日高低点、振幅、连续缩量天数）。

    Args:
        symbol: 股票代码，如 "000001" 或 "000001.SZ"
        start_date: 开始日期，格式 YYYY-MM-DD
        end_date: 结束日期，格式 YYYY-MM-DD
        with_indicators: 是否包含技术指标（默认 True）
    """
    code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
    conn = _conn()
    try:
        if with_indicators:
            df = _queries.fetch_kline_with_indicators(conn, code, start_date, end_date)
        else:
            df = _queries.fetch_kline(conn, code, start_date, end_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_hist_data 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_market_snapshot(trade_date: str = "") -> str:
    """获取全市场当日快照。

    来自 derived.market_snapshot，包含价格、涨跌幅、成交量、量比、
    换手率、总市值、流通市值、PE/PB 估值等。

    Args:
        trade_date: 交易日 (YYYY-MM-DD)，默认最近交易日
    """
    conn = _conn()
    try:
        if not trade_date:
            trade_date = _queries.fetch_market_snapshot_latest_date(conn)
        df = _queries.fetch_market_snapshot(conn, trade_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_market_snapshot 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_stock_basic_info(symbol: str) -> str:
    """获取股票基本信息。

    来自 finance.stock_info + sector.stock_names，包含名称、行业、
    市值、PE、是否ST、是否HS300/HSGT/RZRQ等。

    Args:
        symbol: 股票代码，如 "000001" 或 "000001.SZ"
    """
    code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
    conn = _conn()
    try:
        df = _queries.fetch_stock_info(conn, code)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_stock_basic_info 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_time_info() -> str:
    """获取当前时间、最近交易日、交易日历摘要。

    返回:
        iso_format, timestamp, last_trading_day,
        recent_trade_days (最近5个交易日)
    """
    conn = _conn()
    try:
        now = datetime.now().astimezone()
        last_td = _queries.fetch_trade_calendar_latest(conn)
        recent = _queries.fetch_trade_calendar_recent(conn, last_td, limit=5)
        return json.dumps({
            "iso_format": now.isoformat(),
            "timestamp": now.timestamp(),
            "last_trading_day": last_td,
            "recent_trade_days": recent["trade_date"].astype(str).tolist(),
        }, ensure_ascii=False)
    except Exception as e:
        return _error(f"get_time_info 失败: {e}")
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════
# 【市场分析工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def get_market_breadth(trade_date: str = "") -> str:
    """获取全市场广度数据。

    来自 derived.market_breadth_daily。包含：涨跌比、涨跌幅中位数、
    MA20/MA60 站上比例、20日新高新低数量、涨跌停数、总成交额及252日分位。

    源标记 source='derived_from_kline' 认为是精确数据，
    source='batch_computed' 可能存在 T+0 时序偏差。

    Args:
        trade_date: 交易日 (YYYY-MM-DD)，默认最近交易日
    """
    conn = _conn()
    try:
        row = _queries.fetch_market_breadth(conn, trade_date or None)
        if row is None:
            return _df_to_str(pd.DataFrame())
        return _df_to_str(pd.DataFrame([row]))
    except Exception as e:
        return _error(f"get_market_breadth 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def detect_style(trade_date: str) -> str:
    """4 栏市场风格诊断。

    返回:
        dominant_style, value_growth (风格栏，短期+中期双维度),
        size (规模栏，大/中/小盘), sentiment (情绪栏，0-100 评分),
        sector_theme (行业栏，top3 领涨风格组 + 价值/成长偏向),
        data_quality (数据时效性标记)

    Args:
        trade_date: 交易日，格式 YYYY-MM-DD
    """
    conn = _conn()
    try:
        result = detect(trade_date, conn)
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        return _error(f"detect_style 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_sector_spot(trade_date: str = "") -> str:
    """获取行业/板块热点数据。

    来自 api.sector_spot，包含板块名称、公司数、均价、涨跌幅、
    总成交额、领涨股等。

    Args:
        trade_date: 交易日 (YYYY-MM-DD)，默认最新
    """
    conn = _conn()
    try:
        if not trade_date:
            trade_date = _queries.fetch_sector_spot_latest_date(conn)
        df = _queries.fetch_sector_spot(conn, trade_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_sector_spot 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_index_kline(
    index_code: str = "",
    start_date: str = "2020-01-01",
    end_date: str = "2030-12-31",
) -> str:
    """获取指数 K 线数据。

    来自 kline.index_kline，包含申万行业指数 (801xxx.SH) 日K线数据。

    Args:
        index_code: 指数代码 (如 "801851.SH")，空则返回所有指数代码列表
        start_date: 开始日期
        end_date: 结束日期
    """
    conn = _conn()
    try:
        if not index_code:
            codes = _queries.fetch_index_kline_codes(conn)
            return _df_to_str(codes)
        code = index_code if "." in index_code else f"{index_code}.SH"
        df = _queries.fetch_index_kline(conn, code, start_date, end_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_index_kline 失败: {e}")
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════
# 【财务数据工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def get_financial_data(symbol: str) -> str:
    """获取股票财务基本面数据。

    来自 derived.fundamental，包含 EPS、BVPS、CFPS、ROE、毛利率、
    资产负债率、流动/速动比率、营收/利润增长率、自由现金流、
    总股本/流通股本、股东人数、前十大股东持股比例等。

    Args:
        symbol: 股票代码，如 "000001"
    """
    code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
    conn = _conn()
    try:
        df = _queries.fetch_fundamental(conn, code)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_financial_data 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_dividend_data(symbol: str = "") -> str:
    """获取股票分红数据。

    来自 api.dividend_data，包含上市日期、累计分红、年均分红、
    分红次数、总融资额等。

    Args:
        symbol: 股票代码，空则返回前 100 条
    """
    conn = _conn()
    try:
        if symbol:
            code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
            df = _queries.fetch_dividend(conn, code)
        else:
            df = _queries.fetch_dividend(conn)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_dividend_data 失败: {e}")
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════
# 【情绪/资金流工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def get_investor_sentiment(symbol: str = "", trade_date: str = "") -> str:
    """获取投资者情绪数据。

    来自 external.sentiment_desire (上涨意愿)、
    external.sentiment_focus (关注度)、
    external.sentiment_participation (机构参与度)、
    external.sentiment_rating (机构评级)。

    Args:
        symbol: 股票代码，空则返回全市场
        trade_date: 交易日，默认最近
    """
    conn = _conn()
    try:
        code = None
        if symbol:
            code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
        df = _queries.fetch_sentiment(conn, trade_date or None, code)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_investor_sentiment 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_inner_trade(symbol: str = "", start_date: str = "2020-01-01") -> str:
    """获取内部股东交易数据。

    来自 api.inner_trade，包含交易人、职务、交易股数、交易价格、
    交易金额、交易后持股数、是否为董事等。

    Args:
        symbol: 股票代码，空则返回全市场（限制 200 条）
        start_date: 起始日期
    """
    conn = _conn()
    try:
        if symbol:
            code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
            df = _queries.fetch_inner_trade(conn, code, start_date=start_date)
        else:
            df = _queries.fetch_inner_trade(conn, start_date=start_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_inner_trade 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_northbound_flow(start_date: str = "2020-01-01", end_date: str = "2030-12-31") -> str:
    """获取北向资金流向数据。

    来自 api.northbound_flow，包含净买入、买入/卖出金额、累计净买入、
    日流入额、持股市值、领涨股等。

    Args:
        start_date: 开始日期
        end_date: 结束日期
    """
    conn = _conn()
    try:
        df = _queries.fetch_northbound_flow(conn, start_date, end_date)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_northbound_flow 失败: {e}")
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════
# 【宏观/事件工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def get_macro_data(indicator: str = "") -> str:
    """获取宏观经济指标数据。

    来自 external.macro_standard，包含 CPI、PMI、GDP、货币供应等。

    Args:
        indicator: 指标名称（模糊匹配），空则列出可用指标
    """
    conn = _conn()
    try:
        df = _queries.fetch_macro(conn, indicator or None)
        return _df_to_str(df)
    except Exception as e:
        return _error(f"get_macro_data 失败: {e}")
    finally:
        conn.close()


@mcp.tool
def get_news(symbol: str = "", trade_date: str = "") -> str:
    """获取股票公告及研报数据。

    来自 api.stock_announcements (公告) + api.research_reports (研报)。
    包含公告标题/类型/日期，研报标题/评级/机构/PE 预测等。

    Args:
        symbol: 股票代码，空则返回最新公告（限制 100 条）
        trade_date: 日期过滤，格式 YYYY-MM-DD
    """
    conn = _conn()
    try:
        if symbol:
            code = symbol if "." in symbol else f"{symbol}.SZ" if symbol.startswith(("000","001","002","003","300","301")) else f"{symbol}.SH"
        else:
            code = None

        announcements = _queries.fetch_announcements(conn, code, trade_date or None, limit=50 if code else 100)
        reports = _queries.fetch_research_reports(conn, code, trade_date or None, limit=20)

        return json.dumps({
            "announcements": announcements,
            "research_reports": reports,
            "total_announcements": len(announcements),
            "total_reports": len(reports),
        }, ensure_ascii=False, default=str)
    except Exception as e:
        return _error(f"get_news 失败: {e}")
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════
# 【管线工具】—— 保留现有四层管线
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def run_engine(
    trade_date: str,
    top_n: int = 30,
    min_amount: float = 5000,
) -> str:
    """运行完整市场引擎。

    四层流水线：风格检测 → 阈值调节 → 29条件二元评分 → SPC 漂移自检。
    产出人类可读摘要。

    Args:
        trade_date: 交易日 YYYY-MM-DD
        top_n: 每榜返回前 N 只，默认 30
        min_amount: 最低日成交额（万元），默认 5000
    """
    conn = _conn()
    try:
        output = run(conn, trade_date, top_n=top_n, min_amount=min_amount)
        return run_summary(output)
    except Exception as e:
        return f"引擎运行失败: {e}"
    finally:
        conn.close()


@mcp.tool
def check_monitor() -> str:
    """查询最近一次 SPC 阈值漂移自检状态。

    只读快照。需先运行 run_engine 至少一次建立基线。

    返回:
        last_trade_date, overall_status, drifted_conditions
    """
    try:
        baseline = load_baseline(_baseline_path())
    except Exception as e:
        return _error(f"读取基线失败: {e}")

    if not baseline or not baseline.get("history"):
        return json.dumps({
            "status": "no_data",
            "message": "尚无基线数据，运行 run_engine 后自动建立",
        }, ensure_ascii=False)

    last = baseline["history"][-1]
    return json.dumps({
        "last_trade_date": last["trade_date"],
        "overall_status": last["overall_status"],
        "drifted_conditions": {
            k: v["status"] for k, v in last.get("conditions", {}).items()
            if v.get("status") != "ok"
        },
    }, ensure_ascii=False)


# ═══════════════════════════════════════════════════════════════════
# Resource: 基线历史
# ═══════════════════════════════════════════════════════════════════

@mcp.resource("monitor://baseline")
def get_baseline() -> str:
    """阈值监控基线历史数据（完整 JSON）。"""
    try:
        with open(_baseline_path(), "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return json.dumps({"error": "baseline file not found, run run_engine first"})


# ═══════════════════════════════════════════════════════════════════
# Resource: UI 看板 —— uibushu 唯一消费入口
# ═══════════════════════════════════════════════════════════════════

_DASHBOARD_CACHE: dict[str, tuple[float, str]] = {}
_DASHBOARD_CACHE_TTL = 300  # MCP 侧缓存 5 分钟，避免每次重跑管线
# 优先用环境变量，fallback: get_project_root() → china-stock-mcp/ → 上级 → mcp/
_DASHBOARD_OUTPUT_DIR = os.environ.get(
    "MCP_OUTPUT_DIR",
    os.path.join(os.path.dirname(get_project_root()), "output"),
)


def _save_dashboard_file(date_str: str, json_str: str):
    """保存 dashboard JSON 到 output/（历史快照）和 data/（latest，供静态服务器）。"""
    try:
        os.makedirs(_DASHBOARD_OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(_DASHBOARD_OUTPUT_DIR, f"dashboard_{date_str}.json")
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(json_str)
        print(f"[dashboard] 已保存: {filepath}", file=sys.stderr)
        # 同时写入 data/dashboard_latest.json，供静态文件服务器读取
        project_root = get_project_root()
        data_dir = os.path.join(project_root, "data")
        os.makedirs(data_dir, exist_ok=True)
        latest_path = os.path.join(data_dir, "dashboard_latest.json")
        with open(latest_path, "w", encoding="utf-8") as f:
            f.write(json_str)
        print(f"[dashboard] latest 已更新: {latest_path}", file=sys.stderr)
    except OSError as e:
        print(f"[dashboard] 保存失败: {e}", file=sys.stderr)


def get_dashboard(trade_date: str) -> str:
    """UI 看板成品数据 —— uibushu 唯一需要调用的端点。

    一次返回完整看板 JSON，UI 按 key 取各组件渲染数据，
    无需多次调用或自行聚合。

    返回结构:
      header        — 顶部概览（风格、情绪、置信度）
      market_breadth — 市场广度卡片
      style_panels   — 4 栏诊断面板
      rankings       — 双榜 Top 30（含止盈止损）
      sector_heat    — 行业热点
      contradictions — 矛盾信号列表
      assessment     — 综合研判
      data_freshness — 数据时效性
    """
    # — 缓存检查：同一天不重复跑管线 —
    now = time.time()
    cached = _DASHBOARD_CACHE.get(trade_date)
    if cached and now - cached[0] < _DASHBOARD_CACHE_TTL:
        return cached[1]

    conn = _conn()
    try:
        if trade_date == "latest":
            trade_date = _queries.fetch_trade_calendar_latest(conn)

        # ── 并行拉取数据 ──
        b = _queries.fetch_market_breadth(conn, trade_date)
        if b is None:
            b = _queries.fetch_market_breadth(conn, None)
        if b is None:
            return _error("无市场广度数据")

        effective_date = str(b["trade_date"])[:10]
        style_diag = detect(effective_date, conn)
        engine_output = run(conn, effective_date, top_n=30, min_amount=5000)

        # ── 跨源验证 ──
        kline_amount = _queries.fetch_kline_amount_sum(conn, effective_date)
        amount_divergence = abs(float(b["total_amount"]) - kline_amount) / kline_amount if kline_amount else 0

        # ── 行业热点 ──
        try:
            sector_df = _queries.fetch_sector_spot(conn, effective_date)
            sector_hot = sector_df.head(10).to_dict(orient="records") if not sector_df.empty else []
        except Exception:
            sector_hot = []

        # ── 矛盾检测 ──
        contradictions = _detect_contradictions(style_diag, engine_output, amount_divergence)

        # ── 数据告警 ──
        dq = style_diag.get("data_quality", {})
        data_warnings = []
        for key, info in dq.items():
            if info.get("status") == "stale":
                data_warnings.append({"source": key, "requested": info.get("requested"),
                    "available": info.get("latest_available")})

        # ── 构建 Dashboard（共享模块）──
        dashboard = build(
            trade_date=effective_date,
            style_diag=style_diag,
            engine_output=engine_output,
            breadth=b,
            amount_divergence=amount_divergence,
            sector_hot=sector_hot,
            contradictions=contradictions,
            data_warnings=data_warnings,
        )

        result = json.dumps(dashboard, ensure_ascii=False, default=str)
        _DASHBOARD_CACHE[trade_date] = (now, result)
        # 持久化到文件，供 uibushu 静态读取
        _save_dashboard_file(effective_date, result)
        return result

    except Exception as e:
        return _error(f"get_dashboard 失败: {e}")
    finally:
        conn.close()


@mcp.resource("dashboard://{trade_date}")
def _dashboard_resource(trade_date: str) -> str:
    """MCP 资源端点: dashboard://{trade_date}。"""
    return get_dashboard(trade_date)


def _detect_contradictions(style_diag: dict, engine_output: dict,
                           amount_divergence: float,
                           total_amount: float = 0,
                           kline_amount: float = 0) -> list[dict]:
    """跨栏矛盾检测 —— analyze_market 和 get_dashboard 共享。"""
    contradictions = []
    sentiment = style_diag.get("sentiment", {})
    vg = style_diag.get("value_growth", {})
    sector = style_diag.get("sector_theme", {})
    sp = engine_output.get("structural_polarization")

    sent_label = sentiment.get("label", "normal")
    sector_bias = sector.get("sector_bias", "neutral")
    st = vg.get("short_term", {})
    mt = vg.get("medium_term", {})

    if sent_label == "ice" and sector_bias == "growth":
        contradictions.append({"type": "sentiment_vs_sector", "severity": "high",
            "detail": f"情绪栏判冰点(score={sentiment.get('score', '?')})但行业栏偏向成长，"
                      f"可能为结构性分化而非全面恐慌。"})
    if sent_label == "fever" and sector_bias == "value":
        contradictions.append({"type": "sentiment_vs_sector", "severity": "high",
            "detail": f"情绪栏判过热但行业栏偏向价值，风格矛盾。"})

    st_l, mt_l = st.get("label", ""), mt.get("label", "")
    if "value" in st_l and "growth" in mt_l:
        contradictions.append({"type": "style_temporal", "severity": "medium",
            "detail": f"短期偏向价值({st_l})、中期偏向成长({mt_l})，风格切换窗口。"})
    if "growth" in st_l and "value" in mt_l:
        contradictions.append({"type": "style_temporal", "severity": "medium",
            "detail": f"短期偏向成长({st_l})、中期偏向价值({mt_l})，可能为短期反弹。"})

    if sp:
        contradictions.append({"type": "structural_polarization", "severity": "critical",
            "detail": sp.get("description", "")})

    if amount_divergence > 0.10:
        if total_amount and kline_amount:
            contradictions.append({"type": "data_divergence", "severity": "critical",
                "detail": f"derived.total_amount ({total_amount:,.0f}) 与 "
                          f"kline SUM(amount) ({kline_amount:,.0f}) 差异 {amount_divergence:.1%}，"
                          f"情绪栏 amount_pct_rank 可能失真。"})
        else:
            contradictions.append({"type": "data_divergence", "severity": "critical",
                "detail": f"成交额跨源验证差异 {amount_divergence:.1%}，情绪栏 amount_pct_rank 可能失真。"})

    return contradictions


# ═══════════════════════════════════════════════════════════════════
# 【结构化分析工具】
# ═══════════════════════════════════════════════════════════════════

@mcp.tool
def analyze_market(trade_date: str, top_n: int = 30) -> str:
    """市场结构化分析 —— 管线聚合入口。非 LLM Agent，是规则驱动的数据聚合器。

    聚合四层管线产出 + 成交额交叉验证 + 跨栏矛盾标记，返回结构化 JSON：

    1. 市场广度评估（涨跌比、成交额分位、新高新低差）
    2. 4 栏风格诊断（风格+规模+情绪+行业）
    3. 跨栏矛盾标记（情绪vs行业、短中期时间维度、结构性撕裂）
    4. 29 条件双网评分（价值榜 + 成长榜）
    5. 成交额跨源验证（derived.total_amount vs kline SUM(amount)）
    6. 模板化评估标签（state/confidence/suggestions）

    下游 Agent（Claude Desktop 等）通过 MCP tool 调用本函数获取结构化数据，
    由 Agent 自行合成叙事和建议。

    Args:
        trade_date: 交易日 YYYY-MM-DD
        top_n: 每榜返回前 N 只，默认 30
    """
    conn = _conn()
    try:
        # ── 1. 市场广度（走共享查询层）──
        b = _queries.fetch_market_breadth(conn, trade_date)
        breadth_stale = b is None
        if breadth_stale:
            b = _queries.fetch_market_breadth(conn, None)
        if b is None:
            return _error("无市场广度数据")

        effective_date = str(b["trade_date"])[:10]

        # ── 2. 获取前一日对比（走共享查询层）──
        prev_date = _queries.fetch_market_breadth_prev_date(conn, effective_date)
        pb = _queries.fetch_market_breadth(conn, prev_date) if prev_date else None
        if pb is None:
            pb = {}

        # ── 3. 4 栏风格诊断（走领域函数）──
        style_diag = detect(effective_date, conn)

        # ── 4. 运行评分引擎（走管线入口）──
        engine_output = run(conn, effective_date, top_n=top_n, min_amount=5000)

        # ── 5. 跨源交叉验证（走共享查询层）──
        kline_amount = _queries.fetch_kline_amount_sum(conn, effective_date)
        amount_divergence = abs(float(b["total_amount"]) - kline_amount) / kline_amount if kline_amount else 0

        # ── 6. 组装报告 ──
        diag_meta = engine_output.get("scorer_meta", {})
        sentiment = style_diag.get("sentiment", {})
        vg = style_diag.get("value_growth", {})
        sz = style_diag.get("size", {})
        sector = style_diag.get("sector_theme", {})
        dq = style_diag.get("data_quality", {})
        sp = engine_output.get("structural_polarization")

        # 跨栏矛盾检测（共享函数）
        contradictions = _detect_contradictions(
            style_diag, engine_output, amount_divergence,
            total_amount=float(b["total_amount"]), kline_amount=kline_amount,
        )
        sent_label = sentiment.get("label", "normal")

        data_warnings = []
        for key, info in dq.items():
            if info.get("status") == "stale":
                data_warnings.append({
                    "source": key,
                    "requested": info.get("requested"),
                    "available": info.get("latest_available"),
                })

        report = {
            "trade_date": effective_date,
            "data_freshness": {
                "breadth_date": effective_date,
                "breadth_stale": breadth_stale,
                "data_quality": b.get("data_quality", "unknown"),
                "source": b.get("source", "unknown"),
                "data_warnings": data_warnings,
            },
            "market_breadth": {
                "universe": int(b["universe_count"]),
                "up_ratio": round(float(b["up_ratio"]) * 100, 1),
                "down_ratio": round(float(b["down_ratio"]) * 100, 1),
                "median_return_1d": round(float(b["median_return_1d"]), 2),
                "median_return_5d": round(float(b["median_return_5d"]), 2),
                "above_ma20_ratio": round(float(b["above_ma20_ratio"]) * 100, 1),
                "new_high_20d": int(b["new_high_20d_count"]),
                "new_low_20d": int(b["new_low_20d_count"]),
                "limit_up": int(b.get("limit_up_count", 0)),
                "limit_down": int(b.get("limit_down_count", 0)),
                "total_amount_yi": round(float(b["total_amount"]) / 1e8, 2),
                "amount_pct_rank": round(float(b["amount_percentile_252d"]), 1),
                "amount_cross_validated": amount_divergence < 0.10,
                "amount_divergence_pct": round(amount_divergence * 100, 1),
                "prev_day": {
                    "up_ratio": round(float(pb.get("up_ratio", 0)) * 100, 1) if pb else None,
                    "amount_pct_rank": round(float(pb.get("amount_percentile_252d", 0)), 1) if pb else None,
                },
            },
            "style_diagnosis": {
                "dominant_style": style_diag.get("dominant_style"),
                "value_growth": {
                    "label": vg.get("label"),
                    "ratio": round(vg.get("ratio", 1), 3),
                    "short_term": st.get("label"),
                    "medium_term": mt.get("label"),
                    "confidence": round(vg.get("confidence", 0), 3),
                },
                "size": {
                    "label": sz.get("label"),
                    "large_ret_5d": round(sz.get("large_ret_5d", 0), 2),
                    "small_ret_5d": round(sz.get("small_ret_5d", 0), 2),
                },
                "sentiment": {
                    "label": sent_label,
                    "score": sentiment.get("score"),
                    "sub_label": sentiment.get("sub_label"),
                    "up_ratio": round(sentiment.get("up_ratio", 0) * 100, 1),
                    "amount_pct_rank": round(sentiment.get("amount_pct_rank", 0), 1),
                    "above_ma20_ratio": round(sentiment.get("above_ma20_ratio", 0) * 100, 1),
                    "new_high_20d": sentiment.get("new_high_20d_count", 0),
                    "new_low_20d": sentiment.get("new_low_20d_count", 0),
                    "context": sentiment.get("context", "broad"),
                },
                "sector_theme": {
                    "sector_bias": sector.get("sector_bias"),
                    "bias_score": sector.get("bias_score", 0),
                    "st_top_groups": sector.get("short_term", {}).get("top_groups", []),
                },
            },
            "scoring": {
                "total_stocks": diag_meta.get("total_stocks", 0),
                "value_avg_score": round(diag_meta.get("value_avg_score", 0), 2),
                "value_top_score": diag_meta.get("value_top_score", 0),
                "growth_avg_score": round(diag_meta.get("growth_avg_score", 0), 2),
                "growth_top_score": diag_meta.get("growth_top_score", 0),
                "value_rank_top5": _extract_top_stocks(engine_output.get("value_rank", ""), 5),
                "growth_rank_top5": _extract_top_stocks(engine_output.get("growth_rank", ""), 5),
            },
            "structural_polarization": sp,
            "contradictions": contradictions,
            "contradiction_count": len(contradictions),
        }

        report["assessment"] = _generate_assessment(report)

        return json.dumps(report, ensure_ascii=False, default=str)

    except Exception as e:
        return _error(f"analyze_market 失败: {e}")
    finally:
        conn.close()


def _extract_top_stocks(rank_data: Any, n: int) -> list[dict]:
    """从 rank DataFrame 中提取 top N 股票摘要。"""
    if rank_data is None or (hasattr(rank_data, "empty") and rank_data.empty):
        return []
    try:
        df = rank_data if isinstance(rank_data, pd.DataFrame) else pd.DataFrame()
        if df.empty:
            return []
        cols = [c for c in ["stock_code", "stock_name", "close", "value_score", "growth_score", "take_profit", "stop_loss"] if c in df.columns]
        return df[cols].head(n).to_dict(orient="records")
    except Exception:
        return []


def _generate_assessment(report: dict) -> dict:
    """基于 if/else 规则模板生成评估标签（state/confidence/suggestions）。非 LLM 合成。"""
    sentiment = report["style_diagnosis"]["sentiment"]
    breadth = report["market_breadth"]
    scoring = report["scoring"]
    contradictions = report["contradictions"]

    confidence_discounts = []
    if contradictions:
        confidence_discounts.append(f"{len(contradictions)} 个矛盾信号")
    if report["data_freshness"]["data_warnings"]:
        confidence_discounts.append("数据滞后")
    if not breadth["amount_cross_validated"]:
        confidence_discounts.append(f"成交额跨源验证差异 {breadth['amount_divergence_pct']}%")

    confidence = "高" if len(confidence_discounts) == 0 else \
                 "低" if len(confidence_discounts) >= 2 else "中"

    if sentiment["label"] == "ice":
        if any(c["type"] == "structural_polarization" for c in contradictions):
            state = "结构性分化（伪冰点）—— 多数股弱势但成长股技术形态强劲，非全面恐慌"
        else:
            state = "冰点 —— 市场情绪极度悲观，关注均值回归机会"
    elif sentiment["label"] == "fever":
        state = "过热 —— 市场情绪亢奋，注意风险控制"
    elif sentiment["score"] is not None and sentiment["score"] <= 40:
        state = "偏冷 —— 情绪偏低，可适度关注价值机会"
    elif sentiment["score"] is not None and sentiment["score"] >= 60:
        state = "偏暖 —— 情绪偏高，成长策略占优"
    else:
        state = "中性 —— 市场情绪平衡，无明确方向"

    suggestions = []
    if sentiment["label"] == "ice" and scoring["value_top_score"] >= 8:
        suggestions.append("价值网高分 + 冰点 = 关注超跌价值股均值回归")
    if scoring["growth_top_score"] >= 13:
        suggestions.append("成长网高分 = 强势成长股趋势延续概率大")
    if sentiment.get("context") == "structural":
        suggestions.append("结构性情绪 → 按板块分别判断，不宜统一覆写")
    if breadth["up_ratio"] < 30 and scoring["value_top_score"] >= 10:
        suggestions.append("普跌中价值高分 → 可能是恐慌性抛售后的黄金坑")

    return {
        "state": state,
        "confidence": confidence,
        "confidence_discounts": confidence_discounts,
        "suggestions": suggestions if suggestions else ["市场信号不明确，建议观望"],
    }
