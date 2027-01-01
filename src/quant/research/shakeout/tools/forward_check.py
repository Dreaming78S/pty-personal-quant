"""从 20261225 的事件研究快照复核两版参数。"""
from quant.research.shakeout import returns as cash
from quant.research.shakeout.forward import BASE_EXIT, DEST, main as forward_main
from quant.research.shakeout.forward_checks import (
    cash_check,
    checks,
    exit_diagnostics,
    relative_check,
)


def main():
    f, a, valid, results, paths = forward_main()
    cash_check(cash, f, a)
    checks(f, a, valid, results)
    exit_diagnostics(f, a, valid, results)
    relative_check(f, a, valid, results[BASE_EXIT])
    print("复核输出", DEST.resolve())


if __name__ == "__main__":
    main()
