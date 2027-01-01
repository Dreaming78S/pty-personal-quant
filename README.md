# my-a-stock-quant

个人 A 股量化选股系统：Tushare 日线数据 → MySQL（本机或阿里云 RDS）→ 本地 Parquet 缓存 → 策略选股与命中表报告。

## 环境准备

1. 安装 [uv](https://docs.astral.sh/uv/)，执行 `uv sync`
2. 复制 `.env.example` 为 `.env`，填入 MySQL 连接（本机或阿里云 RDS，变量名沿用 `aliyun_rds_*`）与 Tushare token（飞书通知可选：填 `feishu_webhook_url`，webhook 开启签名校验再加 `feishu_webhook_secret`，见「飞书通知」）
3. `uv run quant data init-db` 建表
4. `uv run quant data update` 首次全量入库（缺省按交易日历增量，可中断续跑）

## 常用命令

```bash
uv run quant data status                         # 查看各业务表行数/水位线/缓存状态
uv run quant data update -t daily --from-date 2024-01-02 --to-date 2024-01-31
uv run quant list                                # 已注册策略
uv run quant select -s ma_volume                 # 选股（默认最新交易日、只选主板、输出全部命中）
uv run quant select -s ma_volume -n 50           # 只输出前 50 只
uv run quant select -s ma_volume --boards all    # 不限板块（main,gem,star,bse 可逗号组合）
uv run quant hits update -s all                  # 回填/增量写入 hit_<策略> 历史命中表
uv run quant limit update                        # 回填/增量写入主板涨停、跌停股表与连板梯队表
uv run quant recommend                           # 显示当日最终推荐（七个指数闸门 + 分层，只读不推送）
uv run quant notify                              # 飞书推送默认五张卡，含独立的实盘计划
uv run quant notify --live --dry-run             # 仅预览涨停洗盘实盘计划，去掉 --dry-run 单独推送
uv run quant notify -s all --dry-run             # 只打印不发送，预览全策略卡模式（含共振、复合）
```

## 交易日盘后流程

```bash
uv run quant data update     # 1. 行情增量入库（建议交易日 17:30 后执行）
uv run quant hits update     # 2. 各策略命中表增量写入（可 -s 指定策略）
uv run quant limit update    # 3. 主板涨停、跌停股与连板梯队表增量写入
uv run quant data status     # 4. 校验各 hit_<策略>、limit_*_daily 水位线已追平最新交易日
uv run quant recommend       # 5. 输出当日最终推荐（可选，列七个指数状态）
uv run quant notify          # 6. 飞书推送默认五张卡（可选）
```

- 更新与推送彼此独立：`notify -s ...` 只读命中表；默认模式的“今日最终推荐”还会读取本地 `index_daily` 缓存（不会自动刷新），请确保缓存已到目标日期。推送已入库的历史日期用 `-d`，无需先跑数据更新；推送前可用 `--dry-run` 预览
- `tmp_scripts/daily_update.py` 一键执行盘后流程（`--skip-notify` 可只更新不推送；非交易日自动跳过推送；`tmp_scripts/` 已纳入版本管理）
- 定时任务（Windows 任务计划程序）：任务名 `MyAStockQuant_DailyUpdate`，每周一至周五 **17:30** 运行 `tmp_scripts/daily_update_task.cmd`（内部调用 `daily_update.py`，日志追加到 `logs/daily_update.log`）；任务为交互式运行（需处于登录状态），某步失败会返回非零退出码、不推送当日卡片，并给飞书发一张红色“量化任务异常”告警卡，稍后手动重跑即可。MySQL 建连瞬断（2003/2013）会自动重试 2 次

  ```powershell
  schtasks /Change /TN "MyAStockQuant_DailyUpdate" /ST 18:00    # 调整执行时间
  schtasks /Query /TN "MyAStockQuant_DailyUpdate" /V /FO LIST   # 查看状态与下次运行时间
  ```

## 策略历史命中（hit_&lt;策略&gt;）

- `uv run quant hits update -s all` 把每个策略历史上每日全部命中的股票写入对应 `hit_<策略名>` 表；默认从 2018-01-01 回填（与行情数据起点一致），水位线存 `ingest_log`，可增量续跑、幂等重跑。个别策略默认起点更晚：`limit_up_pullback` 从 2024-01-01、`limit_up_cluster` 从 2025-01-01 开始记录，需要全历史时显式传 `--from-date 2018-01-01`。已有旧表（水位线停留在默认起点）时同样需显式 `--from-date 2018-01-01` 才能补齐历史
- 显式传 `--from-date` 视为重算：先清空该区间旧命中再重新计算（策略口径调整后用它刷新历史）
- 默认口径与 `select` 一致（沪深主板、非ST、上市≥60日、非停牌；`select` 可用 `--boards` 放宽）：`rank` 按 score 降序编号，`score` 为该策略排序分（成交额 / 流通市值 / RPS），`params` 保存当次运行的策略参数快照。`hit_resistance_breakout` / `hit_limit_up_pullback` / `hit_limit_up_shakeout` 使用专用列（无 `score`/`prev_hit`/`hit_*d` 等），`rank` 分别按 `change_pct` / `selection_day_volume_ratio` / `signal_day_amt` 降序编号
- 字段（通用表）：`industry`（行业快照）、`prev_hit`（同策略上一交易日是否命中）、`hit_3d/hit_5d/hit_10d`（同策略前 3/5/10 个交易日命中天数，不含当日、停牌日占窗口）、`streak`（同策略连续命中天数，含当日）
- `hit_resistance_breakout` 专用字段：`peak_days`（平台最高点距今交易日数）、`range_pct`（平台振幅%）、`change_pct`（信号日涨幅%）、`volume_ratio`（信号日量 / 前 N 日均量）、`is_ma_bullish`（是/否）、`market_cap`（今日流通市值，亿元）
- `hit_limit_up_pullback` 专用字段：`trading_days_since_limit_up`（涨停距今天数）、`limit_up_day_volume_ratio`（涨停日量 / 前 5 日均量）、`selection_day_rise`（信号日涨幅%）、`selection_day_volume_ratio`（信号日量 / 前 5 日均量）、`is_over_ma5`（是/否）、`market_capitalization`（今日流通市值，亿元）、`pullback_range`（回调窗口最高→最低回撤比例）
- `hit_limit_up_shakeout` 专用字段：`market_capitalization`（信号日流通市值，亿元）、`close_retreat_pct`（收盘较开盘回落幅度%，未回落记 0）、`change_pct`（信号日涨幅%，按 `raw_close/raw_pre_close`）、`high_open_pct`（高开幅度%，按 `raw_open/raw_pre_close`）、`turnover_rate`、`signal_day_amt`（信号日成交额，亿元）、`limit_up_day_amt`（涨停日成交额，亿元）、`limit_up_day_turnover_rate`、`limit_up_day_body_gain_pct`（涨停日实体涨幅%）、`volume_ratio`（信号日量/涨停日量）、`amount_ratio`（信号日成交额/涨停日成交额）、`low_break_pre_close_pct`（最低价刺破昨收幅度%，未刺破记 0；除权日按交易所除权后昨收）；`rank` 按 `signal_day_amt` 降序
- 通用表的历史列（`prev_hit/hit_3d/...`）只统计**表内已记录的命中**（自 2018-01-02 起；受各策略暖机影响，部分策略的首个信号会晚于该日），每行都可用表自身复核；命中计算按有界回看加载面板（窗口起点前推 max(各策略 `warmup_days`)+缓冲，起点过早时钳到数据起点），策略窗口全部有界，结果与全历史加载、水位线、重跑次数完全一致（单日 `select` 对暖机期内长期停牌股可能略有差异）。三张专用命中表（`hit_resistance_breakout` / `hit_limit_up_pullback` / `hit_limit_up_shakeout`）不使用这些历史列
- 命中表是派生数据：不参与 Tushare 抓取、本地 Parquet 缓存与夜间全量重建清空；`quant data status` 可查看行数与水位线

## 涨跌停股与连板梯队（limit_*_daily）

- `uv run quant limit update` 从 `daily`、`stk_limit`、`daily_basic` 等本地数据推导三张表：
  - `limit_up_daily`：主板收盘涨停股
  - `limit_down_daily`：主板收盘跌停股
  - `limit_up_streak_daily`：主板连板梯队（当日收盘 2 连板及以上的股票）
- 统计口径：只统计收盘封住涨停/跌停；`ts_code` 以 `60` 或 `00` 开头（沪深主板）；按 `namechange` 排除当日 ST；排除上市不满 60 个交易日的新股；排除停牌。
- 涨跌停判定用 `raw_close` 对比 `stk_limit` 的 `up_limit/down_limit`，不用涨幅阈值；`is_one_word` 标记一字板，`streak` 为连续涨停/跌停交易日数（停牌或断板后重新从 1 开始）。
- `limit_up_streak_daily` 的 `streak` 取值 2..10，超过 10 板按 10 记（真实连板数保留在 `limit_up_daily.streak`）；列比 `limit_up_daily` 精简（无 OHLC、`limit_price`、`total_mv`），是 `limit_up_daily` 的派生视图，口径完全一致。
- 默认从 2018-01-01 回填（`limit_up_streak_daily` 默认从 2025-01-01），水位线存 `ingest_log`，可增量续跑、幂等重跑；显式传 `--from-date` 视为重算：先清空该区间旧行再重新计算。
- 三张表是派生数据：不参与 Tushare 抓取、本地 Parquet 缓存与夜间全量重建清空；`quant data status` 可查看行数与水位线。Tushare `limit_list_d` 的 `first_time/last_time/open_times` 等盘中字段无法从日线推导，当前表不包含。

## 飞书通知

- 在 `.env` 配置自定义机器人 webhook：`feishu_webhook_url`（必填）；机器人开启"签名校验"时再加 `feishu_webhook_secret`（可选，自动加签）
- `uv run quant notify` 默认发送五张卡。
  - **今日最终推荐**：列出 **沪深300、上证、深证、创业板、中证500、中证1000、科创50** 七个指数与 20 日均线的关系（↑/↓），然后按规则分层为「重点」「备选」，最多 10 只；纪律为 T+1 开盘买入、T+2 收盘卖出（最多 T+3），不随盘中小赚就跑。即使真实闸门未全开，也会把股票列出来作为观察清单，方便你综合判断。
  - **趋势跌停+涨停洗盘**：当日命中 `uptrend_limit_down` 和/或 `limit_up_shakeout` 的股票合并展示；同一股票命中两个策略时只列一行并附上两个策略标签，按命中策略数降序、成交额降序，绿色卡片头。
  - **涨停洗盘明细**：单独列出当日 `limit_up_shakeout` 的全部命中股票（读取 `hit_limit_up_shakeout` 的策略信号，不含 `quant.research.shakeout` 回测的二次筛选），每行附信号日收盘价、行业、量比（信号日成交量/前一日成交量）和换手率，按量比从小到大排序；量比缺失的股票排在最后；最低价刺破昨收的股票行尾标记「⚠刺破昨收 x.xx%」（幅度为正才标，除权日按交易所除权后昨收口径），蓝绿色卡片头。
  - **多策略共振**：当日被 ≥2 个策略命中的股票（始终按全部已注册策略统计），按策略数降序、成交额降序，每行附命中策略，橙色卡片头。
  - **实盘计划·涨停洗盘**　先选 A 组隔夜名单，再列出 A 池以外的 B 组观察股和次日开盘价区间。B 组仅在开盘筛选后限制数量。触板股沿用回测五分钟核验，数据不足单列，不自动下单。无候选时也推送。使用 `uv run quant notify --live` 可单独补推。
    - **大盘环境**随实盘卡展示信号日上证指数、中证1000、中证2000的涨跌幅，沪深主板上涨家数占比，以及中证1000含当日在内的近 20 个交易日日涨跌幅样本标准差（未年化）。主板按 00/60 开头、有成交量且涨跌幅有效的股票统计，平盘计入分母。指数以当日收盘价与昨收点位计算。缺数据时显示“暂无”，不替换为旧行情。
    - 中证1000跌幅 ≥1%、主板上涨占比 <30% 时分别提示风险，两项同时满足且波动率 <2% 时提示组合风险。波动率 ≥2% 单独提示高波动。仅供观察，不改变交易计划、推荐闸门或推送数量。预览用 `uv run quant notify --live --dry-run`。
- `uv run quant notify -s <策略名>` 切回单策略卡片模式：该策略卡 + 多策略共振卡；`-s all` 切回全策略模式：全部策略卡 + 多策略共振卡 + 5日复合共振卡。`--no-co` 会跳过共振类卡片；`-d` 指定交易日（默认最新）、`--dry-run` 只打印不发送
- 附带的「5日复合共振（当日含 rise_shrink_pullback）」卡片：仅在 `-s all` 模式下跟随共振类卡片；当日命中 `rise_shrink_pullback`、且近 5 个交易日（含当日）命中过其他策略的股票，按其他策略数降序、成交额降序，行内列出策略名与命中日期（如 `rps_breakout(09-15、09-16)`），紫色卡片头
- 命中表未追平目标日期时报错并提示先执行 `quant hits update`，不会把"未更新"误报成"无命中"；单张卡片发送失败不阻断其余卡片（网络类错误自动重试 2 次、间隔 1 秒），有失败时退出码为 1
- 策略卡片内容（`-s` 模式）：标题为策略名+日期（有命中时附命中数），正文按 rank 排序，每行「序号、名称（加粗）、不复权收盘价、行业」

## 数据表

- 行情：`daily`（日线）、`adj_factor`（复权因子）、`daily_basic`（每日指标，含 `limit_status` 涨跌停状态）、`suspend_d`（停牌）、`stk_limit`（涨跌停价）、`index_daily`（指数日线，覆盖沪深300、上证指数、深证成指、创业板指、中证500、中证1000、中证2000、科创50、北证50 共 9 个宽基指数，按指数逐只区间抓取。推荐闸门默认使用其中 7 个，不含北证50、中证2000。中证2000 为实盘卡辅助行情，缺失时不阻断原有更新）
- 参考：`stock_basic`（股票基础信息）、`trade_cal`（交易日历）、`namechange`（名称变更）
- 新增：`stock_company`（上市公司基本信息）、`new_share`（IPO 新股列表）、`stk_holdertrade`（股东增减持，按公告日逐自然日抓取）
- 派生：`limit_up_daily`（主板收盘涨停股）、`limit_down_daily`（主板收盘跌停股）、`limit_up_streak_daily`（主板连板梯队，2 连板及以上、超 10 板按 10 记），由 `quant limit update` 从行情推导
- 全库共 27 张表：13 张源表含 `ingest_log` + 11 张 `hit_*` + 3 张 `limit_*_daily`
- `loader` 以 `stock_basic` 的 `ts_code` 为准过滤行情；Tushare 代码变更留下的旧代码别名（如 `000022.SZ`、`000043.SZ`、`300114.SZ`）不会进入行情面板

### 升级/补数据

```bash
uv run quant data init-db                                  # 自动补新表/新列（幂等）
uv run quant data update -t stock_company
uv run quant data update -t new_share
uv run quant data update -t stk_holdertrade --from-date 2015-01-01   # 限流 90 次/分钟，2015 至今约 45-50 分钟；可先用较近区间试跑
uv run quant data update -t daily_basic --from-date 2020-01-01       # 补 limit_status 历史（该字段历史深度未逐一验证，建议先小范围试跑）
```

中断后断点续跑：直接重跑 `uv run quant data update -t stk_holdertrade`（不带 `--from-date`，程序从水位线继续）。

- 命中表结构变更按代价从小到大选择（无论哪种，都记得同步 `schemas.py` 的 DDL 与列元组、策略 `hit_details` 输出、README/docs 字段说明）：
  - **删除废弃列**：在 `schemas.py` 的 `COLUMN_DROPS` 登记，执行 `uv run quant data init-db`（幂等 `ALTER TABLE ... DROP COLUMN`，无需删表重建）；删的是信息列时存量行不用重算，涉及口径变化再按需 `--from-date` 重算
  - **改名/改类型等无法用迁移表达的大变更**：改表前先备份，再删除旧表并重建：
  ```sql
  -- 先备份：CREATE TABLE hit_xxx_bak AS SELECT * FROM hit_xxx;
  DROP TABLE `hit_xxx`;
  ```
  然后执行 `uv run quant data init-db`，再按策略重算：`uv run quant hits update -s <策略> --from-date 2018-01-01`。`hit_limit_up_pullback` 默认起点为 2024-01-01、`hit_limit_up_cluster` 为 2025-01-01，如需全历史均显式传 2018-01-01。

## 夜间全量重建

长时间增量更新后若出现数据空洞，或接口/字段变更需要彻底重刷，可在夜间（非交易时段）执行：

```bash
uv run python tmp_scripts/rebuild_data.py --yes              # 无值守执行，约 2 小时
uv run python tmp_scripts/rebuild_data.py                    # 列出待清空表并输入 YES 确认
uv run python tmp_scripts/rebuild_data.py --skip-truncate    # 中断后不清空，从水位线续跑补齐
```

- 默认清空 `schemas.TABLES` 全部系统表的数据（含 `ingest_log` 水位线）后全量重拉，行情/交易类数据从 2018-01-01 起（`--market-start` 可调）
- 日期参数、`--rate` 与 Tushare 客户端在清空之前校验/构造，参数写错不会清库
- 不传 `--yes` 时会列出将被清空的表并要求输入 `YES` 确认；`--all-tables` 会清空当前库全部基础表（含非本系统表），请谨慎使用
- `--skip-truncate` 不清空，按 `ingest_log` 水位线只补未入库的日期（没有水位线的表从起始日期拉取），快照表仍整体刷新，可安全重跑续传
- 脚本入口位于 `tmp_scripts/` 目录（已纳入版本管理）；重建编排逻辑在 `src/quant/maintenance.py`，便于测试与复用
- 预计耗时约 2 小时（行情约 1.2 万次调用、150 次/分钟；股东增减持按自然日抓取、90 次/分钟）
- 全量数据需预留数 GB MySQL 存储空间，请确认实例容量后再执行
- 重建不会清空 `hit_*`、`limit_*_daily` 等派生表；源数据重拉后需按需重算：`uv run quant hits update -s all --from-date 2018-01-01`、`uv run quant limit update --from-date 2018-01-01`（`limit_up_streak_daily` 默认起点为 2025-01-01，需全历史同样显式传 2018-01-01）

## 策略参数

内置策略（默认只选沪深主板，非ST、非次新、非停牌）：

| 策略 | 一句话逻辑 | 排序 |
|---|---|---|
| `ma_volume` | 5 日均线上穿 20 日均线 + 放量 | 成交额 |
| `turtle_trade` | 20 日新高 + 成交额过亿 + 阳线真涨 | 流通市值 |
| `high_tight_flag` | 强动量后高位窄幅缩量整理 | 成交额 |
| `limit_up_shakeout` | 昨日涨停、今日放量收阴但收盘守住昨收 | 成交额 |
| `uptrend_limit_down` | 上升趋势中放量跌停（错杀） | 成交额 |
| `rps_breakout` | 120 日 RPS≥90 且接近 120 日高点 | RPS |
| `rise_shrink_pullback` | 近 10 日涨超 20% 后缩量阴线回调 | 成交额 |
| `limit_up_tight_breakout` | 涨停后窄幅缩量整理 N 日再放量涨停 | 成交额 |
| `resistance_breakout` | 70 日窄幅平台后放量长阳突破平台高点 | 涨幅 |
| `limit_up_pullback` | 涨停后回调企稳，今日放量上涨的回马枪 | 量比 |
| `limit_up_cluster` | 近5日涨停密集（≥2连板或≥3板）+ 昨日涨停 + 今日放量不封板 | 成交额 |

- `configs/strategies/<策略名>.yaml`：策略参数（CLI 会自动读取同名文件）
- `uv run quant list` 展示的是代码默认参数；实际生效值以 `configs/strategies/<策略名>.yaml` 为准
- `limit_up_shakeout` 的“昨日涨停”使用 `stk_limit.up_limit` **交易所精确价**（`raw_close >= up_limit - 1e-9`），不再使用 9.5% 涨幅阈值；`up_limit` 缺失的交易日不视为涨停
- 新增/修改/暂时禁用/删除策略：见下方「策略变更标准操作流程」
- 因果约定（重要）：`generate_signals` 收到的是该股票整段已加载历史（含信号日之后的行情），策略必须只使用每行 `trade_date` 及之前的数据，禁止负向 `shift`、全序列归一化、反向窗口等引用未来行情的写法

## 策略变更标准操作流程

策略的派生数据只有一张表：`hit_<策略>`（`select` 运行时现算；性能/共振报告读取命中表后现算，无需额外派生表）。以下操作全部幂等、可重跑。

### 新增策略

1. 新建 `src/quant/strategies/<名称>.py`：`@register_strategy("<名称>")` + `Params(BaseModel)` + `warmup_days` + `generate_signals(bars)`（需要横截面数据时实现 `prepare(market)`），可参考 `ma_volume.py`；策略文件会被自动扫描注册，无需改注册代码
2. 新建 `configs/strategies/<名称>.yaml`（`strategy` + `params`，字段与 `Params` 一致）
3. `src/quant/data/schemas.py`：把名称加入 `HIT_STRATEGIES`（`HIT_TABLES` 自动派生；顺序影响 `-s all` 与报告中的排列）
4. `tests/test_schemas.py` 的策略元组断言同步；新增 `tests/test_strategy_<名称>.py`；README 策略表加一行
5. 建表并回填历史：

   ```bash
   uv run quant data init-db                                  # 创建 hit_<名称>（幂等）
   uv run quant hits update -s <名称> --from-date 2018-01-01  # 全历史回填；只想从某天开始就改成该日期
   ```

6. 验证：`uv run quant list`、`uv run quant select -s <名称>`、`uv run quant data status`

### 修改策略

- 只改参数：编辑 `configs/strategies/<名称>.yaml`
- 改逻辑：编辑 `src/quant/strategies/<名称>.py`，先过 `uv run pytest tests/test_strategy_<名称>.py -q`
- 重算命中表（**必须显式传 `--from-date`**，否则只从水位线增量追加、旧口径数据残留）：

  ```bash
  uv run quant hits update -s <名称> --from-date 2018-01-01
  ```

- 重算会先删除区间旧行；想保留旧口径结果做对比，先备份：`CREATE TABLE hit_<名称>_bak AS SELECT * FROM hit_<名称>;`
- 重算后可复核：用交易日历重算历史列自洽性，并与 `uv run quant select -s <名称>` 当日结果逐代码比对；依赖命中表的报告按需重跑
- 改了 `Params` 字段需同步 yaml；`warmup_days` 是有界回看的面板长度依据，必须声明为 ≥ 策略自身最大窗口（声明偏小会导致增量命中算错）；调大策略窗口参数时记得同步调大 `warmup_days`

### 暂时禁用策略

与删除的区别：不删任何数据，保留配置与水位线，随时可恢复；命中表和历史命中继续留在库中。

1. 策略文件改名：`src/quant/strategies/<名称>.py` → `_<名称>.py`（下划线开头会被自动发现跳过，策略即从 `quant list`、`hits update -s all` 中消失）
2. 测试文件同步改名：`tests/test_strategy_<名称>.py` → `_test_strategy_<名称>.py`（pytest 不收集下划线开头的文件，避免因策略未注册而失败）
3. `src/quant/data/schemas.py` 的 `HIT_STRATEGIES` 移除该名；`tests/test_schemas.py` 元组断言同步——共振报告和本地 `tmp_scripts/daily_update.py` 随即不再包含该策略
4. 以下内容都不要动：`configs/strategies/<名称>.yaml`、数据库表 `hit_<名称>`、`ingest_log` 中 `hit_<名称>` 的水位线
5. 验证：`uv run quant list` 不再出现、`uv run pytest -q` 通过；本地 `tmp_scripts/daily_update.py` 不会把该表误报为"未追平"
6. 恢复启用：文件改回原名、名字加回 `HIT_STRATEGIES`（测试同步），然后从旧水位线自动补齐禁用期间缺失的数据：

   ```bash
   uv run quant hits update -s <名称>     # 不带 --from-date：从旧水位线续算，自动补缺口
   ```

   若禁用期间还改过参数或逻辑，改为 `--from-date 2018-01-01` 全量重算。

### 删除策略

1. 删 `src/quant/strategies/<名称>.py`、`configs/strategies/<名称>.yaml`、`tests/test_strategy_<名称>.py`
2. `src/quant/data/schemas.py` 的 `HIT_STRATEGIES` 移除该名（否则下次 `data init-db` 会把表建回来）；`tests/test_schemas.py` 元组断言同步；README 策略表删行
3. 数据库清理：

   ```sql
   DROP TABLE `hit_<名称>`;
   DELETE FROM ingest_log WHERE task_name = 'hit_<名称>';
   ```

4. 验证：`uv run quant data status` 不再出现该表、`uv run quant list` 不再列出、`uv run pytest -q` 通过

> 表删除后数据不可恢复，想留档先备份：`CREATE TABLE hit_<名称>_bak AS SELECT * FROM hit_<名称>;`

## 涨停洗盘研究包（limit_up_shakeout）

`limit_up_shakeout`（涨停洗盘）的研究代码统一放在 `src/quant/research/shakeout/`，不再散落在 `tmp_scripts/`；`tmp_scripts/` 只保留每日更新与重建入口。

- `returns.py`：公共数据加载、二次筛选与现金逐笔回测（其余研究工具复用它）
- `compound.py`：单账户复利回测
- `live_compound.py`：实盘 A/B 组共享资金复利回测
- `live.py`：A/B 分组与实盘模拟规则（实盘卡与回测共用）
- `board.py` / `hf.py`：信号日炸板五分钟核验与 Hugging Face 备用行情
- `events.py` / `search.py` / `diagnostics.py` / `forward.py` / `forward_checks.py`：事件研究与稳健性复核
- `exits.py` / `account.py` / `charts.py`：止盈分档、账户模型与图表
- `tools/`：专项分析、网格搜索与组合研究工具

统一入口为 `uv run python -m quant.research.shakeout <子命令>`，运行 `--help` 可查看全部子命令：

```powershell
uv run python -m quant.research.shakeout --help
uv run python -m quant.research.shakeout returns --board-break-mode touch --report
uv run python -m quant.research.shakeout compound --board-break-mode no_touch --report
uv run python -m quant.research.shakeout live
uv run python -m quant.research.shakeout returns --board-break-mode any --report
```

现金和复利回测共用以下选项。每次运行按一套筛选条件处理，不自动合并 A、B 组。
当前实盘 A/B 两组共享资金、每笔 15%、默认 2018 年起 20 万初始资金的复利回测用
`live` 子命令（默认只读本地五分钟缓存，缺失按无法判定放弃；加 `--fetch-board` 才联网补取）。
实盘卡和 `live` 的 A 组只选未触板股票。0 < 量比 < 1.5 时要求 0 < 成交额 < 2 亿（含不足 1 亿），1.5 ≤ 量比 ≤ 4 时要求 1 亿 ≤ 成交额 < 5 亿。两档合并抽签，每日最多 3 只，隔夜限价按收盘价上浮 1% 向下取分，不超过次日涨停价。量比低于 1.5 不转 B 组。
实盘卡和 `live` 复利回测使用信号日自由流通换手率（`daily_basic.turnover_rate_f`），普通换手率不参与筛选。A 组要求严格小于 23%。B 组量比范围为 [1.5, 5]，**量比 > 4 且自由流通换手率 ≥ 30% 时排除**，不进入次日观察或抽签。量比恰好 4 时不触发这条规则。若自由流通换手率缺失或无效，导致无法确认 A 组资格或无法核验量比大于 4 的 B 组候选，列为待核验，暂不参与。
复利回测报告会按年、季度、月（按买入日归属）汇总已平仓交易的胜率与大亏情况，大亏默认指单笔净收益率不高于 -5%，可用 `--big-loss` 调整阈值（如 `--big-loss -0.10` 表示 -10%）。
现金回测（`returns`）会输出全部/按年/按季度/按月的盈亏比与大亏率，大亏默认指单笔净收益率不高于 -8%，可在 `returns.py` 顶部修改 `DEFAULT_BIG_LOSS_PCT`（或用 `--big-loss-pct 8` 覆盖）；生成报告时同时写入 `report.md` 与 `cash_period_stats.csv`。

| `--board-break-mode` | 信号日条件（可多选，默认值见 `returns.DEFAULT_BOARD_BREAK_MODE`） |
|---|---|
| `break` | 收盘未封，存在完整五分钟封板窗口，开高低收全为涨停价且五分钟合计成交量大于零 |
| `touch` | 触板且收盘未封，已核验不存在符合所选口径的五分钟封板窗口 |
| `no_touch` | 不触板：最高价低于涨停价 |
| `any` | 不限 |

`break`、`touch`、`no_touch` 两两不相交；可用 `--board-break-mode break touch` 或逗号分隔多选（`any` 不能与其他条件混选）。无法核验五分钟线的触板样本不归入 `break`/`touch`，仅在 `any` 下保留。
现金回测 `returns` 和普通复利回测 `compound` 默认使用 `--board-window rolling`，以一分钟为步长，上午和下午分开检查。比如 09:37 封板、09:43 打开，若结束于 09:38 至 09:42 的五根一分钟线全部在涨停价且合计有成交，就能识别 09:37～09:42 的封板。分钟线无法证明逐秒封单，也可能漏掉起止都在分钟内部、凑不满五根完整分钟线的封板。
用 `--board-window fixed` 复现原固定五分钟口径。实盘卡与 A+B 实盘回测仍用固定窗口。

现金和复利回测只核验通过其他条件的触板回落样本。完整固定封板线可直接确认炸板。若固定线未封满，同一半日内相邻两根均触板，或首根可能受集合竞价影响，滚动模式会再读一分钟线。需要复核但缺数据或核验失败时标为未知。
优先用 BaoStock 不复权五分钟线，缺失或核验失败时，使用
[Hugging Face 公开快照](https://huggingface.co/datasets/neigezhu/china-a-share-1min-ohlcv) 的一分钟线补判。
一分钟线须覆盖 09:31～11:30、13:01～15:00 共 240 个结束时点。单列的 09:30 集合竞价用于日线核对和合成首根固定线，不单独计作滚动窗口的一分钟。
逐笔表保留固定线根数，另列“信号日炸板判定口径”和“滚动复核首个封板时段”。固定线数为零时也可能滚动炸板，以“信号日是否炸板”为准。快照可能缺少近期行情，实盘推送仍只用 BaoStock。

BaoStock 和 Hugging Face 行情按股票和日期分别缓存到 `data_cache/shakeout_5m/` 和 `data_cache/shakeout_hf_1m/`，支持 `QUANT_CACHE_DIR`。
滚动复核缺少 HF 文件时，也可读取本地 `data_cache/shakeout_tdx_1m/YYYY/代码.市场_YYYYMMDD.csv`。通达信缓存沿用 HF 的不复权分钟字段和时间校验，额外标记 `source=tdx_transactions` 的文件在报告中显示为“通达信分笔合成”。`--fetch-board` 不会自动下载通达信行情。
已有备用缓存时可直接复核，`--board-cache-only` 禁止分钟行情联网补取，日线和命中仍从 MySQL 读取。
默认是否只读缓存由 `returns.DEFAULT_BOARD_CACHE_ONLY` 控制。首次复核可用
`uv run python -m quant.research.shakeout returns --board-break-mode touch --fetch-board --report` 允许联网补取并缓存。后续调参可改用 `--board-cache-only`。
日线精确取数最多同时查询 3 批（`returns.PRICE_QUERY_WORKERS`）。BaoStock 保持单会话顺序查询，
仅备用 HF 补取最多并行 4 条（`board.HF_WORKERS`）。本地标准格式缓存直接核验，其他格式沿用原解析流程。
五分钟线须覆盖全部 48 个时段，开盘、最高、收盘须与日线一致。仅最低价不同会在逐笔表标注，刺破判断仍用项目日线。
无法判定的记录不进入 `break`、`touch`、`no_touch`，仅 `any` 保留。比较不同口径时请一并检查报告中的缺失数量。
旧版逐笔表没有五分钟核验列，只能按原来的触板口径解读。该筛选不改变策略命中表，无需重建。

## 输出位置

- `outputs/select/<日期>_<策略>.csv`：`quant select` 选股结果
- `outputs/limitup_shakeout_*_<时间戳>/`：`quant.research.shakeout` 研究工具生成的报告、CSV 与图
- Parquet 缓存 `data_cache/`、日志 `logs/`、报告 `outputs/` 均已 gitignore；`tmp_scripts/` 已纳入版本管理

## 测试

```bash
uv run pytest                              # 单元测试
$env:RUN_INTEGRATION=1; uv run pytest -m integration   # 真实 MySQL/Tushare 集成测试
```

- 覆盖范围含因果性测试（策略仅用 T 日及之前数据）

## 风险提示

本系统仅用于个人研究与学习，不构成任何投资建议。历史选股结果不代表未来收益。
