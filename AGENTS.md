# AGENTS.md

个人 A 股量化系统。README.md 是权威操作指南（中文）；本文件只记录容易踩的坑。

## 环境与验证

- Python 3.12 由 `uv` 管理。始终用 `uv run ...`；初始化用 `uv sync`。
- 涉及 MySQL/Tushare 的操作需要 `.env`（从 `.env.example` 复制）。单元测试离线运行，无需 `.env`。
- 仓库未配置 lint、格式化、类型检查或 CI。用以下命令验证：
  - `uv run pytest -q`（全部离线测试）
  - `uv run pytest tests/test_hits.py::test_name -q`（单个测试）
  - `$env:RUN_INTEGRATION=1; uv run pytest -m integration`（真实 MySQL/Tushare）
- 保持现有风格：CLI/帮助/日志/用户文案和文档用中文；提交信息用英文 Conventional Commits（`fix: ...`、`feat: ...`、`docs: ...`）。
- 本地网络环境：代理软件偶尔开启，端口不固定且可能不可用。不要在全局 Git 配置里写死 `http.proxy`（当前已移除，默认直连）。直连可用时直接 `git push`；需要代理时只对本次命令指定当前端口：`git -c http.proxy=http://127.0.0.1:<port> -c https.proxy=http://127.0.0.1:<port> push`，或临时设置 `HTTPS_PROXY`。推送卡住/失败时可临时清空代理排查：`git -c http.proxy= -c https.proxy= push`。

## 入口与数据流

- `quant` 命令 -> `src/quant/cli.py:app`。CLI 会切换到仓库根目录，因此 `.env` 和 `configs/*` 能正确解析。直接调用库函数时也必须在仓库根目录运行。
- Tushare -> MySQL（数据真源）-> `data_cache/` 下的 Parquet 镜像（`QUANT_CACHE_DIR` 可覆盖）-> `engine/loader.py` -> 策略/选股。
- `quant data update` 只写 MySQL。以下命令会通过 `ensure_all` / `ensure=True` 刷新镜像：`select`、`hits update`、`limit update`。`data status`、`recommend`、`notify` 不会刷新镜像。运行 `recommend` / `notify` 前先执行 `hits update`；默认 `notify` 的“今日最终推荐”还依赖本地 `index_daily` 缓存，缓存缺失时先执行 `quant data update -t index_daily`。
- 镜像增量合并走 Arrow（`cache._merge_write_arrow`）：直读 parquet、零拷贝拼接、直写回，避免千万行大表 pandas 化的数 GB 峰值（2026-12-07 定时任务即因此 ArrowMemoryError 未推送）；类型对齐失败自动退回 pandas 合并。无增量时只推进 meta 水位线、不重写镜像，别用 parquet 的 mtime 判断是否刷新过。
- 日期在 MySQL 中是 `CHAR(8)` 的 `YYYYMMDD`；CLI 也接受 `YYYY-MM-DD`。`amount` 单位是千元，`circ_mv` 单位是万元。行情面板包含后复权 `open/high/low/close` 和 `raw_*`；涨跌停判断用 `raw_close` 对 `raw_pre_close`（交易所除权后昨收，或 `up_limit/down_limit`），停牌判断用 `suspended`。
- `src/quant/data/schemas.py` 是表注册表：`TABLES`（入库表）、`HIT_TABLES`（由 `HIT_STRATEGIES` 派生）、`LIMIT_TABLES`（涨跌停派生表）。`quant data init-db` 幂等。已有表加列需要在 `MIGRATIONS`/`WIDENINGS`（hit 表用 `HIT_ADDED_COLUMNS`）登记；删列登记 `COLUMN_DROPS`，并同步改 DDL、列元组、策略 `hit_details` 输出与 README/docs 字段说明，随后 `hits update -s <策略> --from-date` 重算该表；新增源表需要 `ingest.SPECS` 条目；否则现有库或 `data update` 会漏掉。
- `tmp_scripts/` 已纳入版本管理（`scripts/` 仍被 gitignore）；持久逻辑仍应放在 `src/quant`：生产链路逻辑放 `engine/`，收益研究等可复用辅助放 `research/`，`tmp_scripts/` 只放入口脚本。重建 CLI 逻辑在 `maintenance.py`（`parse_rebuild_args` / `run_rebuild_cli`）；`tests/test_rebuild_script.py`、`tests/test_multi_strategy_report.py` 只测库函数，不依赖本地 `tmp_scripts/`，全新克隆也能通过。
- 每日盘后定时任务：Windows 任务 `MyAStockQuant_DailyUpdate` 在周一至周五 17:30 执行 `tmp_scripts/daily_update_task.cmd` -> `tmp_scripts/daily_update.py`，依次做行情更新、命中表更新、涨跌停与连板梯队表更新、状态校验和默认 `notify`（4 张卡）；非交易日跳过推送，日志在 `logs/daily_update.log`。任一步失败会返回非零退出码并推一张红色“量化任务异常”告警卡（webhook 未配置或飞书不可用时只写日志）；MySQL 建连瞬断（2003/2013）由 `db.get_connection` 重试 2 次。
- 这台任务机曾两次（2026-12-07、2026-12-14）因 Windows 提交内存耗尽导致定时任务 OOM：12-07 是管道自身臃肿（已改有界回看 + Arrow 缓存合并），12-14 是 Chat2DB 巨型 debug.log（曾膨胀到 172GB）把 D 盘塞满、页面文件无法扩张。现已把 D: 页面文件固定为 24GB（提交上限 ~38GB，12-14 重启生效），日常增量（峰值 ~2GB）与 `--from-date 2018-01-01` 全量重建（峰值 ~9.5GB）在常规晚间负载下均无需专门腾内存。若再报 `malloc of size ... failed`，先查提交余量（`Win32_OperatingSystem.FreeVirtualMemory`）和 D 盘剩余空间；Chat2DB 的 debug.log 会持续增长，注意定期清理或调低其日志级别。`daily_update_task.cmd` 带 `python -u`：stdout 块缓冲会把整段 print 输出挪到日志末尾，曾把一次运行伪装成“两次运行”，排查时别被日志顺序假象误导。
- `daily.high/low` 以 Tushare `daily` 为准。

## 策略与命中表

- 在 `src/quant/strategies/` 放非下划线开头的模块并用 `@register_strategy`，会自动发现；`_name.py` 表示禁用发现。
- 实际生效参数来自 `configs/strategies/<name>.yaml`；`quant list` 只打印代码默认值。修改 `Params` 字段时必须同步 YAML。
- 因果性：策略拿到的是整段已加载历史，包含信号日之后的行。只能使用当前/过去行；禁止负向 `shift`、全序列归一化、未来窗口。选股和部分策略有因果性测试。横截面策略实现 `prepare(market)` 且必须返回副本；`rank()` 可覆盖默认的 `amount` 排序分。
- pandas 3 Copy-on-Write 内存约定（全历史面板千万行，冗余拷贝曾连续 OOM）：`prepare` 隔离入参用 `market.copy(deep=False)` 即可，禁止无谓深拷贝；`.loc` 行筛选已物化独立帧，不要再串 `.copy()`；`selection._compute_signals` 是列式装配（分组块逐列合并、随并随释），不要改回“分组帧列表 + 末尾一次 `pd.concat`”的双份峰值写法。
- 面板加载是有界回看，不要改回 `history_warmup_days` 全历史：`hits.fill_hits` 用 max(各策略 `warmup_days`)+`PANEL_WARMUP_MARGIN`（窗口都是有界的，当前最长 rps_breakout 121 日）；`limits.fill_limits` 用 `STREAK_WARMUP_DAYS`（连板数余量）。新增策略必须把 `warmup_days` 声明为 ≥ 自身最大窗口，否则增量命中会算错。`limit_up_shakeout` 曾有的连板数列已按用户要求删除，勿再引入无界窗口字段。
- 每个已注册策略都必须出现在 `HIT_STRATEGIES`，否则 `hits update -s all` 会指向不存在的表。增删名字时同步更新 `tests/test_schemas.py` 的元组断言。
- 新策略默认使用通用命中表字段（`HIT_COLUMNS`，与 `hit_ma_volume` 相同），不要预先加入 `CUSTOM_HIT_COLUMNS`；只有用户明确要求重新设计某张命中表时，才登记定制列与 DDL。
- `hit_<策略>` 表是派生数据：不参与 Tushare 抓取、缓存或夜间全量重建清空。`hits update -s X` 从 `ingest_log` 增量写入；缺省从 2018-01-01 起（`limit_up_pullback` 默认 2024-01-01、`limit_up_cluster` 默认 2025-01-01），显式 `--from-date` 会先删除再重算该区间。改策略逻辑或参数后必须传 `--from-date`（如 2018-01-01），否则旧行会残留。
- 新增策略还需要 `tests/test_strategy_<name>.py`、README 策略表一行，然后执行 `data init-db` 和 `hits update -s <name> --from-date 2018-01-01`（`limit_up_pullback` 按默认起点 2024-01-01、`limit_up_cluster` 按默认起点 2025-01-01）。完整清单见 README「策略变更标准操作流程」。
- `limit_up_daily` / `limit_down_daily` / `limit_up_streak_daily` 是行情派生表：只统计收盘封板，严格按 `60`/`00` 开头选主板，非当日 ST、非次新（上市满 60 个交易日）、非停牌；`raw_close` 对 `stk_limit.up_limit/down_limit` 判定。梯队表只记 2 连板及以上、超 10 板按 10 记（真实连板数在 `limit_up_daily.streak`），默认起点 2025-01-01。`quant limit update` 从 `ingest_log` 增量写入，显式 `--from-date` 先删区间再重算；水位线只前进。
- 入库水位线只前进；显式 `--from-date` 会重拉更早日期，但不会回退水位线。

## 选股不变量

- 默认股票池：主板、非 ST、上市满 60 日、非停牌。`select --boards all`（或逗号列表）可放宽。`loader` 以 `stock_basic` 的 `ts_code` 为准过滤旧代码别名（如 `000022.SZ`、`000043.SZ`、`300114.SZ`）。
- `recommend` 和默认 `notify` 读取 `hit_*` 表，并要求所有 `HIT_STRATEGIES` 水位线 >= 目标日期，否则报错。`recommend` 使用 `ignore_gate=True`，闸门关闭时仍列出股票；展示的 7 个指数状态是真实的。规则在 `configs/recommend.yaml`（`max_picks` 是顶层字段，分层配置在 `tiers` 下）。
- `notify` 默认发 4 张卡（今日最终推荐 + 趋势跌停/涨停洗盘 + 涨停洗盘明细 + 多策略共振）；`-s <策略名>` 发该策略卡 + 多策略共振，`-s all` 发全部策略卡 + 多策略共振 + 5日复合共振；`--no-co` 跳过共振类卡片。`--dry-run` 不需要 webhook；真实发送需要 `FEISHU_WEBHOOK_URL`。

## 参考文档

- `README.md`：命令、每日流程、策略新增/修改/禁用/删除、数据升级与重建。
- `docs/my-strategies.md`：各策略公式与参数（以 YAML 为准）。
- `docs/TushareAPI.md`：Tushare 上游字段参考。
- 历史 `docs/superpowers/` 方案/规格已删除，不再维护；以 README、`docs/my-strategies.md` 和当前代码为准。
