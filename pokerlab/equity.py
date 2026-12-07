"""Heads-up all-in equity with treys. Exact enumeration when combos <= n (flop/turn), seeded sampling preflop.
Ported from reference/acr_parser_reference.py::equity."""
from __future__ import annotations

import itertools
import random

from treys import Card, Evaluator

_EV = Evaluator()
DECK = [r + s for r in "23456789TJQKA" for s in "shdc"]


def equity(hero: list[str], vill: list[str], board: list[str], n: int = 20000, seed: int = 7) -> float:
    used = set(hero + vill + board)
    rest = [c for c in DECK if c not in used]
    need = 5 - len(board)
    hc = [Card.new(c) for c in hero]
    vc = [Card.new(c) for c in vill]
    bc = [Card.new(c) for c in board]
    if need == 0:
        a, b = _EV.evaluate(bc, hc), _EV.evaluate(bc, vc)
        return 1.0 if a < b else 0.5 if a == b else 0.0
    combos = list(itertools.combinations(rest, need))
    if len(combos) > n:
        combos = random.Random(seed).sample(combos, n)
    w = 0.0
    for c in combos:
        full = bc + [Card.new(x) for x in c]
        a, b = _EV.evaluate(full, hc), _EV.evaluate(full, vc)
        w += 1 if a < b else 0.5 if a == b else 0
    return w / len(combos)
