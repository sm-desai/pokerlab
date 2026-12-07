# PokerLab — Requirements

A local, post-session poker review tool for ACR (Winning Poker Network) hand histories. It imports the hand-history files, stores them in SQLite, and builds one self-contained dashboard you open in a browser, plus a compact "review packet" of the hands worth studying.

Owner: S. Platform: macOS. Stakes: micro (5NL–10NL) cash, and tournaments.

---

## 0. Non-negotiables

1. **Post-session only.** ACR does not allow Python running alongside its client, and real-time assistance gets accounts banned. Every command must first check whether the ACR client process is running and, if it is, exit with: `Close ACR before running PokerLab.` The process names live in config (`acr_process_names`); the defaults are guesses, so verify them once with `ps aux | grep -i acr` while ACR is open, then update config.
2. **Read-only on source files.** Never modify, move or delete anything in the hand-history folder.
3. **No network calls at runtime.** No telemetry and no CDN; vendor any JS library into the repo.
4. **No Claude/LLM API calls inside the tool.** The review step writes a text packet that S pastes into Claude himself. Nothing runs in the background or on a schedule.
5. **Keep it small.** Python stdlib, plus `treys` for equity. The dashboard is one generated HTML file using vanilla JS and one vendored chart library. No React, no build step, no server.

---

## 1. Config (`config.toml`)

```toml
hero = "YourScreenName"
hh_dir = "~/Downloads/AmericasCardroom/handHistory/YourScreenName"
db_path = "~/.pokerlab/pokerlab.db"
out_dir = "~/PokerLab"            # dashboard.html and review packets go here
acr_process_names = ["ACR", "AmericasCardroom", "ACR Poker"]   # verify, see §0.1
currency = "USD"

[targets]          # ranges shown as green/amber/red on the Leaks page; editable
vpip_9max = [16, 22]
pfr_9max  = [13, 18]
vpip_6max = [21, 27]
pfr_6max  = [17, 22]
threebet  = [6, 10]
cbet      = [55, 70]
wsd       = [48, 100]
```

---

## 2. CLI

```
pokerlab import            # incremental: parses new or changed files only, dedupes by hand id
pokerlab build             # writes out_dir/dashboard.html and opens it
pokerlab review [--session latest|<file>|<date>] [--max 10]   # writes out_dir/review_YYYYMMDD.md
pokerlab doctor            # parser self-check: stack continuity per session, unparsed lines, counts
```

`pokerlab` with no arguments runs `import` then `build`.

---

## 3. Phased build — one phase per Claude Code session

Each phase ends with its acceptance check passing. Don't start the next phase in the same session.

### Phase 1 — Cash parser + database
- Port `reference/acr_parser_reference.py` into `pokerlab/parse_cash.py`. It already handles the ACR quirks listed in §6, and its outputs are verified.
- SQLite schema (minimum):
  - `files(path, mtime, size, imported_at)`
  - `sessions(id, file, table_name, max_seats, sb, bb, game_type['cash'|'mtt'], started_at, ended_at, hands, net, buyins, rebuys, busted)`
  - `hands(id PK, session_id, ts, max_seats, n_dealt, sb, bb, hero_pos, hero_cards, start_stack, invested, won, net, net_bb, pf_category, vpip, pfr, three_bet_opp, three_bet, faced_3bet_after_open, f3b_action, saw_flop, wtsd, won_sd, cbet_opp, cbet, pf_aggr_actions, pf_calls, river_decision, allin_street, allin_equity, allin_ev_net, raw_text)`
  - `actions(hand_id, seq, street, player, action, amount, to_amount, is_allin)`
- Rebuys: a stack jump between consecutive hands in the same file is a rebuy. Record it in `sessions.rebuys`; it is not a win.
- `river_decision` is one of: `bet_fold_win`, `bet_called`, `called`, `folded`, `checked_down`, `none`.
- **Acceptance:** `pytest` passes against `tests/expected.json`: 542 hands, total net +$4.60, the net for every session file, the 6 spot-check hands, and the 10 all-in showdowns. `pokerlab doctor` reports zero continuity mismatches other than the one known rebuy.
- Test fixtures: copy S's 16 hand-history files into `tests/fixtures/`. Filenames contain spaces and an apostrophe (`Hold'em`), so quote paths everywhere.

### Phase 2 — Stats engine + leak checks
- `pokerlab/stats.py`. Pure functions over the DB, each taking a filter object: date range, game type, format (9-max / 6-max / HU), stake, position.
- Outputs:
  - KPIs: hands, net $, net bb, bb/100, all-in-adjusted $ and bb/100, sessions, busts.
  - Preflop: VPIP, PFR, 3-bet %, limp %, cold-call %, fold to 3-bet.
  - Postflop: c-bet %, WTSD, W$SD, aggression factor.
  - By position: hands, net, VPIP, PFR.
  - By preflop category: count, net $, net bb.
  - River decisions: count, win %, net.
  - All-in log.
- **Leak flags** (each with a count, $ impact and links to the hands):
  1. River calls facing bets ≥ 75% pot.
  2. BB defends with hands outside a configurable defend range.
  3. Open-limps and over-limps.
  4. Cold-calls of raises outside the BB.
  5. Calling a 3-bet or squeeze with an offsuit, non-broadway hand.
  6. Missed c-bets: PFR checks back the flop heads-up.
  7. Bluffs that got called on the river.
  8. Sessions that ended in a bust, and VPIP in the 20 hands after any loss ≥ 30bb vs session average (tilt signal).
- **Acceptance:** the stats for the full fixture set match these within ±1 point: VPIP 50%, PFR 29%, W$SD 30%, c-bet 26/55, river calls 5 with net −$15.66. Small definitional differences are OK if documented in a comment.

### Phase 3 — Dashboard (`pokerlab build`)
- Python renders `templates/dashboard.html` with all data embedded as one JSON blob. The file must open offline from disk. Target size under 2 MB for 10k hands; if it's bigger, embed aggregates plus only the flagged hands' text.
- Pages: a sidebar with four sections.
  1. **Overview:**
     - Segmented control: All · Cash · Tournaments.
     - Filter chips: Format, Stake, Date.
     - KPI tiles.
     - Cumulative results chart: actual $ line plus an all-in EV line (dashed), with a $/bb toggle.
     - Sparkline of bb/100 by session.
  2. **Sessions:** table with date, table, format, stake, hands, duration, net, rebuys and busted. Click a row for session detail: mini results chart, stats and flagged hands.
  3. **Leaks:**
     - Stat cards against target bands.
     - Position table and preflop-category table.
     - River decisions.
     - Leak flags, sorted by $ impact.
  4. **Hands:** filterable list (position, category, flagged, net range, cards). Click opens a text replay with card glyphs.
- Design spec is in §5.
- **Acceptance:** builds from the fixture DB, opens with no console errors, filters update every chart and table, and light and dark mode both render correctly.

### Phase 4 — Review packet (`pokerlab review`)
- Pick up to `--max` hands from the session, ranked by: bust hand, river calls, all-ins, the largest losses and the largest pots.
- Use the compact one-line-per-street notation (§7) to keep the packet small. The whole packet, including a short stats header and the questions to answer, must stay under about 3,000 words so a review uses little of S's Claude allowance.
- **Acceptance:** the packet for the Dec 4 DeSoto file includes hands 2800000542, 2800000510 and 2800000536, and stays under 3,000 words.

### Phase 5 — Tournaments (blocked until S supplies 2–3 ACR tournament hand-history files and a tournament summary file)
- Don't guess the format. Ask for sample files first.
- Track chips, blind level, antes and M/effective stack in bb, plus buy-in, fee, finish, prize and bounty.
- Stats: ROI, ITM %, average finish percentile, results by buy-in, by field size and by stack-depth bucket (<10bb, 10–20, 20–40, 40+), plus the push/fold log.
- The Tournaments tab gets the same visual language as the rest of the dashboard.

### Backlog (not now)
Bankroll rules (move-up and move-down by buy-ins), a stop-loss and time-limit tracker, and a drill deck built from S's own flagged spots.

---

## 4. Code structure

```
pokerlab/
  cli.py  config.py  guard.py  db.py  parse_cash.py  parse_mtt.py  stats.py
  equity.py  review.py  build.py
templates/dashboard.html   templates/vendor/<chart lib>.js
tests/fixtures/  tests/expected.json  tests/test_parse.py  tests/test_stats.py
reference/acr_parser_reference.py
```
Python 3.11+ (`tomllib`), packaged with `pyproject.toml`, installed with `pip install -e .`. Equity: exact enumeration on the turn, and a seeded Monte Carlo of 20k runs preflop and on the flop.

---

## 5. Design — "Apple modern"

Native macOS app feel: calm, dense information, nothing decorative.

- **Type:** `-apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", sans-serif`. Use `font-variant-numeric: tabular-nums` for every number. Sizes: 28/600 page title, 13/600 uppercase-tracked section labels at 60% opacity, 15 body, 34/600 KPI values.
- **Color:** system palette with CSS variables and `prefers-color-scheme` for light and dark.
  - Light: background `#F5F5F7`, cards `#FFFFFF`.
  - Dark: background `#000`, cards `#1C1C1E`.
  - Accents: blue `#0A84FF` / `#007AFF`, green `#34C759` (win), red `#FF3B30` (loss), orange `#FF9F0A` (warning), gray `#8E8E93`.
  - Green and red mean money only. Never use color as the only signal: also show a sign (+/−) on values and an icon on flags.
- **Surfaces:** 14px card radius, 1px hairline border `rgba(0,0,0,.06)` (dark: `rgba(255,255,255,.08)`), very soft shadow on cards only. The sidebar is translucent (`backdrop-filter: blur(20px)`) with SF-style icons drawn as inline SVG.
- **Layout:** 8pt grid, 24px gutters, max content width 1280px, a 2–4 column responsive tile grid. Every number is right-aligned in tables.
- **Controls:** segmented control (pill track, white sliding thumb), filter chips, search field with a rounded rect and magnifier icon. Focus rings use the system blue.
- **Charts:**
  - 1.5px lines with no markers and faint horizontal gridlines only.
  - Axis labels in secondary gray, a zero line slightly stronger.
  - The EV line is dashed in gray.
  - Hover crosshair with a tooltip card.
- **Cards in replays:** rank plus suit glyph in a small rounded tile. Four-color deck: ♠ black, ♥ red, ♦ blue, ♣ green.
- **Motion:** 150–200ms ease-out on tab switches and segmented control only. Respect `prefers-reduced-motion`.
- **Empty states:** one line of gray text plus the command to run (e.g. "No tournaments yet — run `pokerlab import` after your first MTT").

---

## 6. ACR hand-history quirks (all handled in the reference parser — keep them handled)

- Files hold many hands separated by blank lines. Blank lines can contain whitespace, and the hands are **not in chronological order**, so sort by timestamp.
- Timestamps are UTC. Display them in America/Los_Angeles.
- Seat lines take several forms:
  - `Seat N: name ($x)`
  - `... is sitting out`
  - `Seat N: name will be allowed to play after the button` (no stack)
  - `name waits for big blind`
  - `name sits out`
- Posts:
  - `posts the small blind`
  - `posts the big blind`
  - `posts $0.10` is a live post to enter and counts toward a later call.
  - `posts dead $0.05` is dead money and does not count toward a call.
- `raises $X to $Y`: the street total becomes Y.
- `Uncalled bet ($X) returned to name`: subtract it from that player's investment.
- Winnings: sum the `name collected $X` lines; split pots produce several. If there is no collected line, use the summary line `Seat N: name ... won $X`.
- Partial shows: `shows [3s -]`. Ignore these for equity.
- Rake and JP Fee appear separately in the summary. Net = won − invested, so rake is already accounted for.
- Formats in the data: 9-max, 6-max and 2-max (HU). The HU button posts the small blind.
- Stakes seen: $0.05/$0.10 and $0.02/$0.05.

---

## 7. Compact hand notation (review packet)

```
#2800000139 · 9-max 10NL · BB · Kh2s · 94bb eff · net −$9.44
PRE  UTG2 2x, folds, H call
FLOP Kd Qh 2h (0.43)  H x, V b.16, H r.54, V c
TURN Ts (1.46)        H b1.14, V c
RIV  9c (3.62)        H x, V jam 9.37, H c  → V AhJd straight
```

The packet header contains the session KPIs and the 3 biggest leak flags. It ends with: "For each hand: what was the mistake (if any), the better line, and the one rule to remember."

---

## 8. Working agreement for Claude Code (usage budget)

- Use plan mode first in each phase and keep the plan to 15 lines or fewer. Wait for approval before writing code.
- Don't read whole hand-history files into context. Use `grep`, `head` or the fixtures, and read the reference parser instead of re-deriving the rules.
- Tests are the definition of done; don't hand-check outputs line by line.
- Design is specified once (§5). Don't iterate on visuals unless S asks. At most one screenshot check per phase.
- Update `CLAUDE.md` "Status" at the end of each phase in 3 lines or fewer.
