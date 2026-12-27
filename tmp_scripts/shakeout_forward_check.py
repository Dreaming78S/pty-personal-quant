"""从 20261225 的事件研究快照复核两版参数。"""
import limitup_shakeout_returns as cash
from quant.research.shakeout_forward import BASE_EXIT, DEST, main
from quant.research.shakeout_forward_checks import cash_check, checks, exit_diagnostics, relative_check

if __name__ == "__main__":
    f, a, valid, results, paths = main()
    cash_check(cash, f, a)
    checks(f, a, valid, results)
    exit_diagnostics(f, a, valid, results)
    relative_check(f, a, valid, results[BASE_EXIT])
    print("复核输出", DEST.resolve())

