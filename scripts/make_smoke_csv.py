"""Generates a tiny synthetic aggTrades-format CSV for fast CI smoke tests.

Not real market data — this exists purely so `scripts/ci.sh` can exercise the
full agent-loop code path in under a second without downloading the real
~75MB Binance file on every run. The real benchmark numbers on the resume/
README always come from `scripts/run_benchmarks.sh` against the real,
downloaded data — never from this synthetic smoke file.
"""

import random
import sys
from pathlib import Path


def main() -> None:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "data/ci_smoke_trades.csv"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 5000
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)

    random.seed(7)
    price = 63000.0
    t = 1_783_641_600_000_000
    rows = []
    for i in range(n):
        price += random.uniform(-2, 2)
        qty = round(random.uniform(0.0001, 0.05), 8)
        is_buyer_maker = random.random() < 0.5
        # Occasionally burst several rows at the same timestamp, mirroring the
        # real clustering behavior the agent's dedup step is built to handle.
        if random.random() < 0.3:
            t += random.randint(50_000, 2_000_000)
        rows.append(f"{i},{price:.2f},{qty:.8f},{i},{i},{t},{is_buyer_maker},True")

    with open(out_path, "w") as f:
        f.write("\n".join(rows) + "\n")
    print(f"Wrote {n} synthetic rows to {out_path}")


if __name__ == "__main__":
    main()
