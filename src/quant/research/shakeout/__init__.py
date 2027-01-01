"""limit_up_shakeout（涨停洗盘）策略研究包。

目录分工：
- returns：公共数据加载、二次筛选与现金逐笔回测
- compound：单账户复利回测
- live_compound：实盘 A/B 组共享资金复利回测
- live：A/B 分组与实盘模拟规则（实盘卡与回测共用）
- board / hf：信号日炸板五分钟核验与 Hugging Face 备用行情
- exits / account / charts：止盈分档、账户模型与图表
- events / search / diagnostics / forward / forward_checks：事件研究与稳健性复核
- tools：专项分析、网格搜索与组合研究入口

统一入口：
    uv run python -m quant.research.shakeout --help
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
