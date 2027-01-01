# 我的策略

本文档记录我的选股策略、全部参数的含义与调参影响。

## 通用约定

- **选股范围**：沪深主板（`60`/`00` 开头）、非 ST、上市 ≥60 个交易日、非停牌；`select`/`hits` 默认同口径（`--boards main`）。
- **价格口径**：形态、均线、动量等一律使用**后复权价**（`open/high/low/close`，等效分红再投资）；**涨停/跌停判定使用不复权真实价** `raw_close`，并与交易所除权后的昨收 `raw_pre_close` 比较（或直接使用 `up_limit/down_limit`）。不能拿前一日原始收盘价作基准，否则除权缺口会被误判为涨跌停。
- **单位**：`amount` 为千元（Tushare 原始单位，策略内乘 1000 换算为元）；`circ_mv` 为万元；`vol` 为手。
- **参数配置**：代码内为默认值，实际生效值取 `configs/strategies/<策略名>.yaml`；`params` 含义见各策略的参数表。
- **修改参数后必须重算历史命中表**：`uv run quant hits update -s <策略名> --from-date 2018-01-01`（命中表默认从 2018 年开始统计；`limit_up_pullback` 默认从 2024-01-01、`limit_up_cluster` 默认从 2025-01-01 开始。详细流程见 README「策略变更标准操作流程」）。`quant select` 是实时计算，改完 yaml 立即生效、无需重算。
- **暖机（warmup_days）**：引擎为每只股票在信号日之前额外加载的交易日数；信号日 T 实际可用的 K 线数为 `暖机 + 1`（含 T 当日）。行数不足时窗口值为 NaN、该日不产生信号。
- **排序分与 rank**：每日命中股票按 `score` 降序编号为 `rank`。`score` 由策略的排序口径决定（多数为成交额），仅影响输出顺序与限量（`-n`），不影响是否命中。

## 速查表

| # | 策略 | 一句话逻辑 | 暖机 | 排序（score） | 关键参数（代码默认值） |
|---|---|---|---|---|---|
| 1 | `ma_volume` | 短均线上穿长均线 + 放量 | 21 | 成交额 | `ma_short=5`, `ma_long=20`, `vol_ma=20`, `vol_ratio=1.5` |
| 2 | `turtle_trade` | 20 日新高 + 成交额过亿 + 阳线真涨 | 21 | 流通市值 | `high_days=20`, `min_amount=1e8` |
| 3 | `high_tight_flag` | 强动量后高位窄幅缩量整理 | 40 | 成交额 | `momentum_days=40`, `momentum_ratio=1.6`, `tight_days=10`, `tight_ratio=1.15`, `support_ratio=0.8`, `vol_base_days=20`, `vol_shrink=0.6` |
| 4 | `limit_up_shakeout` | 昨日涨停、今日收阴但收盘守住昨收 | 3 | 成交额 | `vol_ratio=2.0`（YAML 0）；涨停用 `stk_limit.up_limit` 精确价 |
| 5 | `uptrend_limit_down` | 上升趋势中放量跌停（错杀） | 61 | 成交额 | `ma_short=20`, `ma_long=60`, `limit_pct=0.095`, `vol_ma=20`, `vol_ratio=2.0` |
| 6 | `rps_breakout` | 120 日 RPS≥90 且接近 120 日高点 | 121 | RPS 值 | `window=120`, `rps_threshold=90`, `high_ratio=0.9`, `high_min_bars=60` |
| 7 | `rise_shrink_pullback` | 近 M 日涨超 X% 后缩量阴线回调 | 11 | 成交额 | `rise_days=10`, `rise_pct=25.0`, `pullback_days=3`, `min_bearish=2`, `vol_shrink=0.80`, `bearish_mode=close_below_open` |
| 8 | `limit_up_tight_breakout` | 涨停后窄幅缩量整理 N 日再放量涨停 | 11 | 成交额 | `min_gap_days=4`, `max_gap_days=10`, `limit_pct=0.095`, `range_pct=0.10`, `daily_pct=0.04`, `cumulative_pct=0.05`, `shrink_avg_ratio=0.60`, `shrink_max_ratio=0.80`, `breakout_avg_vol_ratio=2.0`, `breakout_base_vol_ratio=1.5` |
| 9 | `resistance_breakout` | 70 日窄幅平台后放量长阳突破平台高点 | 71 | 涨幅 | `lookback_days=70`, `min_peak_days=10`, `max_range_pct=25.0`, `breakout_ratio=0.0`, `min_change_pct=5.0`, `volume_ratio=1.8`, `volume_ma_period=5` |
| 10 | `limit_up_pullback` | 涨停后回调企稳，今日放量上涨的回马枪 | 21 | 量比 | `limit_up_lookback_days=15`, `limit_up_day_volume_ratio_threshold=1.5`, `pullback_range_max=0.30`, `volume_shrinkage_ratio_threshold=0.5`, `support_ratio_threshold=0.85`, `resistance_ratio_threshold=1.15`, `selection_day_rise_threshold=0.02`, `selection_day_volume_ratio_threshold=1.5`, `enable_over_ma5=false` |
| 11 | `limit_up_cluster` | 近 N 日涨停密集（≥N 连板或家数达标）+ 昨日涨停 + 今日放量不封板 | 6 | 成交额 | `window=5`, `streak_min_days=2`, `min_limit_up_days=3`, `vol_ratio=2.0` |

> 注：yaml 覆盖了代码默认值的策略：`ma_volume`（`vol_ma=10`、`vol_ratio=1.8`）、`limit_up_shakeout`（`vol_ratio=0`）、`rise_shrink_pullback`（`rise_pct=20.0`、`vol_shrink=0.85`）、`limit_up_tight_breakout`（`max_gap_days=20`、`daily_pct=0.70`、`shrink_avg_ratio=0.80`、`breakout_base_vol_ratio=1.0`，且 `range_pct`/`cumulative_pct`/`shrink_max_ratio`/`breakout_avg_vol_ratio` 设为 `unlimited`）、`resistance_breakout`（`min_change_pct=3.0`、`volume_ratio=1.2`）；其余策略 yaml 与默认值一致。

---

## 1. MaVolume — 均线金叉放量

**定位**：经典趋势启动信号，捕捉短均线上穿长均线、且当日明显放量的股票。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `ma_short` | int | 5 | 短均线窗口（收盘价后复权） | 越小越灵敏、信号越多 |
| `ma_long` | int | 20 | 长均线窗口（收盘价后复权） | 决定趋势级别 |
| `vol_ma` | int | 20 | 均量窗口（成交量） | **窗口含当日**；当前 yaml 已调为 10 |
| `vol_ratio` | float | 1.5 | 放量倍数 | 今日量须大于 `vol_ratio × 均量`；当前 yaml 已调为 1.8 |

### 选股条件（T 日为信号日）

1. **金叉**：`ma_short(T) > ma_long(T)` 且 `ma_short(T-1) < ma_long(T-1)`。数学相等（含浮点 1ulp 级噪声，容差 `1e-9×|ma_long|`）**不算**金叉，避免同一信号随加载面板长短闪烁。
2. **放量**：`vol(T) > vol_ratio × mean(vol[T-vol_ma+1 .. T])`（均量窗口**包含当日**）。

### 说明

- 暖机 = `max(ma_long, vol_ma) + 1`（默认 21）：金叉需前一日均线有效。
- 排序：成交额。

### 调参影响

- 调大 `vol_ratio`：要求更极端的放量，信号更少更严（当前 1.8 比默认 1.5 更严）。
- 调小 `vol_ma`：均量更敏感、更容易被单日异动放大（配合 `vol_ratio` 一起调）。
- `ma_short/ma_long` 组合变化会改变金叉频率，暖机随之变化。

---

## 2. TurtleTrade — 海龟突破

**定位**：经典海龟突破的 A 股改良版，突破新高同时要求流动性充足，并用阳线过滤高开低走诱多。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `high_days` | int | 20 | 新高回看窗口 | 与前 `high_days` 个交易日（**不含当日**）的最高价比较 |
| `min_amount` | float | 100000000（1 亿） | 流动性门槛（元） | 比较对象是 `amount × 1000`（Tushare 千元换算为元），条件为**严格大于** |

### 选股条件

1. **突破新高**：`close(T) > max(high[T-high_days .. T-1])`（窗口不含当日，严格大于）。
2. **流动性**：`amount(T) × 1000 > min_amount`。
3. **阳线真涨**：`close(T) > open(T)` 且 `close(T) > close(T-1)`（实体阳线且相较昨收上涨）。

### 说明

- 暖机 = `high_days + 1` = 21。
- 排序：流通市值（`circ_mv`，万元，从大到小）；市值缺失的股票 `score` 为空、排在最后。

### 调参影响

- `min_amount` 单位是元，想放松到 5000 万填 `50000000`。
- `high_days` 越大突破越难、信号越少（60 即经典 60 日突破）。

---

## 3. HighTightFlag — 高而窄的旗形整理

**定位**：欧奈尔"高而窄的旗形"变体，寻找前期强动量拉升、随后高位极度收敛缩量的整理形态。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `momentum_days` | int | 40 | 强动量回看窗口 | `max(high)/min(low)`，**窗口含当日** |
| `momentum_ratio` | float | 1.6 | 强动量阈值 | 区间最高/最低 > 该值（1.6 ≈ 区间涨幅 >60%），严格大于 |
| `tight_days` | int | 10 | 收敛回看窗口 | 近 `tight_days` 日振幅 |
| `tight_ratio` | float | 1.15 | 收敛阈值 | 近端 `max(high)/min(low) < 1.15`（振幅 <15%），严格小于 |
| `support_ratio` | float | 0.8 | 高位支撑比例 | 近端最低 ≥ `support_ratio × 远期最高`，整理不破坏趋势 |
| `vol_base_days` | int | 20 | 均量基准窗口 | 缩量比较的均量窗口，**不含当日**（`vol.shift(1).rolling(...)`） |
| `vol_shrink` | float | 0.6 | 缩量倍数 | 今日量 < `vol_shrink × 前 vol_base_days 日均量`，严格小于 |

### 选股条件

1. `max(high[T-39..T]) / min(low[T-39..T]) > momentum_ratio`
2. `max(high[T-9..T]) / min(low[T-9..T]) < tight_ratio`
3. `min(low[T-9..T]) >= support_ratio × max(high[T-39..T])`
4. `vol(T) < vol_shrink × mean(vol[T-20..T-1])`

### 说明

- 暖机 = `max(momentum_days, vol_base_days + 1)` = 40。
- 排序：成交额。

### 调参影响

- `momentum_ratio` 调大 → 要求前期拉升更凶；`tight_ratio` 调小 → 要求整理更窄；`vol_shrink` 调小 → 要求缩量更极致。
- 三者同时收紧会大幅减少信号（该策略本身命中数很少，属精选型）。

---

## 4. LimitUpShakeout — 涨停洗盘回踩

**定位**：昨日涨停后今日收阴但收盘不破昨收，捕捉主力洗盘后的回踩确认形态。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `vol_ratio` | float | 2.0 | 放量倍数 | 今日量 > `vol_ratio × 昨日量`（与**前一交易日单日量**比较，非均量）；当前 YAML 为 0，保留低量比样本 |

### 选股条件（T 为信号日，取最近 3 根 K 线）

1. **昨日涨停**：`raw_close(T-1) >= stk_limit.up_limit(T-1) - 1e-9`（**交易所精确涨停价**，不复权真实价；`up_limit` 缺失时不命中）。不再使用 9.5% 涨幅阈值，因此 10%/20%/30% 涨停板都按各自交易所价格判定。

2. **今日收阴**：`close(T) < open(T)`（后复权价）。
3. **今日成交量**：`vol(T) > vol_ratio × vol(T-1)`，当前配置要求今日成交量为正。实盘二次筛选时，0 < 量比 < 1.5 仅可进入 A 组，成交额须低于 2 亿，不设 1 亿下限。
4. **收盘不破昨收**：`close(T) >= close(T-1)`（今日收盘不低于昨日收盘，后复权价；盘中最低价可以跌破昨收）。

### 说明

- 暖机 = 3（信号与命中明细都只需 T-1 与 T 两根 K 线，留一根余量）。
- 排序：信号日成交额（`signal_day_amt`，亿元）降序；命中表 `rank` 同口径。
- 涨停用真实价，但基准是交易所除权后的昨收 `raw_pre_close`，不是前一日原始收盘；收阴与收盘支撑用后复权价。这样除权缺口不会制造假涨停，也不会漏掉除权日的真涨停。
- 收阴要求 `close < open`、支撑要求 `close >= close(T-1)`，因此命中日实际是跳空高开后回落收阴、但收盘仍守住昨收的"假阴真阳"形态；盘中最低价不做限制。
- 命中表 `hit_limit_up_shakeout` 为专用表，不使用通用表的 `score/prev_hit/hit_3d/hit_5d/hit_10d/streak` 历史列，也没有 `amount`（成交额改用 `signal_day_amt`，单位亿元）。

### 命中表专用列

| 列 | 含义 |
|---|---|
| `ts_code` / `trade_date` / `rank` | 代码 / 信号日 / 当日按 `signal_day_amt` 降序的排名 |
| `name` / `industry` | 名称 / 行业快照 |
| `market_capitalization` | 信号日收盘流通市值（亿元，`circ_mv/10000`） |
| `close` / `raw_close` | 信号日后复权收盘 / 不复权收盘 |
| `close_retreat_pct` | 收盘较开盘回落幅度（%）：`close<open` 时为 `(open-close)/open*100`，否则 0 |
| `change_pct` | 信号日涨幅（%）：`(raw_close/raw_pre_close-1)*100` |
| `high_open_pct` | 信号日高开幅度（%）：`(raw_open/raw_pre_close-1)*100` |
| `turnover_rate` | 信号日换手率（%） |
| `signal_day_amt` | 信号日成交额（亿元） |
| `limit_up_day_amt` | 涨停日成交额（亿元） |
| `limit_up_day_turnover_rate` | 涨停日换手率（%） |
| `limit_up_day_body_gain_pct` | 涨停日实体涨幅（%）：`(close-open)/open*100` |
| `volume_ratio` | 信号日成交量 / 涨停日成交量（量比倍数） |
| `amount_ratio` | 信号日成交额 / 涨停日成交额（额比倍数，用户原口径的“量比”） |
| `low_break_pre_close_pct` | 信号日最低价刺破昨收的幅度（%）：`max(0,(raw_pre_close-raw_low)/raw_pre_close*100)`；正常交易日昨收即涨停日收盘，除权日使用交易所除权后昨收 |
| `params` | 策略参数 JSON 快照 |

> 百分比字段统一按百分数存储（5.0 = 5%）；`volume_ratio` / `amount_ratio` 是倍数，不是百分数。`high_open_pct` / `change_pct` / `low_break_pre_close_pct` 均使用不复权价，避免后复权 `open` 与原始 `pre_close` 混用。

### 调参影响

- `vol_ratio` 调大 → 要求洗盘放量更显著（当前 YAML 已从 2.0 调为 1.5，命中数会增加）。
- 涨停判定依赖 `stk_limit.up_limit`；若某日该字段缺失，该日不会视为涨停。扩展到创业板/科创板/北交所时无需改阈值，精确价会按各自 20%/30% 制度生效。

---

## 5. UptrendLimitDown — 上升趋势跌停反包

**定位**：上升趋势中的"错杀"机会，捕捉均线多头排列下突发放量跌停的股票。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `ma_short` | int | 20 | 短均线窗口（后复权收盘） | 与 `ma_long` 构成多头排列 |
| `ma_long` | int | 60 | 长均线窗口 | 暖机随其变化 |
| `limit_pct` | float | 0.095 | 跌停判定幅度 | 今日跌幅 ≥ `limit_pct` 视为跌停 |
| `vol_ma` | int | 20 | 均量窗口 | **窗口含当日** |
| `vol_ratio` | float | 2.0 | 放量倍数 | 今日量 > `vol_ratio × 均量` |

### 选股条件

1. **上升趋势**：昨日 `ma_short(T-1) > ma_long(T-1)`（严格多头排列，含 `1e-9` 相对容差防浮点闪烁；数学相等不算）。
2. **放量跌停**：`raw_close(T) <= raw_pre_close(T) × (1 - limit_pct)`（**不复权真实价**判定，基准为交易所除权后的昨收）。
3. **量能确认**：`vol(T) > vol_ratio × mean(vol[T-vol_ma+1 .. T])`（均量含当日）。

### 说明

- 暖机 = `ma_long + 1` = 61。
- 排序：成交额。
- 跌停用真实价，但基准是交易所除权后的昨收 `raw_pre_close`，避免除权缺口被误判为跌停。
- 均线或均量为 NaN（K 线不足）时该日不产生信号。

### 调参影响

- `vol_ratio` 调大 → 只保留恐慌盘更重的错杀；`ma_long` 调大 → 趋势判定更长期。
- 该策略命中数少而波动大，调参后建议先用 `quant hits update -s uptrend_limit_down --from-date 2018-01-01` 重算再评估。

---

## 6. RpsBreakout — RPS 相对强度突破

**定位**：欧奈尔 RPS 相对强度体系的突破策略，选出全市场动量排名前 10% 且接近 120 日高点的股票。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `window` | int | 120 | 涨幅与高点回看窗口（交易日） | 按**交易日历**定位窗口（不是按个股行数），停牌不改变基准日的位置 |
| `rps_threshold` | float | 90 | RPS 阈值 | 当日收益率在全市场的百分位 ≥ 90（即前 10%），严格 `>=` |
| `high_ratio` | float | 0.9 | 接近高点比例 | `close >= 120 日滚动最高价 × high_ratio` |
| `high_min_bars` | int | 60 | 高点窗口最少有效根数 | 不足 60 根时高点为 NaN、不命中 |

### 计算与选股条件

1. **相对强度（横截面，`prepare` 预计算）**：
   - 对每个交易日、每只股票：`ret = close(T) / close(T 的 window 个交易日前) - 1`；
   - 基准日为交易日历上往前 `window` 个交易日（停牌导致该日无成交价时 `ret` 为 NaN，当日不参与排名）；
   - 当日全体非停牌且 `ret` 有效的股票按 `ret` 排名，`RPS = 百分位 × 100`；
   - 命中要求 `RPS >= rps_threshold`。
2. **接近突破**：`close(T) >= 滚动 window 日最高价(T) × high_ratio`，滚动窗口不足 `high_min_bars` 根时不计。

### 说明

- 暖机 = `window + 1` = 121。
- 排序：RPS 值（越高越靠前）。
- `prepare` 是横截面钩子：在逐股循环前对全市场面板计算一次 `ret/rps/high_max`，保证排名是"全市场"口径。

### 调参影响

- `rps_threshold` 调低（如 80）→ 入选面扩大到前 20%，信号显著增多。
- `high_ratio` 调低 → 允许离高点更远（突破确认更松）。
- `high_min_bars` 调大 → 上市初期股票被更严格地排除。

---

## 7. RiseShrinkPullback — 上涨后缩量回调

**定位**：捕捉强势上涨后的缩量回调（洗盘），要求前期涨幅足够大、近端出现阴线但量能明显萎缩。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `rise_days` (M) | int | 10 | 涨幅回看窗口（交易日） | 必须大于 `pullback_days`，否则参数校验直接报错 |
| `rise_pct` (X) | float | 25.0 | 涨幅阈值（百分数） | `close(T)/close(T-M)-1 > X%`，**严格大于** |
| `pullback_days` (P) | int | 3 | 阴线统计与近端均量窗口（交易日） | |
| `min_bearish` (L) | int | 2 | 近 P 日中至少几根阴线 | `≥`，恰好 L 根也命中 |
| `vol_shrink` | float | 0.80 | 缩量比例 | 近 P 日均量 < `vol_shrink ×` 近 M 日均量，**严格小于** |
| `bearish_mode` | str | `close_below_open` | 阴线判定模式 | `close_below_open` = 收盘<开盘（实体阴线）；`close_below_prev_close` = 收盘<昨收（下跌日） |

### 选股条件（T 日，窗口均含当日，后复权价）

1. **涨幅**：`close(T)/close(T-M) - 1 > rise_pct/100`
2. **阴线数**：近 P 根 K 线中阴线数 ≥ `min_bearish`
3. **缩量**：`mean(vol[T-P+1 .. T]) < vol_shrink × mean(vol[T-M+1 .. T])`（M > P）

### 说明

- 暖机 = `rise_days + 1` = 11。
- 排序：成交额。
- 两种阴线模式的区别：某日收出小阳线（`close > open`）但低于昨收时，`close_below_open` 不算阴线，`close_below_prev_close` 算。
- 命中表自 2018-01-02 起记录样本（`prev_hit/hit_3d/hit_5d/hit_10d/streak` 等历史列也只反映该区间内的命中）。

### 调参影响

- `rise_pct` 调大 → 要求前期涨幅更陡；`vol_shrink` 调小 → 要求缩量更极致。
- `min_bearish` 调大（如 = P）→ 要求近 P 日全部收阴。
- 改完 yaml 后需重算命中表（`uv run quant hits update -s rise_shrink_pullback --from-date 2018-01-01`）。

---

## 8. LimitUpTightBreakout — 涨停后窄幅缩量整理再放量涨停

**定位**：首轮涨停后进入 N 日窄幅、缩量、无明显趋势的锁仓整理，随后今日再度放量涨停突破，捕捉"涨停—整理—再涨停"的强势二波启动。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `min_gap_days` | int | 4 | 间隔 N 的下限 | T-N 为首轮涨停日；必须 ≥2（至少保留 1 个整理日） |
| `max_gap_days` | int | 10 | 间隔 N 的上限 | 与 `min_gap_days` 构成可调区间，区间内任一 N 满足即命中 |
| `limit_pct` | float | 0.095 | 涨停判定幅度 | `raw_close >= raw_pre_close × (1 + limit_pct)`，主板 10% 制度留 0.5% 容差 |
| `range_pct` | float \| `"unlimited"` | 0.10 | 整理期最大振幅 | `(max(high) - min(low)) / close(T-N) <= 10%`；`unlimited` = 不限制 |
| `daily_pct` | float \| `"unlimited"` | 0.04 | 整理期单日涨跌幅上限 | 任意整理日 `abs(close / close(T-1) - 1) <= 4%`；`unlimited` = 不限制 |
| `cumulative_pct` | float \| `"unlimited"` | 0.05 | 整理期累计涨跌幅上限 | `abs(close(T-1) / close(T-N) - 1) <= 5%`；`unlimited` = 不限制 |
| `shrink_avg_ratio` | float \| `"unlimited"` | 0.60 | 整理期日均量上限 | `mean(vol(T-N+1..T-1)) <= 60% × vol(T-N)`；`unlimited` = 不限制 |
| `shrink_max_ratio` | float \| `"unlimited"` | 0.80 | 整理期单日最高量上限 | `max(vol(T-N+1..T-1)) <= 80% × vol(T-N)`；`unlimited` = 不限制 |
| `breakout_avg_vol_ratio` | float \| `"unlimited"` | 2.0 | 突破日放量（相对整理期均量） | `vol(T) >= 2.0 × 整理期日均量`；`unlimited` = 不要求 |
| `breakout_base_vol_ratio` | float \| `"unlimited"` | 1.5 | 突破日放量（相对首轮涨停量） | `vol(T) >= 1.5 × vol(T-N)`；`unlimited` = 不要求 |

> `unlimited` 是字符串，表示跳过对应的上限/下限条件；数值口径为小数（`0.10` = 10%，`0.80` = 80%）。

### 选股条件（T 为信号日）

1. **今日涨停**：`raw_close(T) >= raw_pre_close(T) × (1 + limit_pct)`。
2. **首轮涨停**：存在 `N ∈ [min_gap_days, max_gap_days]`，使 `raw_close(T-N) >= raw_pre_close(T-N) × (1 + limit_pct)`。
3. **窄幅震荡整理**（`T-N+1 .. T-1` 共 N-1 个交易日，后复权价）：
   - 区间振幅：`(max(high) - min(low)) / close(T-N) <= range_pct`；
   - 单日波动：每日 `abs(close / close(前一交易日) - 1) <= daily_pct`；
   - 累计涨跌：`abs(close(T-1) / close(T-N) - 1) <= cumulative_pct`。
4. **整理期缩量**：
   - 日均量：`mean(vol(T-N+1..T-1)) <= shrink_avg_ratio × vol(T-N)`；
   - 单日最高量：`max(vol(T-N+1..T-1)) <= shrink_max_ratio × vol(T-N)`。
5. **今日放量**：
   - 相对整理期：`vol(T) >= breakout_avg_vol_ratio × 整理期日均量`；
   - 相对首轮涨停：`vol(T) >= breakout_base_vol_ratio × vol(T-N)`。

### 说明

- 暖机 = `max_gap_days + 1` = 11。
- 排序：成交额。
- 对区间内每个 N 独立计算整套条件，任一 N 满足即命中（取并集）；同一股票同日只记 1 行。
- 上限/下限类参数填 `unlimited` 时跳过该条件；例如当前 yaml 将区间振幅、累计涨跌、单日最高量和相对整理期均量的突破放量设为不限制，只保留首轮涨停、N 区间、单日涨跌幅 70%、均量缩量和相对首轮涨停量 1.0 的约束。
- 价格形态与涨跌幅用**后复权价**（除权日不会被误判为大阳/大阴），涨停判定用**不复权真实价**对交易所除权后昨收 `raw_pre_close`。
- 默认按主板 10% 涨停制度设计（`limit_pct=0.095`）；如用 `--boards all` 扩展到创业板/科创板/北交所，20%/30% 涨停不会被该阈值识别，需分板块运行或改用 `up_limit` 口径。
- 整理期按行情面板中的实际交易日行数计算；停牌日没有 K 线，因此不占整理窗口。

### 调参影响

- `min_gap_days` / `max_gap_days` 放宽会覆盖更多整理天数，信号增多；收窄可只保留特定节奏（如 5~7 日）。
- `range_pct`、`daily_pct`、`cumulative_pct` 调小 → 要求整理更窄更平；`shrink_avg_ratio`、`shrink_max_ratio` 调小 → 要求缩量更极致。
- 设为 `unlimited` 会直接跳过对应条件，信号会明显增多（当前 yaml 保留单日涨跌幅 70%、均量缩量 80%、相对首轮涨停量 1.0 等约束，命中数仍会明显多于默认口径）。
- `breakout_avg_vol_ratio`、`breakout_base_vol_ratio` 调大 → 要求突破日量能更强；在缩量条件成立时，后者通常是更紧的约束。
- 该形态参数较敏感，改完 yaml 后需重算命中表（`uv run quant hits update -s limit_up_tight_breakout --from-date 2018-01-01`）。

---

## 9. ResistanceBreakout — 阻力位突破

**定位**：长期窄幅震荡平台后，今日放量长阳突破平台高点；用“平台高点必须陈旧”过滤掉“昨天刚冲高、今天继续追”的假突破。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `lookback_days` | int | 70 | 平台回溯交易日数 | 窗口为 T-70..T-1，**不含信号日 T** |
| `min_peak_days` | int | 10 | 平台最高点最少距今交易日数 | 0 = 关闭；实现上要求最近 `min_peak_days-1` 天没有出现平台最高价 |
| `max_range_pct` | float | 25.0 | 平台振幅上限（%） | `(平台最高-平台最低)/平台最低×100 <= 25`；0 = 关闭 |
| `breakout_ratio` | float | 0.0 | 突破阈值 | 0 = 收盘 ≥平台高点；-0.02 = 允许到平台高点的 98% |
| `min_change_pct` | float | 5.0 | 今日最小涨幅（%） | 严格大于；当前 YAML 为 3.0 |
| `volume_ratio` | float | 1.8 | 今日量 / 前 N 日均量 | 前 `volume_ma_period` 日均量，**不含今日**；当前 YAML 为 1.2 |
| `volume_ma_period` | int | 5 | 均量窗口 | |
| `enable_ma_bullish` | bool | false | 是否要求均线多头排列 | MA短 > MA中 > MA长 |
| `ma_short_period` / `ma_mid_period` / `ma_long_period` | int | 5 / 10 / 20 | 均线周期 | 仅 `enable_ma_bullish=true` 时生效 |

### 选股条件（T 日为信号日）

1. **平台窗口**：取 T 之前 `lookback_days` 根 K 线（不含 T），计算平台最高 `win_high` 与平台最低 `win_low`。
2. **平台振幅**：`(win_high - win_low) / win_low * 100 <= max_range_pct`；`max_range_pct=0` 时跳过。
3. **高点陈旧**：最近 `min_peak_days-1` 个交易日内不得出现平台最高价；等价于平台高点距今 ≥ `min_peak_days`。对并列高点比“首次出现位置”更严格；`min_peak_days=0` 时跳过。
4. **突破**：`close(T) >= win_high * (1 + breakout_ratio)`。
5. **今日强度**：`close(T)/close(T-1) - 1 > min_change_pct/100`。
6. **放量**：`vol(T) >= mean(vol(T-volume_ma_period..T-1)) * volume_ratio`。
7. **可选均线**：`MA短(T) > MA中(T) > MA长(T)`。

### 说明

- 暖机 = `max(lookback_days, volume_ma_period, ma_long_period) + 1`；默认 71。
- 排序：按 **`change_pct` 降序**，今日涨幅最大的 `rank=1`；同涨幅按代码稳定排序。
- 命中表：`hit_resistance_breakout`，默认从 **2018-01-01** 开始记录；如需重算全部历史执行 `uv run quant hits update -s resistance_breakout --from-date 2018-01-01`。
- 平台高点“陈旧”用最近窗口判断，不依赖 `idxmax`，因此不会把并列高点中的旧点误当成“高点已很久”。这与 KHunter 版本略有差异，方向更严格。
- `breakout_ratio` 设为负数时允许“接近突破”提前入选；设为正数则要求更大幅度的突破。

### 命中表专用列

`hit_resistance_breakout` 不使用通用 hit 表的 `score/prev_hit/hit_3d/...`，列结构为：

| 列 | 含义 |
|---|---|
| `ts_code` / `trade_date` | 股票代码 / 信号日 |
| `rank` | 当日按 `change_pct` 降序的排名 |
| `name` / `industry` | 名称 / 行业快照 |
| `close` / `raw_close` | 后复权收盘 / 不复权收盘 |
| `amount` | 成交额（千元） |
| `params` | 策略参数 JSON 快照 |
| `peak_days` | 平台最高点距今交易日数（最近一次出现） |
| `range_pct` | 平台振幅（%） |
| `change_pct` | 信号日涨幅（%） |
| `volume_ratio` | 信号日量 / 前 `volume_ma_period` 日均量 |
| `is_ma_bullish` | 实际是否 MA短>MA中>MA长（是/否） |
| `market_cap` | 今日流通市值（亿元） |

### 调参影响

- `lookback_days` 调大 → 平台更长、突破更难；调小 → 更偏短期突破。
- `max_range_pct` 调小 → 平台必须更窄；0 = 不限制振幅。
- `min_peak_days` 调大 → 更严格地排除“近日已冲高”的假突破；0 = 不限制。
- `min_change_pct` / `volume_ratio` 调大 → 突破日必须更强、更放量。
- 启用 `enable_ma_bullish` 会进一步要求趋势向上，信号更少。

---

## 10. LimitUpPullback — 涨停回马枪

**定位**：涨停后回调区间内企稳，今日（信号日）放量上涨的“回马枪”形态。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `limit_up_lookback_days` | int | 15 | 涨停回溯天数 | 不含今日；最近一根满足放量条件的涨停须在该窗口内 |
| `limit_up_day_volume_ratio_threshold` | float | 1.5 | 涨停日放量下限 | 涨停日量 / 前 5 日均量（不含涨停日） |
| `pullback_range_max` | float | 0.30 | 回调幅度上限 | 回调窗口最高→最低回撤比例 ≤30% |
| `volume_shrinkage_ratio_threshold` | float | 0.50 | 缩量比例 | 回调窗口至少一日量 ≤ 涨停日量 × 50% |
| `support_ratio_threshold` | float | 0.85 | 支撑比例 | 回调窗口所有收盘 ≥ 涨停收盘 × 0.85 |
| `resistance_ratio_threshold` | float | 1.15 | 阻力比例 | 回调窗口所有收盘 ≤ 涨停收盘 × 1.15 |
| `selection_day_rise_threshold` | float | 0.02 | 信号日最小涨幅 | 严格大于 2%（相对昨收） |
| `selection_day_volume_ratio_threshold` | float | 1.5 | 信号日量能下限 | 今日量 / 前 5 日均量（不含今日） |
| `enable_over_ma5` | bool | false | 是否要求站上 MA5 | 只影响是否出信号；命中表始终记录真实值 |

### 选股条件（T 为信号日）

1. **涨停确认**：最近 `limit_up_lookback_days`（15）个交易日内（不含 T），至少有一根涨停 K 线；该日成交量 ≥ 前 5 日均量 × `limit_up_day_volume_ratio_threshold`。实现上取**最近一根同时满足放量条件的涨停**作为锚点。
2. **回调窗口**：涨停日的次日 .. T（含 T，不含涨停日），共 `k` 个交易日；`k = trading_days_since_limit_up`。
3. **回调幅度**：`(窗口最高价 - 窗口最低价) / 窗口最高价 <= pullback_range_max`。
4. **支撑/阻力**：窗口内所有收盘 ≥ 涨停收盘 × `support_ratio_threshold`，且 ≤ 涨停收盘 × `resistance_ratio_threshold`。
5. **回调确认**：窗口内至少有一根收盘价低于涨停收盘价。
6. **缩量**：窗口内至少有一日成交量 ≤ 涨停日成交量 × `volume_shrinkage_ratio_threshold`。
7. **信号日**：
   - `close(T)/close(T-1) - 1 > selection_day_rise_threshold`；
   - `vol(T) / mean(vol(T-5..T-1)) >= selection_day_volume_ratio_threshold`；
   - 若 `enable_over_ma5=true`，还要求 `close(T) > MA5(T)`。

### 说明

- 暖机 = `max(limit_up_lookback_days + 5, 5) + 1`；默认 21。
- 排序：按 **`selection_day_volume_ratio` 降序**，今日量比最大的 `rank=1`；同量比按代码稳定排序。`select` 的 `rank()` 也返回该量比，与命中表一致。
- 涨停判定优先用 `stk_limit.up_limit` 精确价（`raw_close >= up_limit - 1e-9`）；缺失时回落到主板 9.5%。
- 命中表 `hit_limit_up_pullback`，默认只从 **2024-01-01** 开始记录。
- **口径提醒**：原始条件第 7 条文字写的是“今日量 ≥ 昨日量 × 1.5”，但参数说明和命中表列都定义为“今日量 / 前 5 日均量（不含今日）”。本实现采用**前 5 日均量**口径；若要改成昨日量，只需改 `_scan()` 里 `vol_base` 的比较对象。
- `pullback_range` 存的是**比例**（如 0.05 = 5%）；`selection_day_rise` 存的是**百分数**（如 2.83 = 2.83%）。

### 命中表专用列

`hit_limit_up_pullback` 不使用通用 hit 表的 `score/prev_hit/hit_3d/...`：

| 列 | 含义 |
|---|---|
| `ts_code` / `trade_date` | 股票代码 / 信号日 |
| `rank` | 当日按 `selection_day_volume_ratio` 降序的排名 |
| `name` / `industry` | 名称 / 行业快照 |
| `close` / `raw_close` | 后复权收盘 / 不复权收盘 |
| `amount` | 成交额（千元） |
| `params` | 策略参数 JSON 快照 |
| `trading_days_since_limit_up` | 找到的涨停距今天数（昨天=1） |
| `limit_up_day_volume_ratio` | 涨停日量 / 前 5 日均量 |
| `selection_day_rise` | 信号日涨幅（%） |
| `selection_day_volume_ratio` | 信号日量 / 前 5 日均量 |
| `is_over_ma5` | 信号日是否站上 MA5（是/否） |
| `market_capitalization` | 信号日流通市值（亿元） |
| `pullback_range` | 回调窗口最高→最低回撤比例 |

### 调参影响

- `limit_up_lookback_days` 调大 → 允许更早的涨停作为锚点，信号增多。
- `limit_up_day_volume_ratio_threshold` 调大 → 只做涨停日明显放量的标的。
- `pullback_range_max` 调小 → 回调必须更窄；调大 → 容忍更深回调。
- `support_ratio_threshold` 调高 → 回调必须更贴近涨停收盘；`resistance_ratio_threshold` 调低 → 不允许反弹过高。
- `selection_day_rise_threshold` / `selection_day_volume_ratio_threshold` 调大 → 信号日必须更强、更放量。
- `enable_over_ma5=true` → 额外要求站上 MA5，信号更少。

---

## 11. LimitUpCluster — 涨停集群放量

**定位**：捕捉连续打板后的分歧日——近 5 日涨停密集（存在连板或涨停家数 ≥3），昨日再度涨停，今日明显放量却未封板（也未跌停），在强势股的换手分歧中寻找接力或洗盘确认。

### 参数

| 参数 | 类型 | 默认 | 含义 | 说明 |
|---|---|---|---|---|
| `window` | int | 5 | 集群与均量回看窗口 | 信号日 T 的前 `window` 个交易日（T-1..T-window）；集群判定与放量均量基准共用 |
| `streak_min_days` | int | 2 | 连板长度下限 | 窗口内存在 ≥N 连板即满足集群条件 |
| `min_limit_up_days` | int | 3 | 涨停家数下限 | 窗口内涨停家数 ≥N 也满足集群条件（与连板条件**取或**；涨停不必相邻） |
| `vol_ratio` | float | 2.0 | 放量倍数 | `vol(T) >= vol_ratio × mean(vol[T-window..T-1])`（均量不含 T；**成交量**口径，非成交额） |

### 选股条件（T 为信号日）

1. **涨停集群**（窗口 T-1..T-window，满足其一）：
   - 存在 ≥ `streak_min_days`（默认 2）的连板。“存在2/3/4/5连板”四个条件的并集等价于“存在 ≥2 连板”——更长连板必含一个 2 连板，故默认参数下四项自动全覆盖；
   - 或窗口内涨停家数 ≥ `min_limit_up_days`（默认 3）。
2. **昨日涨停**：`raw_close(T-1) >= up_limit(T-1) - 1e-9`。
3. **今日不封板**：T 不涨停且不跌停（当日涨跌不限，只要收盘不是涨跌停）。
4. **今日放量**：`vol(T) >= vol_ratio × mean(vol[T-window..T-1])`（边界闭合：恰好 2 倍均量也算）。

### 说明

- 暖机 = `window + 1` = 6。
- 排序：成交额。
- 涨停/跌停判定使用 `stk_limit.up_limit / down_limit` 交易所精确价（不复权 `raw_close`），不用涨幅阈值；涨停价缺失的交易日不视为涨停（与 `limit_up_shakeout`、`limit_up_daily` 同口径）。
- 连板按该股票面板中相邻 K 线判定：停牌日没有 K 线，不占窗口（与 `limit_up_tight_breakout` 同一约定）。
- 命中表 `hit_limit_up_cluster` 使用通用列（`score` 为成交额、`rank` 按其降序），默认只从 **2025-01-01** 开始记录；需要全历史显式传 `--from-date 2018-01-01`。

### 调参影响

- `streak_min_days` 调大（如 3）→ 只认 3 连板以上的集群，信号大幅减少；保持 2 即“存在2/3/4/5连板”并集口径。
- `min_limit_up_days` 调大 → 要求更密集的打板节奏；调成 1 时集群条件实际退化为“昨日涨停即可”。
- `vol_ratio` 调大 → 只保留分歧更剧烈的放量日；`window` 调大 → 集群与均量基准同时拉长（暖机 +1）。
- 条件(1)两个子条件取或：只想要连板口径时把 `min_limit_up_days` 提到 `window`，只想要家数口径时把 `streak_min_days` 视作关闭（当前无独立开关，如需可加）。

---

## 附：参数与命中表

- 通用命中表 `hit_<策略>` 的 `score` 列即上述排序分，`rank` 为按 `score` 降序的当日序号；`params` 列保存该次运行时的策略参数 JSON 快照，可直接用表内数据复核参数。`hit_resistance_breakout` / `hit_limit_up_pullback` 例外：无 `score`，`rank` 分别按 `change_pct` / `selection_day_volume_ratio` 降序，专用列见各自章节。
- 两日/共振表现报告读取的也是这套 `score/rank` 与信号口径；修改参数或逻辑后，历史表现结论需要重算命中表后重新生成（见 README「策略变更标准操作流程」）。
