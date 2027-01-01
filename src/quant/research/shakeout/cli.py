"""涨停洗盘研究统一命令行入口。"""
from __future__ import annotations

import importlib
import os
import sys

from . import PROJECT_ROOT

COMMANDS: dict[str, tuple[str, str]] = {
    "returns": ("quant.research.shakeout.returns", "现金逐笔回测（limit_up_shakeout 二次筛选）"),
    "compound": ("quant.research.shakeout.compound", "单账户复利回测"),
    "live": ("quant.research.shakeout.live_compound", "实盘 A+B 共享资金复利回测"),
    "board-break-stats": ("quant.research.shakeout.tools.board_break_stats", "炸板对收益影响统计"),
    "capital-cycle": ("quant.research.shakeout.tools.capital_cycle", "固定每日投入滚动组合"),
    "cash-grid": ("quant.research.shakeout.tools.cash_grid_search", "止盈分档/低开/支撑现金网格"),
    "param-grid": ("quant.research.shakeout.tools.param_grid", "参数网格搜索"),
    "portfolio-sim": ("quant.research.shakeout.tools.portfolio_sim", "账户组合约束回测"),
    "t1-stats": ("quant.research.shakeout.tools.t1_stats", "T+1 开盘/最低价分布（有支撑）"),
    "t1-open-low-dist": ("quant.research.shakeout.tools.t1_open_low_dist", "T+1 开盘-最低价分布（全部命中）"),
    "analyze-cash-trades": ("quant.research.shakeout.tools.analyze_cash_trades", "分析 cash_trades.csv"),
    "analyze-index-effect": ("quant.research.shakeout.tools.analyze_index_effect", "指数表现对逐笔收益影响"),
    "analyze-limit-volume": ("quant.research.shakeout.tools.analyze_limit_volume", "涨停日一字板/量比分析"),
    "evaluate-robustness": ("quant.research.shakeout.tools.evaluate_robustness", "参数稳健性研究"),
    "explore": ("quant.research.shakeout.tools.explore", "事件研究二次筛选探索"),
    "forward-check": ("quant.research.shakeout.tools.forward_check", "事件快照参数复核"),
    "study-tianlong": ("quant.research.shakeout.tools.study_tianlong", "天龙股份个案研究"),
    "summarize-robustness": ("quant.research.shakeout.tools.summarize_robustness", "基准逐笔结果离线复核"),
}


def _help() -> str:
    width = max(len(name) for name in COMMANDS)
    lines = [
        "用法：uv run python -m quant.research.shakeout <子命令> [参数...]",
        "",
        "子命令：",
    ]
    lines.extend(f"  {name:<{width}}  {desc}" for name, (_, desc) in COMMANDS.items())
    lines.extend([
        "",
        "各子命令的完整参数可加 --help 查看，例如：",
        "  uv run python -m quant.research.shakeout returns --help",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(_help())
        return 0
    command = args[0]
    if command not in COMMANDS:
        print(f"未知子命令：{command}\n\n{_help()}", file=sys.stderr)
        return 2
    module_name, _ = COMMANDS[command]
    os.chdir(PROJECT_ROOT)
    module = importlib.import_module(module_name)
    old_argv = sys.argv
    sys.argv = [f"python -m quant.research.shakeout {command}", *args[1:]]
    try:
        result = module.main()
    finally:
        sys.argv = old_argv
    return 0 if result is None else int(result)


if __name__ == "__main__":
    raise SystemExit(main())
