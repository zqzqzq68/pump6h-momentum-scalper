#!/usr/bin/env python3
"""Deterministic Pump.fun replay paper-trading bot (agent-fun/replay/v2).

Protocol: the harness sends one JSON object per line on stdin. The first
message is a hello carrying capital, caps, latency_slots and fees. Then each
batch message carries a slot, the chain events up to that slot, marks for
open positions, fills for earlier orders and the account state; the bot
answers every batch with one reply line holding its orders for that slot.
A done message ends the run. Orders execute latency_slots after the slot
they were decided in, so every rule below is written to survive a two-slot
delay and roughly 125 bps of round-trip fees plus a fixed tx fee.

Strategy, in one paragraph: most new pump.fun coins die within minutes, so
this bot never buys a launch blind. It watches each coin's trade flow and
only buys after momentum is already proven by many distinct buyers pushing
real SOL reserves up, while the price is still within a sane multiple of
its first print (no chasing parabolas). Positions are small, capped by the
harness order cap, and every position carries a hard stop, a trailing stop,
a take-profit, a flow-reversal exit and a time stop. Capital preservation
comes first: beating the hold-cash baseline needs net PnL above zero after
fees, not heroics.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- entry filters -------------------------------------------------------
MIN_REAL_RESERVE = int(1.5 * LAMPORTS)   # order cap is 1% of real reserve
MIN_DISTINCT_BUYERS = 8                  # breadth, not one whale
FLOW_WINDOW_SLOTS = 300                  # ~2 minutes of flow
MIN_BUY_SELL_RATIO = 2.5                 # buys must dominate sells
MIN_PRICE_MULTIPLE = 1.5                 # momentum already proven
MAX_PRICE_MULTIPLE = 6.0                 # but not a vertical parabola
MAX_COIN_AGE_SLOTS = 4_000               # only young coins
MAX_SINGLE_SELL_SHARE = 0.25             # no early whale exit

# --- sizing and exits ----------------------------------------------------
BASE_ORDER_LAMPORTS = int(0.05 * LAMPORTS)
MIN_ORDER_LAMPORTS = int(0.012 * LAMPORTS)  # clears the 0.01 SOL round trip
ORDER_RESERVE_BPS = 90                   # stay under the 100 bps cap
STOP_LOSS = 0.82                         # sell at -18% from entry price
TRAILING_STOP = 0.78                     # sell 22% below the peak mark
TAKE_PROFIT = 1.60                       # sell all at +60%
MAX_HOLD_SLOTS = 1_500                   # ~10 minutes, then leave
ENTRY_SLIPPAGE_BPS = 800
EXIT_SLIPPAGE_BPS = 1_500

# --- guardrail pacing ----------------------------------------------------
TARGET_ROUND_TRIPS = 24                  # guardrail asks for 20 coins
RELAX_AFTER_SLOTS = 30_000               # late window: loosen to fill quota
RELAXED_MIN_BUYERS = 5
RELAXED_MIN_RATIO = 1.8
RELAXED_MAX_MULTIPLE = 10.0


class Coin:
    """Running state for one mint, built only from events already seen."""

    __slots__ = (
        "mint", "first_slot", "first_price", "last_price", "peak_price",
        "real_reserve", "trades", "buyers", "complete",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.first_slot = slot
        self.first_price = None
        self.last_price = None
        self.peak_price = None
        self.real_reserve = 0
        self.trades = deque()   # (slot, signed_sol_lamports, user)
        self.buyers = set()
        self.complete = False

    def note_trade(self, slot, price, real_reserve, sol_amount, is_buy, user):
        if self.first_price is None and price > 0:
            self.first_price = price
        self.last_price = price
        if self.peak_price is None or price > self.peak_price:
            self.peak_price = price
        self.real_reserve = real_reserve
        signed = sol_amount if is_buy else -sol_amount
        self.trades.append((slot, signed, user))
        if is_buy:
            self.buyers.add(user)
        cutoff = slot - FLOW_WINDOW_SLOTS
        while self.trades and self.trades[0][0] < cutoff:
            self.trades.popleft()

    def flow(self):
        buys = 0
        sells = 0
        biggest_sell = 0
        recent_buyers = set()
        for _slot, signed, user in self.trades:
            if signed >= 0:
                buys += signed
                recent_buyers.add(user)
            else:
                sells += -signed
                if -signed > biggest_sell:
                    biggest_sell = -signed
        return buys, sells, biggest_sell, recent_buyers


class Bot:
    def __init__(self, hello):
        caps = hello.get("caps") or {}
        self.max_positions = int(caps.get("max_open_positions") or 5)
        self.max_orders = int(caps.get("max_orders_per_batch") or 16)
        self.capital = int((hello.get("capital") or {}).get("lamports") or 0)
        self.coins = {}
        self.positions = {}       # mint -> {entry_price, entry_slot, peak}
        self.pending_buy = set()  # mints with a buy order not yet filled
        self.pending_sell = set()
        self.traded_mints = set() # mints already round-tripped or held
        self.first_batch_slot = None
        self.order_counter = 0

    def _client_id(self, side, mint):
        self.order_counter += 1
        return "%s-%d-%s" % (side, self.order_counter, mint[:8])

    def _coin(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        return coin

    def _ingest_events(self, events):
        for ev in events or []:
            kind = ev.get("event")
            mint = ev.get("mint")
            if not mint:
                continue
            slot = int(ev.get("slot") or 0)
            coin = self._coin(mint, slot)
            if kind == "CompleteEvent":
                coin.complete = True
                continue
            if kind != "TradeEvent":
                continue
            vq = int(ev.get("virtual_quote_reserves") or 0)
            vt = int(ev.get("virtual_token_reserves") or 0)
            if vq <= 0 or vt <= 0:
                continue
            price = vq / vt
            coin.note_trade(
                slot, price, int(ev.get("real_quote_reserves") or 0),
                int(ev.get("sol_amount") or 0), bool(ev.get("is_buy")),
                ev.get("user") or "",
            )

    def _sync_account(self, batch):
        account = batch.get("account") or {}
        held = {}
        for pos in account.get("positions") or []:
            held[pos["mint"]] = pos
        for mint in list(self.positions):
            if mint not in held and mint not in self.pending_buy:
                del self.positions[mint]
        for mint, pos in held.items():
            self.traded_mints.add(mint)
            if mint not in self.positions:
                coin = self.coins.get(mint)
                price = coin.last_price if coin else None
                self.positions[mint] = {
                    "entry_price": price,
                    "entry_slot": int(batch.get("slot") or 0),
                    "peak": price,
                    "token_amount": str(pos.get("token_amount") or "0"),
                }
            else:
                self.positions[mint]["token_amount"] = str(
                    pos.get("token_amount") or "0")
        for fill in batch.get("fills") or []:
            mint = fill.get("mint")
            if fill.get("side") == "buy":
                self.pending_buy.discard(mint)
                if fill.get("status") != "filled" and mint in self.positions \
                        and mint not in held:
                    del self.positions[mint]
            elif fill.get("side") == "sell":
                self.pending_sell.discard(mint)
        return int(account.get("cash_lamports") or 0), held

    def _exit_orders(self, slot):
        orders = []
        for mint in sorted(self.positions):
            if mint in self.pending_sell or mint in self.pending_buy:
                continue
            pos = self.positions[mint]
            coin = self.coins.get(mint)
            if coin is None or coin.last_price is None:
                continue
            price = coin.last_price
            if pos["peak"] is None or price > pos["peak"]:
                pos["peak"] = price
            entry = pos["entry_price"]
            reason = None
            if coin.complete:
                reason = "curve complete"
            elif entry and price <= entry * STOP_LOSS:
                reason = "stop loss"
            elif pos["peak"] and price <= pos["peak"] * TRAILING_STOP \
                    and entry and pos["peak"] > entry * 1.10:
                reason = "trailing stop"
            elif entry and price >= entry * TAKE_PROFIT:
                reason = "take profit"
            elif slot - pos["entry_slot"] >= MAX_HOLD_SLOTS:
                reason = "time stop"
            else:
                buys, sells, _big, _users = coin.flow()
                if sells > buys and sells > int(0.05 * LAMPORTS):
                    reason = "flow reversal"
            if reason and int(pos["token_amount"]) > 0:
                orders.append({
                    "side": "sell",
                    "client_id": self._client_id("sell", mint),
                    "mint": mint,
                    "token_amount": pos["token_amount"],
                    "max_slippage_bps": EXIT_SLIPPAGE_BPS,
                })
                self.pending_sell.add(mint)
        return orders

    def _entry_candidates(self, slot, relaxed):
        min_buyers = RELAXED_MIN_BUYERS if relaxed else MIN_DISTINCT_BUYERS
        min_ratio = RELAXED_MIN_RATIO if relaxed else MIN_BUY_SELL_RATIO
        max_mult = RELAXED_MAX_MULTIPLE if relaxed else MAX_PRICE_MULTIPLE
        scored = []
        for mint, coin in self.coins.items():
            if coin.complete or mint in self.positions \
                    or mint in self.pending_buy or mint in self.traded_mints:
                continue
            if coin.first_price is None or coin.last_price is None:
                continue
            if slot - coin.first_slot > MAX_COIN_AGE_SLOTS:
                continue
            if coin.real_reserve < MIN_REAL_RESERVE:
                continue
            multiple = coin.last_price / coin.first_price
            if multiple < MIN_PRICE_MULTIPLE or multiple > max_mult:
                continue
            buys, sells, biggest_sell, recent_buyers = coin.flow()
            if len(recent_buyers) < min_buyers:
                continue
            if buys < int(0.3 * LAMPORTS):
                continue
            if sells > 0 and buys < min_ratio * sells:
                continue
            if buys > 0 and biggest_sell > MAX_SINGLE_SELL_SHARE * buys:
                continue
            score = (len(recent_buyers), buys - sells, mint)
            scored.append((score, mint, coin))
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored

    def _entry_orders(self, slot, cash, open_count):
        orders = []
        elapsed = slot - (self.first_batch_slot or slot)
        relaxed = elapsed >= RELAX_AFTER_SLOTS \
            and len(self.traded_mints) < TARGET_ROUND_TRIPS
        room = self.max_positions - open_count
        if room <= 0 or cash < MIN_ORDER_LAMPORTS:
            return orders
        for _score, mint, coin in self._entry_candidates(slot, relaxed):
            if len(orders) >= room:
                break
            cap = coin.real_reserve * ORDER_RESERVE_BPS // 10_000
            size = min(BASE_ORDER_LAMPORTS, cap, cash // 4)
            if size < MIN_ORDER_LAMPORTS:
                continue
            orders.append({
                "side": "buy",
                "client_id": self._client_id("buy", mint),
                "mint": mint,
                "quote_lamports": str(size),
                "max_slippage_bps": ENTRY_SLIPPAGE_BPS,
            })
            self.pending_buy.add(mint)
            self.traded_mints.add(mint)
            self.positions[mint] = {
                "entry_price": coin.last_price,
                "entry_slot": slot,
                "peak": coin.last_price,
                "token_amount": "0",
            }
            cash -= size
        return orders

    def on_batch(self, batch):
        slot = int(batch.get("slot") or 0)
        if self.first_batch_slot is None:
            self.first_batch_slot = slot
        self._ingest_events(batch.get("events"))
        cash, held = self._sync_account(batch)
        orders = self._exit_orders(slot)
        open_count = len(held) + len(self.pending_buy)
        orders.extend(self._entry_orders(slot, cash, open_count))
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({})
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg.get("seq", 0),
                     "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
