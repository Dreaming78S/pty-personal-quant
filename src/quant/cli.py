import sys

import typer

app = typer.Typer(help="A股量化选股系统", no_args_is_help=True)
data_app = typer.Typer(help="数据管理", no_args_is_help=True)
hits_app = typer.Typer(help="策略历史命中", no_args_is_help=True)
limit_app = typer.Typer(help="涨跌停股", no_args_is_help=True)
app.add_typer(data_app, name="data")
app.add_typer(hits_app, name="hits")
app.add_typer(limit_app, name="limit")


def _ensure_utf8_output() -> None:
    """把控制台输出切到 UTF-8，避免 Windows GBK 下无法编码 `•` / 箭头。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 测试捕获流、已关闭流或特殊终端：保持原编码，不影响命令执行
            pass


@app.callback()
def _chdir_to_project_root() -> None:
    import os
    from pathlib import Path

    _ensure_utf8_output()
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and Path.cwd().resolve() != root:
        typer.echo(f"工作目录已切换到项目根：{root}")
        os.chdir(root)


@data_app.command("init-db")
def data_init_db() -> None:
    """在 MySQL 中创建全部数据表（含 hit_<策略> 与涨跌停派生表）并对已有表执行结构迁移（幂等）。"""
    from quant.data import schemas

    names = (schemas.create_all() + schemas.create_hit_tables()
             + schemas.create_limit_tables())
    typer.echo(f"已创建/确认 {len(names)} 张表：{', '.join(names)}")
    migrated = schemas.migrate() + schemas.migrate_hit_columns()
    if migrated:
        typer.echo(f"已执行 {len(migrated)} 项结构变更：{', '.join(migrated)}")


@data_app.command("update")
def data_update(
    table: str = typer.Option(None, "--table", "-t", help="只更新指定表，缺省全部"),
    from_date: str = typer.Option(None, "--from-date", help="起始日期，如 2024-01-02"),
    to_date: str = typer.Option(None, "--to-date", help="结束日期，如 2024-01-31"),
) -> None:
    """从 Tushare 增量入库（可中断续跑）。"""
    from quant.data import ingest
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    start = to_yyyymmdd(from_date) if from_date else None
    end = to_yyyymmdd(to_date) if to_date else None
    if table:
        results = {table: ingest.update(table, from_date=start, to_date=end)}
    else:
        results = ingest.update_all(from_date=start, to_date=end)
    for name, rows in results.items():
        typer.echo(f"{name}: 已写入 {rows} 行")


@data_app.command("status")
def data_status() -> None:
    """显示各表行数、水位线与本地缓存状态。"""
    import pandas as pd

    from quant.data import cache, db, schemas

    try:
        db.scalar("SELECT 1")
    except Exception as exc:  # noqa: BLE001 - 连接失败时给出明确提示
        typer.echo(f"数据库连接失败：{exc}")
        raise typer.Exit(code=1)

    rows = []
    for name in [*schemas.TABLES, *schemas.HIT_TABLES, *schemas.LIMIT_TABLES]:
        is_derived = (name in schemas.HIT_TABLES
                      or name in schemas.LIMIT_TABLES)
        task = name
        try:
            count = db.scalar(f"SELECT COUNT(*) FROM `{name}`")
        except Exception:  # noqa: BLE001 - 表不存在时提示即可
            count = "表不存在"
        if name == "ingest_log":
            watermark = "-"
        else:
            try:
                watermark = db.scalar(
                    "SELECT last_trade_date FROM ingest_log WHERE task_name=%s", (task,)
                ) or "-"
            except Exception:  # noqa: BLE001 - 水位线表缺失时留空
                watermark = "-"
        rows.append({
            "表": name,
            "行数": count,
            "水位线": watermark,
            "缓存": "-" if is_derived else ("有" if cache.cache_path(name).exists() else "无"),
        })
    typer.echo(pd.DataFrame(rows).to_string(index=False))


@hits_app.command("update")
def hits_update(
    strategy: str = typer.Option("all", "--strategy", "-s",
                                 help="all、策略名或逗号组合"),
    from_date: str = typer.Option(None, "--from-date",
                                  help="起始日期（指定时先清空区间再重算），缺省从水位线或 2018-01-01 续跑"),
    to_date: str = typer.Option(None, "--to-date", help="结束日期，缺省最新交易日"),
) -> None:
    """按策略回填/增量写入历史命中表 hit_<策略>。"""
    from quant.engine import hits
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    results = hits.fill_hits(
        strategy,
        from_date=to_yyyymmdd(from_date) if from_date else None,
        to_date=to_yyyymmdd(to_date) if to_date else None,
    )
    for name, rows in results.items():
        typer.echo(f"hit_{name}: 已写入 {rows} 行")


@limit_app.command("update")
def limit_update(
    from_date: str = typer.Option(None, "--from-date",
                                  help="起始日期（指定时先清空区间再重算），缺省从水位线或默认起点（2018-01-01，连板梯队表 2025-01-01）续跑"),
    to_date: str = typer.Option(None, "--to-date", help="结束日期，缺省最新交易日"),
) -> None:
    """回填/增量写入主板涨停、跌停股表与连板梯队表 limit_up_daily、limit_down_daily、limit_up_streak_daily。"""
    from quant.engine import limits
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    results = limits.fill_limits(
        from_date=to_yyyymmdd(from_date) if from_date else None,
        to_date=to_yyyymmdd(to_date) if to_date else None,
    )
    for name, rows in results.items():
        typer.echo(f"{name}: 已写入 {rows} 行")


@app.command("notify")
def notify_cmd(
    strategy: str = typer.Option(None, "--strategy", "-s",
                                 help="缺省发五张卡，all 发全部策略卡，可指定策略名或逗号组合"),
    live: bool = typer.Option(False, "--live", help="只推送涨停洗盘实盘计划卡"),
    date: str = typer.Option(None, "--date", "-d",
                             help="交易日，缺省最新；非交易日自动回退"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只打印消息不发送"),
    co: bool = typer.Option(True, "--co/--no-co",
                            help="是否附带多策略共振卡片（仅 --strategy 有效）"),
) -> None:
    """推送飞书卡片。默认包含独立的涨停洗盘实盘计划。"""
    from quant.engine import notify
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    if live:
        if strategy:
            raise typer.BadParameter("--live 不能与 --strategy 同时使用")
        strategy = notify.LIVE_SELECTOR
    target = to_yyyymmdd(date) if date else None
    if dry_run:
        messages = (notify.build_default_messages(target)
                    if strategy in (None, "")
                    else notify.build_messages(strategy, target, include_co=co))
        for name, message in messages.items():
            typer.echo(f"----- {name} -----")
            typer.echo(notify.render_text(message))
        return
    results = notify.notify_hits(strategy, target, include_co=co)
    failed = False
    for name, status in results.items():
        typer.echo(f"{name}: {status}")
        failed = failed or status.startswith("失败")
    if failed:
        raise typer.Exit(code=1)


@app.command("recommend")
def recommend_cmd(
    date: str = typer.Option(None, "--date", "-d",
                             help="交易日，缺省最新；非交易日自动回退"),
) -> None:
    """显示当日最终推荐（七个指数闸门 + 分层），只读不推送。"""
    import pandas as pd

    from quant.engine import recommend as rec
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    target = to_yyyymmdd(date) if date else None
    try:
        result = rec.build_recommendations(target, ignore_gate=True)
    except ValueError as exc:
        typer.echo(f"无法生成推荐：{exc}")
        raise typer.Exit(code=1) from exc

    config = rec.load_config()
    open_count = sum(1 for s in result.index_statuses if s.above)
    typer.echo(
        f"环境闸门：{open_count}/{len(result.index_statuses)} 个指数站上 "
        f"{config.gate_ma_days} 日均线"
    )
    for s in result.index_statuses:
        arrow = "↑" if s.above else "↓"
        typer.echo(
            f"• {s.name} {s.close:.2f} / "
            f"MA{config.gate_ma_days} {s.ma:.2f} {arrow}"
        )

    rows = []
    for pick in (*result.primary, *result.secondary):
        detail = "、".join(f"{label}({rank})" for label, rank in pick.hits)
        rows.append({
            "档位": pick.tier,
            "名称": pick.name,
            "代码": pick.ts_code,
            "行业": pick.industry,
            "收盘": pick.raw_close,
            "成交额千": pick.amount,
            "共振数": pick.co_count,
            "理由": detail,
        })
    if rows:
        typer.echo(pd.DataFrame(rows).to_string(index=False))
        typer.echo("纪律：T+1 开盘买入，T+2 收盘卖出（最多持有到 T+3）")
    else:
        typer.echo("今日无符合推荐条件的股票。")


@app.command("list")
def list_strategies_cmd() -> None:
    """列出已注册策略及其默认参数。"""
    from quant.strategies.base import list_strategies

    for name, cls in sorted(list_strategies().items()):
        schema = cls.Params.model_json_schema().get("properties", {})
        params = "，".join(
            f"{key}={spec.get('default', '?')}" for key, spec in schema.items()
        ) or "无参数"
        typer.echo(f"{name}: {params}")


VALID_BOARDS = ("main", "gem", "star", "bse")


def _parse_boards(value: str) -> tuple[str, ...] | None:
    value = value.strip().lower()
    if value in ("", "all"):
        return None
    parts = tuple(part.strip() for part in value.split(",") if part.strip())
    if not parts:
        return None
    if "all" in parts:
        raise typer.BadParameter(
            f"all 不能与其他板块名混用（收到：{value}）；"
            "如需不限板块请单独使用 --boards all")
    unknown = [part for part in parts if part not in VALID_BOARDS]
    if unknown:
        raise typer.BadParameter(
            f"未知板块：{'、'.join(unknown)}；"
            f"可选值为 {'、'.join(VALID_BOARDS)}，或用 all 表示不限")
    return parts


@app.command("select")
def select(
    strategy: str = typer.Option(..., "--strategy", "-s", help="策略名"),
    date: str = typer.Option(None, "--date", "-d", help="交易日，缺省最新；非交易日自动回退"),
    top: int = typer.Option(0, "--top", "-n", help="输出数量，0 表示全部命中"),
    rank_by: str = typer.Option("amount", "--rank-by", help="排序字段"),
    boards: str = typer.Option("main", "--boards",
                               help="板块过滤，逗号分隔 main/gem/star/bse；all 表示不限"),
) -> None:
    """按策略筛选个股并输出 CSV。"""
    from pathlib import Path

    from quant.data import cache
    from quant.engine import loader, selection, report
    from quant.strategies.base import get_strategy, load_strategy_config
    from quant.utils.dates import to_yyyymmdd
    from quant.utils.logging import setup_logging

    setup_logging()
    params: dict = {}
    config_path = Path("configs/strategies") / f"{strategy}.yaml"
    if config_path.exists():
        _, params = load_strategy_config(config_path)
    strat = get_strategy(strategy, **params)

    cache.ensure_all()
    target = loader.resolve_trade_date(to_yyyymmdd(date) if date else None)
    market = loader.load_market_data(
        start=target, end=target, warmup_days=strat.warmup_days)
    result = selection.run_selection(
        strat, target, top_n=top if top > 0 else None, market=market,
        filters=loader.UniverseFilters(allowed_boards=_parse_boards(boards)),
        rank_by=rank_by)
    typer.echo(result.to_string(index=False))
    path = report.save_selection(result, target, strategy)
    typer.echo(f"已保存：{path}")
