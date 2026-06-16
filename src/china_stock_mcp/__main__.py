"""china-stock-mcp —— A 股量化筛选引擎。

用法:
  python -m china_stock_mcp 2026-06-09          # CLI 模式：跑管线 → 保存 dashboard
  python -m china_stock_mcp 2026-06-09 --json   # CLI 模式：JSON 输出
  python -m china_stock_mcp --mcp                # MCP stdio 模式（Agent 工具箱）
  python -m china_stock_mcp --mcp --http 8081    # MCP HTTP 模式
  python -m china_stock_mcp --serve 8080         # 静态文件服务器，服务 data/ 目录
  python -m china_stock_mcp backtest-record 2026-06-05   # 健仓：提取 top5
  python -m china_stock_mcp backtest-check 2026-06-10    # 盯市：比对止损止盈
  python -m china_stock_mcp backtest-summary              # 汇总：收益统计
  python -m china_stock_mcp backtest-closed               # 明细：已平仓列表
"""

import argparse
import json
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(
        description="china-stock-mcp A 股量化筛选引擎"
    )
    parser.add_argument(
        "trade_date",
        nargs="*",
        help="交易日 (YYYY-MM-DD) / 回测命令 (backtest-record DATE)（MCP 模式下可省略）",
    )
    parser.add_argument(
        "--mcp", action="store_true",
        help="以 MCP Server 模式启动（默认 stdio）",
    )
    parser.add_argument(
        "--http", type=int, default=None,
        help="MCP HTTP 模式端口号（需配合 --mcp 使用）",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="CLI 模式：以 JSON 格式输出",
    )
    parser.add_argument(
        "--top-n", type=int, default=30,
        help="每榜返回前 N 只 (默认 30)",
    )
    parser.add_argument(
        "--no-regulation", action="store_true",
        help="禁用阈值调节",
    )
    parser.add_argument(
        "--no-monitor", action="store_true",
        help="禁用阈值漂移自检",
    )
    parser.add_argument(
        "--db", default=None,
        help="DuckDB 数据库路径",
    )
    parser.add_argument(
        "--serve", type=int, default=None, metavar="PORT",
        help="静态文件服务器模式：服务 data/ 目录，供 UI 静态读取（不触发管线重跑）",
    )

    args = parser.parse_args()

    # ── MCP Server 模式 ──
    if args.mcp:
        from .server import mcp
        if args.http:
            print(f"MCP 服务器 HTTP 模式启动: http://0.0.0.0:{args.http}")
            mcp.run(transport="http", host="0.0.0.0", port=args.http)
        else:
            print("MCP 服务器 stdio 模式启动")
            mcp.run(transport="stdio")
        return

    # ── 静态文件服务器模式 ──
    if args.serve:
        import http.server
        import socketserver
        if "MCP_PROJECT_ROOT" not in os.environ:
            d = os.getcwd()
            for _ in range(5):
                if os.path.isdir(os.path.join(d, "china-stock-mcp", "src", "china_stock_mcp")):
                    os.environ["MCP_PROJECT_ROOT"] = os.path.join(d, "china-stock-mcp")
                    break
                d = os.path.dirname(d)
        from .data_access import get_project_root
        data_dir = Path(get_project_root()) / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.chdir(str(data_dir))
        handler = http.server.SimpleHTTPRequestHandler
        with socketserver.TCPServer(("", args.serve), handler) as httpd:
            print(f"静态文件服务器启动: http://0.0.0.0:{args.serve}")
            print(f"服务目录: {data_dir}")
            print(f"UI 读取地址: http://localhost:{args.serve}/dashboard_latest.json")
            httpd.serve_forever()
        return

    # ── 回测模式 ──
    if args.trade_date and args.trade_date[0].startswith("backtest-"):
        # 确保路径正确
        if "MCP_PROJECT_ROOT" not in os.environ:
            d = os.getcwd()
            for _ in range(5):
                if os.path.isdir(os.path.join(d, "china-stock-mcp", "src", "china_stock_mcp")):
                    os.environ["MCP_PROJECT_ROOT"] = os.path.join(d, "china-stock-mcp")
                    break
                d = os.path.dirname(d)
        # MCP_OUTPUT_DIR 不设置时，backtest_tracker 使用 dirname(project_root)/output

        cmd = args.trade_date[0]
        if cmd == "backtest-summary":
            from .backtest_tracker import print_summary
            print_summary()
            return
        if cmd == "backtest-closed":
            from .backtest_tracker import print_closed
            print_closed()
            return
        if len(args.trade_date) < 2:
            print(f"用法: python -m china_stock_mcp {cmd} YYYY-MM-DD", file=sys.stderr)
            return
        backtest_date = args.trade_date[1]
        from .backtest_tracker import record, check as backtest_check
        if cmd == "backtest-record":
            record(backtest_date)
        elif cmd == "backtest-check":
            backtest_check(backtest_date)
        return

    # ── CLI 模式 ──
    if not args.trade_date:
        parser.error("CLI 模式需要指定 trade_date，或使用 --mcp 启动 MCP 模式")

    trade_date = args.trade_date[0]

    # 确保路径正确（安装包 vs 源码兼容）：从 CWD 向上查找项目根
    if "MCP_PROJECT_ROOT" not in os.environ:
        d = os.getcwd()
        for _ in range(5):
            if os.path.isdir(os.path.join(d, "src", "china_stock_mcp")):
                os.environ["MCP_PROJECT_ROOT"] = d
                break
            d = os.path.dirname(d)
    from .server import get_dashboard

    # get_dashboard 内部调用 _save_dashboard_file，自动写入：
    #   - MCP_OUTPUT_DIR/dashboard_{date}.json（默认 mcp/output/，UI sync 读取路径）
    #   - data/dashboard_latest.json（静态文件服务器）
    result = get_dashboard(trade_date)
    data = json.loads(result)
    trade_date = data.get("trade_date", trade_date)

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    else:
        m = data.get("rankings", {}).get("meta", {})
        header = data.get("header", {})
        h = data.get("sector_heat", [])
        print(f"交易日: {data.get('trade_date')}")
        print(f"风格: {header.get('dominant_style')}  情绪: {header.get('sentiment_label')} {header.get('sentiment_score')}")
        print(f"置信度: {header.get('confidence')}  状态: {header.get('market_state')}")
        print(f"价值榜: {m.get('value_top_score', 0)}分 top, 成长榜: {m.get('growth_top_score', 0)}分 top")
        print(f"全市场: {m.get('total_stocks', 0)}只  价值均分: {m.get('value_avg_score', 0)}  成长均分: {m.get('growth_avg_score', 0)}")
        print(f"行业热点 top3: {', '.join(s['sector_name'] for s in h[:3]) if h else '无'}")
        print(f"矛盾信号: {len(data.get('contradictions', []))} 个")


if __name__ == "__main__":
    main()
