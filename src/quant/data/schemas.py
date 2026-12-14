from __future__ import annotations

from dataclasses import dataclass

from quant.data import db


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    ddl: str
    date_column: str | None = "trade_date"


TABLES: dict[str, TableSpec] = {
    "stock_basic": TableSpec(
        name="stock_basic",
        columns=("ts_code", "symbol", "name", "area", "industry", "market",
                 "exchange", "list_status", "list_date", "delist_date", "is_hs"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS stock_basic (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  symbol VARCHAR(10) NOT NULL COMMENT '股票代码',
  name VARCHAR(32) NOT NULL COMMENT '名称',
  area VARCHAR(16) COMMENT '地域',
  industry VARCHAR(32) COMMENT '行业',
  market VARCHAR(16) COMMENT '市场(主板/创业板/科创板/北交所)',
  exchange VARCHAR(8) COMMENT '交易所',
  list_status CHAR(1) COMMENT 'L上市 D退市 P暂停',
  list_date CHAR(8) COMMENT '上市日期',
  delist_date CHAR(8) COMMENT '退市日期',
  is_hs CHAR(1) COMMENT '是否沪深港通标的',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股票基础信息'
""",
    ),
    "trade_cal": TableSpec(
        name="trade_cal",
        columns=("exchange", "cal_date", "is_open", "pretrade_date"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS trade_cal (
  exchange VARCHAR(8) NOT NULL COMMENT '交易所',
  cal_date CHAR(8) NOT NULL COMMENT '日历日期',
  is_open TINYINT NOT NULL COMMENT '是否交易 1开市 0休市',
  pretrade_date CHAR(8) COMMENT '上一个交易日',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (exchange, cal_date),
  KEY idx_cal_date (cal_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='交易日历'
""",
    ),
    "daily": TableSpec(
        name="daily",
        columns=("ts_code", "trade_date", "open", "high", "low", "close",
                 "pre_close", "change", "pct_chg", "vol", "amount"),
        ddl="""
CREATE TABLE IF NOT EXISTS daily (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  open DECIMAL(12,4) COMMENT '开盘价',
  high DECIMAL(12,4) COMMENT '最高价',
  low DECIMAL(12,4) COMMENT '最低价',
  close DECIMAL(12,4) COMMENT '收盘价',
  pre_close DECIMAL(12,4) COMMENT '昨收价',
  `change` DECIMAL(12,4) COMMENT '涨跌额',
  pct_chg DECIMAL(10,4) COMMENT '涨跌幅%',
  vol DECIMAL(20,2) COMMENT '成交量(手)',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='日线行情'
""",
    ),
    "adj_factor": TableSpec(
        name="adj_factor",
        columns=("ts_code", "trade_date", "adj_factor"),
        ddl="""
CREATE TABLE IF NOT EXISTS adj_factor (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  adj_factor DECIMAL(20,8) COMMENT '复权因子',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='复权因子'
""",
    ),
    "daily_basic": TableSpec(
        name="daily_basic",
        columns=("ts_code", "trade_date", "turnover_rate", "turnover_rate_f",
                 "volume_ratio", "pe", "pe_ttm", "pb", "ps", "ps_ttm",
                 "dv_ratio", "dv_ttm", "total_share", "float_share",
                 "free_share", "total_mv", "circ_mv", "limit_status"),
        ddl="""
CREATE TABLE IF NOT EXISTS daily_basic (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  turnover_rate DECIMAL(16,6) COMMENT '换手率%',
  turnover_rate_f DECIMAL(16,6) COMMENT '自由流通换手率%',
  volume_ratio DECIMAL(16,6) COMMENT '量比',
  pe DECIMAL(16,6) COMMENT '市盈率',
  pe_ttm DECIMAL(16,6) COMMENT '市盈率TTM',
  pb DECIMAL(16,6) COMMENT '市净率',
  ps DECIMAL(16,6) COMMENT '市销率',
  ps_ttm DECIMAL(16,6) COMMENT '市销率TTM',
  dv_ratio DECIMAL(16,6) COMMENT '股息率%',
  dv_ttm DECIMAL(16,6) COMMENT '股息率TTM%',
  total_share DECIMAL(20,4) COMMENT '总股本(万股)',
  float_share DECIMAL(20,4) COMMENT '流通股本(万股)',
  free_share DECIMAL(20,4) COMMENT '自由流通股本(万股)',
  total_mv DECIMAL(20,4) COMMENT '总市值(万元)',
  circ_mv DECIMAL(20,4) COMMENT '流通市值(万元)',
  limit_status INT NULL COMMENT '收盘涨跌状态：0平盘,1涨,2涨停,3一字涨停,4跌,5跌停,6一字跌停',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='每日指标'
""",
    ),
    "suspend_d": TableSpec(
        name="suspend_d",
        columns=("ts_code", "trade_date", "suspend_timing", "suspend_type"),
        ddl="""
CREATE TABLE IF NOT EXISTS suspend_d (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  suspend_timing VARCHAR(255) NOT NULL DEFAULT '' COMMENT '日内停牌时段',
  suspend_type VARCHAR(8) NOT NULL DEFAULT '' COMMENT 'S停牌 R复牌',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date, suspend_type, suspend_timing),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='每日停牌信息'
""",
    ),
    "stk_limit": TableSpec(
        name="stk_limit",
        columns=("ts_code", "trade_date", "up_limit", "down_limit"),
        ddl="""
CREATE TABLE IF NOT EXISTS stk_limit (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  up_limit DECIMAL(12,4) COMMENT '涨停价',
  down_limit DECIMAL(12,4) COMMENT '跌停价',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='每日涨跌停价格'
""",
    ),
    "index_daily": TableSpec(
        name="index_daily",
        columns=("ts_code", "trade_date", "open", "high", "low", "close",
                 "pre_close", "change", "pct_chg", "vol", "amount"),
        ddl="""
CREATE TABLE IF NOT EXISTS index_daily (
  ts_code VARCHAR(12) NOT NULL COMMENT '指数代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  open DECIMAL(12,4) COMMENT '开盘点位',
  high DECIMAL(12,4) COMMENT '最高点位',
  low DECIMAL(12,4) COMMENT '最低点位',
  close DECIMAL(12,4) COMMENT '收盘点位',
  pre_close DECIMAL(12,4) COMMENT '昨收点位',
  `change` DECIMAL(12,4) COMMENT '涨跌点位',
  pct_chg DECIMAL(10,4) COMMENT '涨跌幅%',
  vol DECIMAL(20,2) COMMENT '成交量(手)',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='指数日线'
""",
    ),
    "namechange": TableSpec(
        name="namechange",
        columns=("ts_code", "name", "start_date", "end_date", "ann_date",
                 "change_reason"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS namechange (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  name VARCHAR(32) NOT NULL COMMENT '证券名称',
  start_date CHAR(8) COMMENT '开始日期',
  end_date CHAR(8) COMMENT '结束日期',
  ann_date CHAR(8) COMMENT '公告日期',
  change_reason VARCHAR(255) COMMENT '变更原因',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, start_date),
  KEY idx_start_date (start_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股票名称变更'
""",
    ),
    "stock_company": TableSpec(
        name="stock_company",
        columns=("ts_code", "com_name", "com_id", "exchange", "chairman",
                 "manager", "secretary", "reg_capital", "setup_date",
                 "province", "city", "introduction", "website", "email",
                 "office", "employees", "main_business", "business_scope"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS stock_company (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  com_name VARCHAR(64) COMMENT '公司名称',
  com_id VARCHAR(32) COMMENT '统一社会信用代码',
  exchange VARCHAR(8) COMMENT '交易所',
  chairman VARCHAR(64) COMMENT '董事长',
  manager VARCHAR(64) COMMENT '总经理',
  secretary VARCHAR(64) COMMENT '董秘',
  reg_capital DECIMAL(20,4) COMMENT '注册资本(万元)',
  setup_date CHAR(8) COMMENT '注册日期',
  province VARCHAR(32) COMMENT '省份',
  city VARCHAR(32) COMMENT '城市',
  introduction MEDIUMTEXT COMMENT '公司介绍',
  website VARCHAR(128) COMMENT '公司主页',
  email VARCHAR(128) COMMENT '电子邮件',
  office VARCHAR(128) COMMENT '办公室',
  employees INT COMMENT '员工人数',
  main_business MEDIUMTEXT COMMENT '主要业务及产品',
  business_scope MEDIUMTEXT COMMENT '经营范围',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='上市公司基本信息'
""",
    ),
    "new_share": TableSpec(
        name="new_share",
        columns=("ts_code", "sub_code", "name", "ipo_date", "issue_date",
                 "amount", "market_amount", "price", "pe", "limit_amount",
                 "funds", "ballot"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS new_share (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  sub_code VARCHAR(10) COMMENT '申购代码',
  name VARCHAR(32) COMMENT '股票名称',
  ipo_date CHAR(8) COMMENT '上网发行日期',
  issue_date CHAR(8) COMMENT '上市日期',
  amount DECIMAL(20,4) COMMENT '发行总量(万股)',
  market_amount DECIMAL(20,4) COMMENT '上网发行总量(万股)',
  price DECIMAL(12,4) COMMENT '发行价格',
  pe DECIMAL(16,6) COMMENT '发行市盈率',
  limit_amount DECIMAL(20,4) COMMENT '个人申购上限(万股)',
  funds DECIMAL(20,4) COMMENT '募集资金(亿元)',
  ballot DECIMAL(12,6) COMMENT '中签率',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='IPO新股列表'
""",
    ),
    "stk_holdertrade": TableSpec(
        name="stk_holdertrade",
        columns=("ts_code", "ann_date", "holder_name", "holder_type", "in_de",
                 "change_vol", "change_ratio", "after_share", "after_ratio",
                 "avg_price", "total_share", "begin_date", "close_date"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS stk_holdertrade (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  ann_date CHAR(8) NOT NULL COMMENT '公告日期',
  holder_name VARCHAR(255) NOT NULL COMMENT '股东名称',
  holder_type CHAR(2) COMMENT '股东类型G高管P个人C公司',
  in_de CHAR(2) NOT NULL COMMENT '增减持类型IN增持DE减持',
  change_vol DECIMAL(20,4) NOT NULL COMMENT '变动数量(万股)',
  change_ratio DECIMAL(12,4) COMMENT '占流通比例%',
  after_share DECIMAL(20,4) COMMENT '变动后持股(万股)',
  after_ratio DECIMAL(12,4) COMMENT '变动后占流通比例%',
  avg_price DECIMAL(12,4) COMMENT '平均价格',
  total_share DECIMAL(20,4) COMMENT '持股总数(万股)',
  begin_date CHAR(8) COMMENT '增减持开始日期',
  close_date CHAR(8) COMMENT '增减持结束日期',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (ts_code, ann_date, holder_name, in_de, change_vol),
  KEY idx_ann_date (ann_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股东增减持'
""",
    ),
    "ingest_log": TableSpec(
        name="ingest_log",
        columns=("task_name", "last_trade_date"),
        date_column=None,
        ddl="""
CREATE TABLE IF NOT EXISTS ingest_log (
  task_name VARCHAR(32) NOT NULL COMMENT '任务名(表名)',
  last_trade_date CHAR(8) COMMENT '已入库最大日期',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (task_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='入库水位线'
""",
    ),
}


HIT_STRATEGIES: tuple[str, ...] = (
    "ma_volume", "turtle_trade", "high_tight_flag", "limit_up_shakeout",
    "uptrend_limit_down", "rps_breakout", "rise_shrink_pullback",
    "limit_up_tight_breakout", "resistance_breakout", "limit_up_pullback",
    "limit_up_cluster",
)

HIT_COLUMNS: tuple[str, ...] = (
    "ts_code", "trade_date", "rank", "name", "industry", "close",
    "raw_close", "amount", "score", "prev_hit", "hit_3d", "hit_5d",
    "hit_10d", "streak", "params",
)

# 已有 hit 表补齐新列用（按交易日历回看，不含当日；streak 含当日）。
HIT_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("industry", "VARCHAR(32) COMMENT '所属行业(入库时快照)' AFTER `name`"),
    ("prev_hit", "TINYINT NOT NULL DEFAULT 0 COMMENT '上一交易日同策略是否命中' AFTER `score`"),
    ("hit_3d", "INT NOT NULL DEFAULT 0 COMMENT '前3个交易日同策略命中天数' AFTER `prev_hit`"),
    ("hit_5d", "INT NOT NULL DEFAULT 0 COMMENT '前5个交易日同策略命中天数' AFTER `hit_3d`"),
    ("hit_10d", "INT NOT NULL DEFAULT 0 COMMENT '前10个交易日同策略命中天数' AFTER `hit_5d`"),
    ("streak", "INT NOT NULL DEFAULT 0 COMMENT '同策略连续命中天数(含当日)' AFTER `hit_10d`"),
)


def hit_table_name(strategy: str) -> str:
    return f"hit_{strategy}"


def _hit_ddl(table: str, strategy: str) -> str:
    return f"""
CREATE TABLE IF NOT EXISTS `{table}` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '信号日期',
  `rank` INT COMMENT '当日命中排名(按score降序)',
  name VARCHAR(32) COMMENT '股票名称(入库时快照)',
  industry VARCHAR(32) COMMENT '所属行业(入库时快照)',
  close DECIMAL(12,4) COMMENT '后复权收盘价',
  raw_close DECIMAL(12,4) COMMENT '不复权收盘价',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  score DECIMAL(20,6) COMMENT '排序分(该策略口径)',
  prev_hit TINYINT NOT NULL DEFAULT 0 COMMENT '上一交易日同策略是否命中',
  hit_3d INT NOT NULL DEFAULT 0 COMMENT '前3个交易日同策略命中天数',
  hit_5d INT NOT NULL DEFAULT 0 COMMENT '前5个交易日同策略命中天数',
  hit_10d INT NOT NULL DEFAULT 0 COMMENT '前10个交易日同策略命中天数',
  streak INT NOT NULL DEFAULT 0 COMMENT '同策略连续命中天数(含当日)',
  params VARCHAR(512) COMMENT '策略参数JSON快照',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '首次入库时间',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='{strategy}历史命中'
"""


RESISTANCE_BREAKOUT_HIT_COLUMNS: tuple[str, ...] = (
    "ts_code", "trade_date", "rank", "name", "industry", "close",
    "raw_close", "amount", "params", "peak_days", "range_pct",
    "change_pct", "volume_ratio", "is_ma_bullish", "market_cap",
)

LIMIT_UP_PULLBACK_HIT_COLUMNS: tuple[str, ...] = (
    "ts_code", "trade_date", "rank", "name", "industry", "close",
    "raw_close", "amount", "params", "trading_days_since_limit_up",
    "limit_up_day_volume_ratio", "selection_day_rise",
    "selection_day_volume_ratio", "is_over_ma5",
    "market_capitalization", "pullback_range",
)

LIMIT_UP_SHAKEOUT_HIT_COLUMNS: tuple[str, ...] = (
    # 基本信息
    "ts_code", "trade_date", "rank", "name", "industry",
    "market_capitalization",
    # 信号日
    "close", "raw_close", "close_retreat_pct", "change_pct",
    "high_open_pct", "turnover_rate", "signal_day_amt",
    # 涨停日
    "limit_up_day_amt", "limit_up_day_turnover_rate",
    "limit_up_day_body_gain_pct",
    # 信号日与涨停日的关系
    "volume_ratio", "amount_ratio", "low_break_pre_close_pct",
    # 元数据
    "params",
)

# 新策略默认走 HIT_COLUMNS；只有用户明确要求重新设计字段时，
# 才把表登记到这里并补充专用 DDL。
CUSTOM_HIT_COLUMNS: dict[str, tuple[str, ...]] = {
    "hit_resistance_breakout": RESISTANCE_BREAKOUT_HIT_COLUMNS,
    "hit_limit_up_pullback": LIMIT_UP_PULLBACK_HIT_COLUMNS,
    "hit_limit_up_shakeout": LIMIT_UP_SHAKEOUT_HIT_COLUMNS,
}


def _resistance_breakout_hit_ddl() -> str:
    return """
CREATE TABLE IF NOT EXISTS `hit_resistance_breakout` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '信号日期',
  `rank` INT COMMENT '当日命中排名(按change_pct降序)',
  name VARCHAR(32) COMMENT '股票名称(入库时快照)',
  industry VARCHAR(32) COMMENT '所属行业(入库时快照)',
  close DECIMAL(12,4) COMMENT '后复权收盘价',
  raw_close DECIMAL(12,4) COMMENT '不复权收盘价',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  params VARCHAR(512) COMMENT '策略参数JSON快照',
  peak_days INT COMMENT '平台最高点距今交易日数',
  range_pct DECIMAL(16,6) COMMENT '平台振幅(%)',
  change_pct DECIMAL(16,6) COMMENT '信号日涨幅(%)',
  volume_ratio DECIMAL(16,6) COMMENT '信号日量/前volume_ma_period日均量',
  is_ma_bullish VARCHAR(2) NOT NULL DEFAULT '否' COMMENT '是否均线多头排列(是/否)',
  market_cap DECIMAL(20,4) COMMENT '今日流通市值(亿元)',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='resistance_breakout历史命中'
"""


def _limit_up_pullback_hit_ddl() -> str:
    return """
CREATE TABLE IF NOT EXISTS `hit_limit_up_pullback` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '信号日期',
  `rank` INT COMMENT '当日命中排名(按selection_day_volume_ratio降序)',
  name VARCHAR(32) COMMENT '股票名称(入库时快照)',
  industry VARCHAR(32) COMMENT '所属行业(入库时快照)',
  close DECIMAL(12,4) COMMENT '后复权收盘价',
  raw_close DECIMAL(12,4) COMMENT '不复权收盘价',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  params VARCHAR(512) COMMENT '策略参数JSON快照',
  trading_days_since_limit_up INT COMMENT '找到的涨停距今天数(昨天涨停=1)',
  limit_up_day_volume_ratio DECIMAL(16,6) COMMENT '涨停日量/前5日均量',
  selection_day_rise DECIMAL(16,6) COMMENT '信号日涨幅(%)',
  selection_day_volume_ratio DECIMAL(16,6) COMMENT '信号日量/前5日均量(不含今日)',
  is_over_ma5 VARCHAR(2) NOT NULL DEFAULT '否' COMMENT '信号日是否站上MA5(是/否)',
  market_capitalization DECIMAL(20,4) COMMENT '信号日流通市值(亿元)',
  pullback_range DECIMAL(16,6) COMMENT '回调窗口最高到最低回撤比例',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='limit_up_pullback历史命中'
"""


def _limit_up_shakeout_hit_ddl() -> str:
    return """
CREATE TABLE IF NOT EXISTS `hit_limit_up_shakeout` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '信号日期',
  `rank` INT COMMENT '当日命中排名(按signal_day_amt降序)',
  name VARCHAR(32) COMMENT '股票名称(入库时快照)',
  industry VARCHAR(32) COMMENT '所属行业(入库时快照)',
  market_capitalization DECIMAL(20,4) COMMENT '信号日收盘流通市值(亿元)',
  close DECIMAL(12,4) COMMENT '信号日后复权收盘价',
  raw_close DECIMAL(12,4) COMMENT '信号日不复权收盘价',
  close_retreat_pct DECIMAL(16,6) COMMENT '收盘较开盘回落幅度(%),收盘>=开盘记0',
  change_pct DECIMAL(16,6) COMMENT '信号日涨幅(%),按raw_close/raw_pre_close计算',
  high_open_pct DECIMAL(16,6) COMMENT '信号日高开幅度(%),按raw_open/raw_pre_close计算',
  turnover_rate DECIMAL(16,6) COMMENT '信号日换手率(%)',
  signal_day_amt DECIMAL(20,4) COMMENT '信号日成交额(亿元)',
  limit_up_day_amt DECIMAL(20,4) COMMENT '涨停日成交额(亿元)',
  limit_up_day_turnover_rate DECIMAL(16,6) COMMENT '涨停日换手率(%)',
  limit_up_day_body_gain_pct DECIMAL(16,6) COMMENT '涨停日实体涨幅(%),(close-open)/open',
  volume_ratio DECIMAL(16,6) COMMENT '信号日量/涨停日量(成交量倍数)',
  amount_ratio DECIMAL(16,6) COMMENT '信号日成交额/涨停日成交额(成交额倍数)',
  low_break_pre_close_pct DECIMAL(16,6) COMMENT '信号日最低价刺破昨收幅度(%),未刺破记0;除权日按交易所除权后昨收',
  params VARCHAR(512) COMMENT '策略参数JSON快照',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '首次入库时间',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='limit_up_shakeout历史命中'
"""


CUSTOM_HIT_DDL = {
    "hit_resistance_breakout": _resistance_breakout_hit_ddl,
    "hit_limit_up_pullback": _limit_up_pullback_hit_ddl,
    "hit_limit_up_shakeout": _limit_up_shakeout_hit_ddl,
}


def hit_amount_select(table: str, alias: str = "amount") -> str:
    """返回命中表的成交额 SELECT 表达式，统一换算为千元。

    通用命中表用 amount(千元)；hit_limit_up_shakeout 用 signal_day_amt(亿元)，
    这里统一乘 100000 转回千元，保证推荐/通知跨策略排序口径一致。
    """
    columns = columns_of(table)
    if "amount" in columns:
        return f"`amount` AS `{alias}`"
    if "signal_day_amt" in columns:
        return f"(`signal_day_amt` * 100000) AS `{alias}`"
    raise ValueError(f"命中表没有成交额列：{table}")


def _hit_table_spec(strategy: str) -> TableSpec:
    table = hit_table_name(strategy)
    custom_columns = CUSTOM_HIT_COLUMNS.get(table)
    if custom_columns is not None:
        ddl_func = CUSTOM_HIT_DDL.get(table)
        if ddl_func is None:
            raise ValueError(f"自定义命中表缺少 DDL：{table}")
        return TableSpec(
            name=table,
            columns=custom_columns,
            ddl=ddl_func(),
            date_column="trade_date",
        )
    return TableSpec(
        name=table,
        columns=HIT_COLUMNS,
        ddl=_hit_ddl(table, strategy),
        date_column="trade_date",
    )


# 派生的策略命中表：不参与 Tushare 抓取、缓存镜像与夜间重建清空。
HIT_TABLES: dict[str, TableSpec] = {
    hit_table_name(strategy): _hit_table_spec(strategy)
    for strategy in HIT_STRATEGIES
}


LIMIT_COLUMNS: tuple[str, ...] = (
    "ts_code", "trade_date", "name", "industry",
    "raw_open", "raw_high", "raw_low", "raw_close", "raw_pre_close",
    "pct_chg", "limit_price", "amount", "vol", "turnover_rate",
    "circ_mv", "total_mv", "is_one_word", "streak",
)

LIMIT_DIRECTIONS: tuple[tuple[str, str], ...] = (
    ("limit_up_daily", "up"),
    ("limit_down_daily", "down"),
)


# 连板梯队统计表：limit_up_daily 的派生视图，只记收盘 2 连板及以上，
# 超过 10 板按 10 记（真实连板数保留在 limit_up_daily.streak）。
LIMIT_STREAK_TABLE = "limit_up_streak_daily"

LIMIT_STREAK_COLUMNS: tuple[str, ...] = (
    "ts_code", "trade_date", "streak", "name", "industry",
    "raw_close", "pct_chg", "amount", "vol", "turnover_rate",
    "circ_mv", "is_one_word",
)


def _limit_streak_ddl() -> str:
    return """
CREATE TABLE IF NOT EXISTS `limit_up_streak_daily` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  streak INT NOT NULL COMMENT '连续涨停交易日数(含当日),2-10,超过10板按10记',
  name VARCHAR(32) COMMENT '股票名称(回填时快照)',
  industry VARCHAR(32) COMMENT '所属行业(回填时快照)',
  raw_close DECIMAL(12,4) NOT NULL COMMENT '不复权收盘价',
  pct_chg DECIMAL(10,4) COMMENT '涨跌幅%',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  vol DECIMAL(20,2) COMMENT '成交量(手)',
  turnover_rate DECIMAL(16,6) COMMENT '换手率%',
  circ_mv DECIMAL(20,4) COMMENT '流通市值(万元)',
  is_one_word TINYINT NOT NULL DEFAULT 0 COMMENT '是否一字涨停(开盘至收盘全天封死)',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '首次入库时间',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='主板连板梯队(收盘2连板及以上,超10板按10记)'
"""


def _limit_ddl(table: str, direction: str) -> str:
    if direction not in ("up", "down"):
        raise ValueError(f"未知涨跌停方向：{direction}")
    up = direction == "up"
    limit_comment = "涨停价" if up else "跌停价"
    one_word_comment = ("是否一字涨停(开盘至收盘全天封死)" if up
                        else "是否一字跌停(开盘至收盘全天封死)")
    streak_comment = ("连续涨停交易日数(含当日)" if up
                      else "连续跌停交易日数(含当日)")
    table_comment = (f"主板{'涨停' if up else '跌停'}股"
                     "(收盘封板，非ST，上市满60个交易日)")
    return f"""
CREATE TABLE IF NOT EXISTS `{table}` (
  ts_code VARCHAR(12) NOT NULL COMMENT 'TS代码',
  trade_date CHAR(8) NOT NULL COMMENT '交易日期',
  name VARCHAR(32) COMMENT '股票名称(回填时快照)',
  industry VARCHAR(32) COMMENT '所属行业(回填时快照)',
  raw_open DECIMAL(12,4) COMMENT '不复权开盘价',
  raw_high DECIMAL(12,4) COMMENT '不复权最高价',
  raw_low DECIMAL(12,4) COMMENT '不复权最低价',
  raw_close DECIMAL(12,4) NOT NULL COMMENT '不复权收盘价',
  raw_pre_close DECIMAL(12,4) COMMENT '交易所除权后昨收价',
  pct_chg DECIMAL(10,4) COMMENT '涨跌幅%',
  limit_price DECIMAL(12,4) NOT NULL COMMENT '{limit_comment}',
  amount DECIMAL(20,4) COMMENT '成交额(千元)',
  vol DECIMAL(20,2) COMMENT '成交量(手)',
  turnover_rate DECIMAL(16,6) COMMENT '换手率%',
  circ_mv DECIMAL(20,4) COMMENT '流通市值(万元)',
  total_mv DECIMAL(20,4) COMMENT '总市值(万元)',
  is_one_word TINYINT NOT NULL DEFAULT 0 COMMENT '{one_word_comment}',
  streak INT NOT NULL DEFAULT 1 COMMENT '{streak_comment}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '首次入库时间',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (ts_code, trade_date),
  KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='{table_comment}'
"""


# 由行情推导的派生表：不参与 Tushare 抓取、Parquet 缓存镜像与夜间重建清空。
LIMIT_TABLES: dict[str, TableSpec] = {
    table: TableSpec(
        name=table,
        columns=LIMIT_COLUMNS,
        ddl=_limit_ddl(table, direction),
        date_column="trade_date",
    )
    for table, direction in LIMIT_DIRECTIONS
}
LIMIT_TABLES[LIMIT_STREAK_TABLE] = TableSpec(
    name=LIMIT_STREAK_TABLE,
    columns=LIMIT_STREAK_COLUMNS,
    ddl=_limit_streak_ddl(),
    date_column="trade_date",
)

def columns_of(table: str) -> list[str]:
    if table in HIT_TABLES:
        return list(HIT_TABLES[table].columns)
    if table in LIMIT_TABLES:
        return list(LIMIT_TABLES[table].columns)
    return list(TABLES[table].columns)


def create_hit_tables() -> list[str]:
    for spec in HIT_TABLES.values():
        db.execute(spec.ddl)
    return list(HIT_TABLES)


def create_limit_tables() -> list[str]:
    for spec in LIMIT_TABLES.values():
        db.execute(spec.ddl)
    return list(LIMIT_TABLES)


def date_column(table: str) -> str | None:
    if table in LIMIT_TABLES:
        return LIMIT_TABLES[table].date_column
    return TABLES[table].date_column


def create_all() -> list[str]:
    for spec in TABLES.values():
        db.execute(spec.ddl)
    return list(TABLES)


MIGRATIONS: list[tuple[str, str, str]] = [
    ("daily_basic", "limit_status",
     "ALTER TABLE `daily_basic` ADD COLUMN `limit_status` INT NULL COMMENT '收盘涨跌状态：0平盘,1涨,2涨停,3一字涨停,4跌,5跌停,6一字跌停' AFTER `circ_mv`"),
]

WIDENINGS: list[tuple[str, str, int, str]] = [
    ("stk_holdertrade", "holder_name", 255,
     "ALTER TABLE `stk_holdertrade` MODIFY COLUMN `holder_name` VARCHAR(255) NOT NULL COMMENT '股东名称'"),
    ("suspend_d", "suspend_timing", 255,
     "ALTER TABLE `suspend_d` MODIFY COLUMN `suspend_timing` VARCHAR(255) COMMENT '日内停牌时段'"),
    ("namechange", "change_reason", 255,
     "ALTER TABLE `namechange` MODIFY COLUMN `change_reason` VARCHAR(255) COMMENT '变更原因'"),
]

CONDITIONAL_MIGRATIONS: list[tuple[str, str, list[str]]] = [
    ("suspend_d_pk",
     "SELECT COUNT(*) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
     "AND TABLE_NAME='suspend_d' AND INDEX_NAME='PRIMARY' AND COLUMN_NAME='suspend_timing'",
     [
         "UPDATE `suspend_d` SET `suspend_type`='' WHERE `suspend_type` IS NULL",
         "UPDATE `suspend_d` SET `suspend_timing`='' WHERE `suspend_timing` IS NULL",
         "ALTER TABLE `suspend_d` MODIFY COLUMN `suspend_type` VARCHAR(8) NOT NULL DEFAULT '' COMMENT 'S停牌 R复牌'",
         "ALTER TABLE `suspend_d` MODIFY COLUMN `suspend_timing` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '日内停牌时段'",
         "ALTER TABLE `suspend_d` DROP PRIMARY KEY, ADD PRIMARY KEY (`ts_code`,`trade_date`,`suspend_type`,`suspend_timing`)",
     ]),
]


# 已有表删除废弃列用（幂等：表或列不存在时跳过；全量重建等所有
# init-db 调用方都会走到，删列后记得同步 DDL、列元组、策略明细与文档）。
COLUMN_DROPS: list[tuple[str, str]] = [
    ("hit_limit_up_shakeout", "ma5"),
    ("hit_limit_up_shakeout", "ma5_turn_up"),
    ("hit_limit_up_shakeout", "ma10"),
    ("hit_limit_up_shakeout", "ma10_turn_up"),
    ("hit_limit_up_shakeout", "ma24"),
    ("hit_limit_up_shakeout", "ma24_turn_up"),
    ("hit_limit_up_shakeout", "limit_up_board_seq"),
]


def _column_length(df) -> int | None:
    if df.empty or "CHARACTER_MAXIMUM_LENGTH" not in df.columns:
        return None
    value = df.iloc[0]["CHARACTER_MAXIMUM_LENGTH"]
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _table_exists(table: str) -> bool:
    df = db.read_df(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )
    return not df.empty


def migrate() -> list[str]:
    """对已存在的表补齐缺失列、加宽过窄的列、执行条件迁移并删除废弃列（幂等）。表不存在（如全新库）时跳过，返回实际执行的 <表>.<列> 列表。"""
    applied = []
    for table, column, sql in MIGRATIONS:
        if not _table_exists(table):
            continue
        df = db.read_df(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            (table, column),
        )
        if not df.empty:
            continue
        db.execute(sql)
        applied.append(f"{table}.{column}")
    for table, column, min_length, sql in WIDENINGS:
        if not _table_exists(table):
            continue
        df = db.read_df(
            "SELECT CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            (table, column),
        )
        current = _column_length(df)
        if current is None or current >= min_length:
            continue
        db.execute(sql)
        applied.append(f"{table}.{column}")
    for name, check_sql, statements in CONDITIONAL_MIGRATIONS:
        table = name.removesuffix("_pk")
        if not _table_exists(table):
            continue
        df = db.read_df(check_sql)
        try:
            already_applied = int(df.iloc[0, 0]) if not df.empty else 0
        except (TypeError, ValueError):
            already_applied = 0
        if already_applied > 0:
            continue
        for sql in statements:
            db.execute(sql)
        applied.append(f"{table}.pk")
    for table, column in COLUMN_DROPS:
        if not _table_exists(table):
            continue
        df = db.read_df(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            (table, column),
        )
        if df.empty:
            continue
        db.execute(f"ALTER TABLE `{table}` DROP COLUMN `{column}`")
        applied.append(f"{table}.{column}")
    return applied


def migrate_hit_columns() -> list[str]:
    """为已存在的 hit 表补齐新增列（幂等），返回实际执行的 <表>.<列> 列表。"""
    applied = []
    for table, spec in HIT_TABLES.items():
        # 专用列命中表（如 hit_resistance_breakout / hit_limit_up_pullback）
        # 不使用通用历史列。
        if spec.columns != HIT_COLUMNS:
            continue
        if not _table_exists(table):
            continue
        for column, definition in HIT_ADDED_COLUMNS:
            df = db.read_df(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                (table, column),
            )
            if not df.empty:
                continue
            db.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {definition}")
            applied.append(f"{table}.{column}")
    return applied
