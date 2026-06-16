# 市场引擎：风格检测 → 阈值调节 → 二元评分 → 漂移自检
from .market_engine import run, run_summary
from .index_style_detector import detect as detect_style
from .binary_scorer import score
from .threshold_regulator import regulate
from .threshold_monitor import monitor

# MCP Server 实例 — 惰性导入，避免提前加载 server 模块
# （让 __main__.py 有机会设置 MCP_OUTPUT_DIR 等环境变量）


def __getattr__(name):
    if name == "mcp":
        from .server import mcp as _mcp
        return _mcp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

