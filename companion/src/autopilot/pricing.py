"""Approximate on-demand Claude and Gemini API prices, USD per million tokens (as of 2026-11).

The figure is an estimate of what the tokens would cost at API rates. A subscription bills
differently, so it is always shown as approximate. Cache writes cost 1.25x input for the 5-minute
cache and 2x for the 1-hour cache; cache reads 0.1x. Haiku 5.5's table is for prompts of 100K
tokens or fewer (input + cache tokens of one request); above that the request is priced at the
long-prompt rates ($0.50 input, $2.50 output, the cache prices scaled the same way).

Unknown models (Codex, other Gemini models, a local model, a new Claude) have no price: the window shows tokens only,
unless rates come from the environment:
  AUTOPILOT_PRICE_<MODEL>  "input,output" or "input,output,cache_write_5m,cache_write_1h,cache_read"
                           (USD per million; the model name upper-cased, non-alphanumerics -> _,
                           e.g. AUTOPILOT_PRICE_GPT_6_2_SOL="2,10"). Missing cache rates are
                           1.25x / 2x / 0.1x of input.
  AUTOPILOT_PRICES         JSON {"model-id": {"input": 2, "output": 10, "cache_write_5m": ...,
                           "cache_write_1h": ..., "cache_read": ...}, ...}; same defaults.
A model id is matched exactly, then by its longest known prefix (a dated or "[1m]" variant).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Mapping

LONG_PROMPT_TOKENS = 100_000


@dataclass(frozen=True)
class Rates:
    input: float
    output: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    # (threshold tokens, rates above it): the whole request is priced at these above the threshold
    long: "Rates | None" = None

    @classmethod
    def from_io(cls, inp: float, out: float, cw5: float | None = None, cw1h: float | None = None,
                cr: float | None = None, long: "Rates | None" = None) -> "Rates":
        return cls(inp, out, inp * 1.25 if cw5 is None else cw5,
                   inp * 2.0 if cw1h is None else cw1h, inp * 0.1 if cr is None else cr, long)


BUILTIN: dict[str, Rates] = {
    "claude-fable-5-2": Rates(8.00, 40.00, 10.00, 16.00, 0.20),
    "claude-opus-5-5": Rates(4.00, 20.00, 5.00, 8.00, 0.20),
    "claude-sonnet-5-5": Rates(2.00, 10.00, 2.50, 4.00, 0.10),
    "claude-haiku-5-5": Rates(0.10, 0.50, 0.125, 0.20, 0.01,
                              long=Rates.from_io(0.50, 2.50)),
    # Gemini API paid tier, Standard (https://ai.google.dev/gemini-api/docs/pricing, read
    # 2026-12-16). Caching is implicit: the CLI reports no cache writes (the write rates are the
    # usual multiples, never used), cache reads 0.1x.
    # 3.1 Pro: the rates for prompts up to 200k tokens ($4 / $18 / $0.40 above; the player's
    # context stays far below). 3.8 Flash: the rates through 2026-12-31 ($1.50 / $7.50 / $0.15
    # from 2027-01-01). A Gemini CLI signed in with a Google account uses its free daily quota.
    "gemini-3.1-pro-preview": Rates.from_io(2.00, 12.00, cr=0.20),
    "gemini-3.8-flash": Rates.from_io(0.75, 3.75, cr=0.075),
}


def _env_key(model: str) -> str:
    return "AUTOPILOT_PRICE_" + re.sub(r"[^A-Za-z0-9]+", "_", model).strip("_").upper()


def _from_obj(o: object) -> Rates | None:
    try:
        if isinstance(o, (list, tuple)):
            vals = [float(v) for v in o]
            if 2 <= len(vals) <= 5 and all(v >= 0 for v in vals):
                return Rates.from_io(*vals)
        elif isinstance(o, dict):
            g = lambda k: None if o.get(k) is None else float(o[k])  # noqa: E731
            r = Rates.from_io(float(o["input"]), float(o["output"]), g("cache_write_5m"),
                              g("cache_write_1h"), g("cache_read"))
            if min(r.input, r.output, r.cache_write_5m, r.cache_write_1h, r.cache_read) >= 0:
                return r
    except (KeyError, TypeError, ValueError):
        pass
    return None


def rates_for(model: str | None, env: Mapping[str, str] | None = None) -> Rates | None:
    """The rates for a model id, or None (unknown: tokens without a price)."""
    if not model:
        return None
    env = os.environ if env is None else env
    key = _env_key(model)
    raw = env.get(key)
    if raw:
        r = _from_obj([x for x in raw.replace(" ", "").split(",") if x])
        if r is not None:
            return r
    raw = env.get("AUTOPILOT_PRICES")
    if raw:
        try:
            table = json.loads(raw)
        except ValueError:
            table = None
        if isinstance(table, dict):
            r = _from_obj(table.get(model))
            if r is not None:
                return r
    if model in BUILTIN:
        return BUILTIN[model]
    best = max((k for k in BUILTIN if model.startswith(k)), key=len, default=None)
    return BUILTIN[best] if best else None


def request_cost(rates: Rates | None, input_tokens: int = 0, output_tokens: int = 0,
                 cache_write_5m: int = 0, cache_write_1h: int = 0,
                 cache_read: int = 0) -> float | None:
    """USD for one API request (the long-prompt tier applies per request)."""
    if rates is None:
        return None
    if rates.long is not None and (input_tokens + cache_write_5m + cache_write_1h
                                   + cache_read) > LONG_PROMPT_TOKENS:
        rates = rates.long
    return (input_tokens * rates.input + output_tokens * rates.output
            + cache_write_5m * rates.cache_write_5m + cache_write_1h * rates.cache_write_1h
            + cache_read * rates.cache_read) / 1_000_000
