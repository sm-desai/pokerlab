# PokerLab

A local, post-session review tool for online poker. It reads the hand-history files that ACR saves to your computer, stores them in SQLite, and turns them into a dashboard, a list of your most expensive leaks, and a short write-up of the hands worth studying.

Everything runs on your own machine: no server, no account and no network calls.

![PokerLab dashboard showing results over time, key stats and all-in hands](docs/dashboard.png)

## What it does

- **Parses hand histories** into SQLite, importing only new or changed files. `pokerlab doctor` checks the parser by confirming that your stack carries over correctly from each hand to the next.
- **Computes your stats**: VPIP, PFR, 3-bet, c-bet, showdown results, results by position, and all-in luck from simulated equity.
- **Flags leaks** such as big river calls, loose blind defends, limps and missed c-bets, with the hands behind each flag and what they cost.
- **Builds a dashboard** as one self-contained HTML file with filters, charts, session details and full hand text.
- **Writes a review packet**, a Markdown file of up to 10 key hands in compact notation:

```
#2800000542 · 6-max 10NL · BB · 3dAc · 54bb eff · vs UTG · net −$5.43 · why: bust
PRE  UTG 2.5x, folds, H call
FLOP Ah Qs 3h (0.53)  H b.41, V c
TURN 9d (1.31)        H b1.02, V c
RIV  3s (3.24)        H jam 3.75, V c  → V 9h9c full house
```

## Try it with the sample hands

Requires Python 3.11+ on macOS or Linux.

```bash
git clone https://github.com/sm-desai/pokerlab.git
cd pokerlab
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pokerlab --config config.demo.toml
```

The last command imports the 542 sample hands and opens the dashboard.

## Use it with your own hands

```bash
cp config.example.toml config.toml
```

Set your screen name and hand-history folder in `config.toml`, which git ignores. Then:

| Command | What it does |
|---|---|
| `pokerlab` | Imports new hands, then builds and opens the dashboard |
| `pokerlab import` | Imports new or changed files |
| `pokerlab build` | Writes the dashboard |
| `pokerlab review` | Writes a review packet for the latest session; `--session` takes a file or date |
| `pokerlab doctor` | Runs the parser self-check |

## Fair play and privacy

- **Post-session only.** Every command checks for the ACR client and exits if it is running. PokerLab gives no real-time help.
- **Read-only.** It never changes your hand-history files.
- **Anonymized samples.** Player names, hand numbers and game numbers in `tests/fixtures/` have been replaced.

## How it's built

Python standard library plus [treys](https://github.com/ihendley/treys) for hand evaluation, and vanilla JavaScript with [uPlot](https://github.com/leeoniya/uPlot) for charts. I built it with [Claude Code](https://claude.com/claude-code), working in phases from the requirements in [SPEC.md](SPEC.md). Tournament support is planned.

Run the tests with `.venv/bin/pytest`. The dashboard's JavaScript checks also need [Deno](https://deno.com) and are skipped without it.

## License

[MIT](LICENSE). Third-party licenses are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

PokerLab is an independent project. It is not affiliated with or endorsed by Americas Cardroom or the Winning Poker Network, whose names belong to their owners. Check your poker site's rules before using any third-party tool.
