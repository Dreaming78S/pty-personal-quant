from decimal import (
    Decimal,
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    InvalidOperation,
)


# ============================================================
# 一、核心策略参数（根据自己的需求修改）
# ============================================================

LOWER_RATIO = "0.955"  # 正式开盘涨跌幅下限
UPPER_RATIO = "0.992"  # 正式开盘涨跌幅上限
MAX_BUY_RATIO = "1.02"  # 相对于昨收价的最高买入价格比例


# ============================================================
# 二、固定配置
# ============================================================

LIMIT_RATIO = "0.10"  # 沪深普通主板涨跌停幅度
TICK = "0.01"  # 最小价格变动单位
BUY_QUANTITY = 100  # 每次买入数量

# 是否允许初始基准价超过当日涨停价
ALLOW_BASE_ABOVE_LIMIT = True

# 软件参数限制，None 表示不额外限制
MAX_BASE_PRICE = None
MAX_BUY_STEP = None
MAX_SELL_STEP = None


# ============================================================
# 三、基础工具
# ============================================================


def D(value):
    return Decimal(str(value))


def ceil_tick(value, tick):
    return (value / tick).to_integral_value(rounding=ROUND_CEILING) * tick


def floor_tick(value, tick):
    return (value / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def round_tick(value, tick):
    return (value / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick


def to_ticks(value, tick):
    return int(value / tick)


def section(title):
    print(f"\n【{title}】")
    print("-" * 64)


# ============================================================
# 四、智能网格优化
# ============================================================


def optimize_grid(
    limit_down,
    limit_up,
    strict_a,
    strict_u,
    tick,
):

    low = to_ticks(limit_down, tick)
    high = to_ticks(limit_up, tick)

    strict_low = to_ticks(strict_a, tick)
    strict_high = to_ticks(strict_u, tick)

    base_cap = None if ALLOW_BASE_ABOVE_LIMIT else high

    def parse_cap(value):

        if value is None:
            return None

        v = D(value)

        if not v.is_finite() or v <= 0:
            raise ValueError("软件参数限制必须大于0")

        return to_ticks(floor_tick(v, tick), tick)

    custom_cap = parse_cap(MAX_BASE_PRICE)
    buy_cap = parse_cap(MAX_BUY_STEP)
    sell_cap = parse_cap(MAX_SELL_STEP)

    if custom_cap is not None:
        base_cap = custom_cap if base_cap is None else min(base_cap, custom_cap)

    best = None
    best_score = None

    for u in range(strict_high, high + 1):
        width = u - low

        if base_cap is not None:
            width = min(
                width,
                base_cap - u - 1,
            )

        if buy_cap is not None:
            width = min(width, buy_cap - 1)

        if sell_cap is not None:
            width = min(width, (sell_cap - 2) // 2)

        if width < 0:
            continue

        a = u - width

        # 必须覆盖严格开盘筛选区间
        if a > strict_low:
            continue

        q = width + 1
        b = u + q
        s = b - a + 1

        lower_buffer = strict_low - a
        upper_buffer = u - strict_high

        score = (
            width,
            min(lower_buffer, upper_buffer),
            -abs(lower_buffer - upper_buffer),
        )

        if best_score is None or score > best_score:
            best_score = score

            best = {
                "a": D(a) * tick,
                "u": D(u) * tick,
                "b": D(b) * tick,
                "p0": D(b) * tick,
                "q": D(q) * tick,
                "s": D(s) * tick,
            }

    if best is None:
        raise ValueError("当前软件参数限制下不存在可行网格方案")

    return best


# ============================================================
# 五、主计算函数
# ============================================================


def calculate_grid(close_price):

    x = D(close_price)

    tick = D(TICK)
    lower_ratio = D(LOWER_RATIO)
    upper_ratio = D(UPPER_RATIO)
    max_buy_ratio = D(MAX_BUY_RATIO)
    limit_ratio = D(LIMIT_RATIO)

    # --------------------------------------------------------
    # 1. 参数验证
    # --------------------------------------------------------

    values = (
        x,
        tick,
        lower_ratio,
        upper_ratio,
        max_buy_ratio,
        limit_ratio,
    )

    if not all(v.is_finite() for v in values):
        raise ValueError("参数必须为有限数值")

    if x <= 0 or tick <= 0:
        raise ValueError("价格必须大于0")

    if x % tick != 0:
        raise ValueError("收盘价不符合最小报价单位")

    if not 0 < lower_ratio <= upper_ratio:
        raise ValueError("开盘涨跌幅参数错误")

    if max_buy_ratio <= 0:
        raise ValueError("最高买入价格比例必须大于0")

    if not 0 < limit_ratio < 1:
        raise ValueError("涨跌停比例错误")

    # --------------------------------------------------------
    # 2. 严格开盘筛选区间
    # --------------------------------------------------------

    raw_lower = x * lower_ratio
    raw_upper = x * upper_ratio

    strict_a = ceil_tick(raw_lower, tick)
    strict_u = floor_tick(raw_upper, tick)

    if strict_a > strict_u:
        raise ValueError("严格筛选区间不存在合法报价")

    # --------------------------------------------------------
    # 3. 计算当日涨跌停价格
    # --------------------------------------------------------

    limit_down = round_tick(
        x * (1 - limit_ratio),
        tick,
    )

    limit_up = round_tick(
        x * (1 + limit_ratio),
        tick,
    )

    if not 0 < limit_down <= x <= limit_up:
        raise ValueError("计算出的涨跌停价格不合法")

    if strict_a < limit_down or strict_u > limit_up:
        raise ValueError("严格筛选区间超出涨跌停范围")

    # --------------------------------------------------------
    # 4. 基于昨收价计算固定买入限价
    # --------------------------------------------------------

    raw_max_buy_price = x * max_buy_ratio

    max_buy_price = min(
        floor_tick(raw_max_buy_price, tick),
        limit_up,
    )

    if max_buy_price < limit_down:
        raise ValueError("最高买入限价低于跌停价，无法正常买入")

    effective_buy_pct = (max_buy_price / x - 1) * 100

    max_order_amount = max_buy_price * BUY_QUANTITY

    # 相对于符合筛选条件的最低开盘价，
    # 最大可能成交溢价
    worst_open_premium = (max_buy_price / strict_a - 1) * 100

    # --------------------------------------------------------
    # 5. 智能优化网格参数
    # --------------------------------------------------------

    result = optimize_grid(
        limit_down=limit_down,
        limit_up=limit_up,
        strict_a=strict_a,
        strict_u=strict_u,
        tick=tick,
    )

    a = result["a"]
    u = result["u"]
    b = result["b"]
    p0 = result["p0"]
    q = result["q"]
    s = result["s"]

    # --------------------------------------------------------
    # 6. 数学约束验证
    # --------------------------------------------------------

    first_buy = p0 - q
    first_sell = p0 + s

    highest_next_buy = u - q
    lowest_next_sell = a + s

    first_sell_check = first_sell > b
    buy_check = highest_next_buy < a
    sell_check = lowest_next_sell > b

    full_coverage = a <= limit_down and u >= limit_up

    total_ticks = to_ticks(limit_up - limit_down, tick) + 1

    covered_ticks = to_ticks(u - a, tick) + 1

    coverage = D(covered_ticks) / D(total_ticks) * 100

    if not all(
        (
            first_sell_check,
            buy_check,
            sell_check,
        )
    ):
        raise ValueError("网格数学约束验证失败")

    # --------------------------------------------------------
    # 7. 输出基础信息
    # --------------------------------------------------------

    print("\n" + "=" * 64)
    print("       A股智能网格条件单参数计算结果 V5")
    print("=" * 64)

    section("一、基础信息")

    print(f"昨日收盘价：      {x:.2f} 元")

    print(
        f"目标开盘涨跌幅：  "
        f"{(lower_ratio - 1) * 100:+.2f}% ~ "
        f"{(upper_ratio - 1) * 100:+.2f}%"
    )

    print(f"严格筛选区间：    {strict_a:.2f} ~ {strict_u:.2f} 元")

    print("涨跌停幅度：      ±10%")
    print(f"当日跌停价：      {limit_down:.2f} 元")
    print(f"当日涨停价：      {limit_up:.2f} 元")

    # --------------------------------------------------------
    # 8. 固定买入限价
    # --------------------------------------------------------

    section("二、固定买入限价")

    print("限价计算基准：    昨日收盘价")

    print(f"最高买入涨幅：    {(max_buy_ratio - 1) * 100:+.4f}%")

    print(f"原始最高买入价：  {raw_max_buy_price:.4f} 元")

    print(f"固定买入委托价：  {max_buy_price:.2f} 元")

    print(f"实际最高买入涨幅：{effective_buy_pct:+.4f}%")

    print(f"买入数量：        {BUY_QUANTITY} 股")

    print(f"最高买入金额：    {max_order_amount:.2f} 元（不含费用）")

    print(f"相对最低合格开盘价的最大溢价：{worst_open_premium:+.4f}%")

    if max_buy_price < strict_u:
        print("\n警告：买入限价低于严格筛选区间上限。")
        print("部分符合条件的开盘价可能高于买入限价。")

    # --------------------------------------------------------
    # 9. 智能网格优化结果
    # --------------------------------------------------------

    section("三、智能网格优化结果")

    print(
        "优化模式：        "
        + ("全价格覆盖模式" if full_coverage else "受限最大覆盖模式")
    )

    print(f"实际买入触发区间：{a:.2f} ~ {u:.2f} 元")

    print(f"下侧缓冲幅度：    {strict_a - a:.2f} 元")
    print(f"上侧缓冲幅度：    {u - strict_u:.2f} 元")
    print(f"合法报价覆盖率：  {coverage:.2f}%")

    print(f"固定买入委托限价：{max_buy_price:.2f} 元")

    print("注意：报价覆盖率不等于实际成交概率。")

    if p0 > limit_up:
        print("\n警告：初始基准价超过当日涨停价。")
        print("需要确认同花顺允许设置该参数。")

    # --------------------------------------------------------
    # 10. 同花顺填写参数
    # --------------------------------------------------------

    section("四、同花顺网格条件单填写参数")

    print(f"价格区间最低价：  {a:.2f} 元")
    print(f"价格区间最高价：  {b:.2f} 元")
    print(f"初始基准价格：    {p0:.2f} 元")
    print("网格设置方式：    按价格")
    print(f"上涨卖出差价：    {s:.2f} 元")
    print(f"下跌买入差价：    {q:.2f} 元")
    print(f"每次买入数量：    {BUY_QUANTITY} 股")
    print(f"每次卖出数量：    {BUY_QUANTITY} 股")

    print(f"买入委托价格：    自定义限价 {max_buy_price:.2f} 元")

    print("卖出委托价格：    买1价")
    print("回落卖出：        关闭")
    print("反弹买入：        关闭")
    print("买入上浮：        关闭")
    print("卖出下移：        关闭")
    print("多笔委托：        关闭")
    print("触发方式：        全自动")
    print("有效期限：        仅覆盖目标交易日")

    # --------------------------------------------------------
    # 11. 数学约束验证
    # --------------------------------------------------------

    section("五、数学约束验证")

    print(f"首次买入触发价：  {first_buy:.2f} 元")
    print(f"首次卖出触发价：  {first_sell:.2f} 元")
    print(f"最高再次买入价：  {highest_next_buy:.2f} 元")
    print(f"最低再次卖出价：  {lowest_next_sell:.2f} 元")

    print("首次卖出限制：    通过")
    print("防止重复买入：    通过")
    print("防止自动卖出：    通过")

    # --------------------------------------------------------
    # 12. 次日09:25人工检查
    # --------------------------------------------------------

    section("六、次日09:25人工检查")

    print(f"正式开盘价在 {strict_a:.2f} ~ {strict_u:.2f} 元：")

    print("    保留或创建条件单")

    print(f"\n正式开盘价低于 {strict_a:.2f} 元：")

    print("    不创建或取消条件单")

    print(f"\n正式开盘价高于 {strict_u:.2f} 元：")

    print("    不创建或取消条件单")

    print(f"\n固定买入委托限价：{max_buy_price:.2f} 元")

    print("无需根据09:25开盘价重新计算任何参数。")

    # --------------------------------------------------------
    # 13. 风险提示
    # --------------------------------------------------------

    section("七、风险提示")

    print("1. 仅适用于普通10%涨跌停限制的沪深主板股票。")
    print("2. 除权除息及特殊交易日须核对实际涨跌停价。")
    print("3. 提前创建条件单时，必须确认不会提前触发。")
    print("4. 必须在09:30前取消不符合条件的条件单。")
    print("5. 确认同花顺支持自定义固定买入限价。")
    print("6. 不要误将买入委托价格设置为涨停价。")
    print("7. 固定买入限价基于昨收价，而非正式开盘价。")
    print("8. 行情满足触发条件不代表一定成交。")
    print("9. 未成交委托可能在后续价格回落时成交。")
    print("10. 若只希望开盘买入，应及时撤销未成交委托。")
    print("11. 撤销条件单不等于撤销已提交的证券委托。")
    print("12. 网格触发和基准价更新规则仍需实际验证。")
    print("13. 本脚本仅计算参数，不连接券商。")

    # --------------------------------------------------------
    # 14. 核心参数汇总
    # --------------------------------------------------------

    print("\n" + "=" * 64)
    print("                   ★ 核心参数汇总 ★")
    print("=" * 64)

    print()
    print(f"    价格区间最低价：    {a:.2f} 元")
    print()
    print(f"    价格区间最高价：    {b:.2f} 元")
    print()
    print(f"    下跌买入差价：      {q:.2f} 元")
    print()
    print(f"    ★ 买入委托限价：   {max_buy_price:.2f} 元")
    print()

    print("=" * 64)

    print(f"初始基准价格：    {p0:.2f} 元")
    print(f"上涨卖出差价：    {s:.2f} 元")

    print(f"09:25人工检查：   {strict_a:.2f} ~ {strict_u:.2f} 元")

    print(f"实际买入触发区间：{a:.2f} ~ {u:.2f} 元")

    print(f"最高买入涨幅：    {effective_buy_pct:+.4f}%")

    print(f"合法报价覆盖率：  {coverage:.2f}%")

    print("=" * 64)

    result.update(
        {
            "close_price": x,
            "strict_lower": strict_a,
            "strict_upper": strict_u,
            "limit_down": limit_down,
            "limit_up": limit_up,
            "max_buy_price": max_buy_price,
            "max_buy_ratio": max_buy_ratio,
            "effective_buy_pct": effective_buy_pct,
            "max_order_amount": max_order_amount,
            "worst_open_premium": worst_open_premium,
            "coverage": coverage,
            "full_coverage": full_coverage,
            "buy_check": buy_check,
            "sell_check": sell_check,
        }
    )

    return result


# ============================================================
# 六、交互式入口
# ============================================================


def main():

    print("=" * 64)
    print("       A股智能网格条件单参数计算器 V5")
    print("=" * 64)

    print("适用范围：沪深普通主板股票")
    print("涨跌停幅度：±10%")
    print("买入限价基准：昨日收盘价")

    print(
        f"目标开盘涨跌幅："
        f"{(D(LOWER_RATIO) - 1) * 100:+.2f}% ~ "
        f"{(D(UPPER_RATIO) - 1) * 100:+.2f}%"
    )

    print(f"最高买入涨幅：{(D(MAX_BUY_RATIO) - 1) * 100:+.2f}%")

    print(f"每次买入数量：{BUY_QUANTITY} 股")
    print("仅需输入昨日收盘价")
    print("输入 q 退出程序")

    while True:
        try:
            close_price = input("\n请输入昨日收盘价：").strip()

            if close_price.lower() in ("q", "quit", "exit"):
                break

            if not close_price:
                continue

            calculate_grid(close_price)

        except (ValueError, InvalidOperation) as e:
            print(f"\n输入或计算错误：{e}")

        except (KeyboardInterrupt, EOFError):
            break

    print("\n程序已退出。")


if __name__ == "__main__":
    main()
