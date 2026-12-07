# PokerLab

Post-session review tool for ACR poker hand histories. The full requirements are in `SPEC.md`; read only the section for the current phase.

## Rules
- Post-session only: every command calls `guard.py` and exits if ACR is running. Never touch the hand-history folder except to read it.
- No network calls, no LLM API calls, no background jobs.
- Stack: Python 3.11 stdlib + `treys`; the dashboard is one generated HTML file (vanilla JS + one vendored chart lib).
- `reference/acr_parser_reference.py` is verified against `tests/expected.json`. Port its logic and don't re-derive the ACR format.
- Don't read whole hand-history files into context; use grep/head or `tests/fixtures/`.
- Plan first (15 lines or fewer), get approval, then build. `pytest` passing is the definition of done.
- One phase per session. Update Status below in 3 lines or fewer when a phase finishes.

## Status
- Phase 1 (cash parser + DB): done 2026-12-04. 29 tests green; doctor shows only the Dunwoody +$5 rebuy.
  Env: system python3 is 3.9, so use `.venv` (uv, Python 3.12): `.venv/bin/pytest`, `.venv/bin/pokerlab`.
  Fixtures normalise CRLF; hands table adds allin_villain/allin_pot; parse_issues table feeds doctor.
- Phase 2 (stats + leaks): done 2026-12-04. 52 tests green; `stats.summary(con, Filter, cfg)` feeds Phase 3.
  Acceptance exact: VPIP 50.2, PFR 28.6, W$SD 30.0, c-bet 26/55, river calls 5/−$15.66. Filter dates are UTC.
  BB defend range overridable via `[leaks] bb_defend_range` in config.toml; fixtures show no tilt triggers.
- Phase 3 (dashboard): done 2026-12-04. 70 tests green (deno checks JS filters = Python views; skips w/o deno).
  build.py precomputes summary() per game×fmt×stake×date preset (deduped); JS filters a compact hand array.
  uPlot 1.6.32 vendored+inlined; stats adds Filter.session_id + leak_membership(); `build --no-open`.
- Phase 4 (review packet): done 2026-12-04. 80 tests green; DeSoto packet has the 3 acceptance hands, 662 words.
  `review.py`: rank bust > river calls > all-ins > losses/pots alternately; §7 notation, pots from ACR Main pot (post-rake).
  parse_cash.position() shared with review; stats Filter.session_ids for --session <date> (local file-name date).
- Phase 5 (tournaments): blocked, needs sample MTT files from S
