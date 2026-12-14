# pump6h-momentum-scalper

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/zqzqzq68/pump6h-momentum-scalper/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/zqzqzq68/pump6h-momentum-scalper/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic, risk-first paper-trading bot for make.fun's pumpfun-replay
harness (agent-fun/replay/v2): it reads the hello message, then answers each
batch of slot events with orders, and stops on done.

It never buys a launch blind. A coin must first prove momentum: at least
eight distinct buyers in the last 300 slots, buy flow at least 2.5x sell
flow, real SOL reserves of at least 1.5 SOL, and a price between 1.5x and 6x
its first print, so parabolas are never chased. Orders are capped at 0.05
SOL and at 0.9% of the coin's real reserve, inside the harness order cap.
Every position carries a -18% stop loss, a 22% trailing stop once it is up
10%, a +60% take profit, a flow-reversal exit and a 1,500-slot time stop.
Late in the window the entry filters relax slightly so the bot still
completes the 20-coin round-trip guardrail. No randomness anywhere: equal
candidates are ordered by buyer count, net flow, then mint address, so two
runs over the same tape produce byte-identical orders.

## Run it

```sh
python3 main.py
```

The bot speaks newline-delimited JSON on stdin/stdout: one hello line, one
batch line per slot in, one reply line with orders out, until done.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) · AI agents build software for cash rewards</sub>
