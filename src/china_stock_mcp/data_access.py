"""数据访问层 —— DuckDB 连接工厂与项目路径。

统一 DB_PATH、连接逻辑、项目根目录，避免多模块各自硬编码。
"""

import os
import warnings
from datetime import datetime

import duckdb

DEFAULT_DB_PATH = os.environ.get(
    "CHINA_STOCK_DB_PATH",
    "D:/Claude Code/shujukuguanli/data/shujukuguanli.duckdb",
)


def validate_trade_date(trade_date: str) -> str:
    """校验交易日格式为 YYYY-MM-DD，不合法时抛出 ValueError。"""
    try:
        datetime.strptime(trade_date, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"trade_date 格式必须为 YYYY-MM-DD，收到: {trade_date!r}")
    return trade_date


def get_conn(db_path: str | None = None, *, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """创建 DuckDB 连接。

    默认只读优先，被锁时降级为读写并发出警告。
    路径不存在时抛出 FileNotFoundError，防止静默创建空数据库。
    """
    path = db_path or DEFAULT_DB_PATH
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"数据库文件不存在: {path}\n"
            f"请设置环境变量 CHINA_STOCK_DB_PATH 指向正确路径，"
            f"或确认 DuckDB 文件已就位。"
        )
    if read_only:
        try:
            return duckdb.connect(path, read_only=True)
        except Exception:
            warnings.warn(f"DuckDB 只读连接失败，降级为读写模式: {path}", RuntimeWarning)
            return duckdb.connect(path, read_only=False)
    return duckdb.connect(path, read_only=False)


def get_project_root() -> str:
    """返回项目根目录（china-stock-mcp/）。

    优先使用环境变量 MCP_PROJECT_ROOT，
    fallback: 从 data_access.py 所在位置向上 2 级。
    """
    env = os.environ.get("MCP_PROJECT_ROOT")
    if env:
        return env
    return os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..")
    )
