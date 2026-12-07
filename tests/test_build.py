"""Phase 3 acceptance: the dashboard written by `pokerlab build` (SPEC §3)."""
import itertools
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pokerlab import build, cli, db, guard, stats
from pokerlab.config import Config

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
EXPECTED = json.loads((HERE / "expected.json").read_text())
HERO = EXPECTED["hero"]


@pytest.fixture(scope="module")
def dbfile(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "pokerlab.db"
    c = db.connect(path)
    db.import_dir(c, FIXTURES, HERO)
    c.close()
    return path


@pytest.fixture(scope="module")
def con(dbfile):
    c = db.connect(dbfile)
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return Config(hero=HERO, out_dir=tmp_path_factory.mktemp("out"))


@pytest.fixture(scope="module")
def data(con, cfg):
    return build.build_data(con, cfg)


@pytest.fixture(scope="module")
def html_path(con, cfg):
    return build.build(con, cfg, open_browser=False)


@pytest.fixture(scope="module")
def html(html_path):
    return html_path.read_text(encoding="utf-8")


def embedded(html: str) -> dict:
    m = re.search(r'<script type="application/json" id="pl-data">(.*?)</script>', html, re.S)
    return json.loads(m.group(1))


# ---------------------------------------------------------------- data

def test_all_view_matches_summary(data, con, cfg):
    s = stats.summary(con, None, cfg)
    v = data["summaries"][data["views"]["all|all|all|all"]]
    for k in ("kpis", "preflop", "postflop", "by_position", "by_category", "targets"):
        assert v[k] == s[k]
    assert [(l["key"], l["count"], l["impact"]) for l in v["leaks"]] == \
        [(l["key"], l["count"], l["impact"]) for l in s["leaks"]]
    assert [r["count"] for r in v["river"]] == [r["count"] for r in s["river"]]
    assert v["kpis"]["hands"] == EXPECTED["total_hands"]


def test_every_combination_present(data):
    d = data["dims"]
    stakes = ["all", *[s["key"] for s in d["stakes"]]]
    keys = {"|".join(k) for k in itertools.product(["all", *d["games"]], ["all", *d["fmts"]], stakes,
                                                     [x["key"] for x in d["dates"]])}
    assert set(data["views"]) == keys
    assert d["fmts"] == ["9max", "6max", "HU"]
    assert [s["label"] for s in d["stakes"]] == ["5NL", "10NL"]
    assert all(v is None for k, v in data["views"].items() if k.startswith("mtt|"))
    assert len(data["summaries"]) < sum(v is not None for v in data["views"].values())    # deduped


@pytest.mark.parametrize("game,fmt,stake,preset", [
    (None, "6max", None, "all"), (None, None, 0.05, "all"), ("cash", "9max", 0.1, "all"), (None, None, None, "7d")])
def test_filtered_views_match_summary(data, con, cfg, game, fmt, stake, preset):
    days = {d["key"]: d for d in data["dims"]["dates"]}[preset]
    f = stats.Filter(date_from=days["date_from"], game_type=game, fmt=fmt, stake=stake)
    v = data["summaries"][data["views"][build.view_key(game, fmt, stake, preset)]]
    s = stats.summary(con, f, cfg)
    assert v["kpis"] == s["kpis"] and v["preflop"] == s["preflop"] and v["targets"] == s["targets"]
    assert v["kpis"]["hands"] > 0


def test_hands_and_flags(data, con, cfg):
    cols = data["hand_cols"]
    rows = [dict(zip(cols, h)) for h in data["hands"]]
    assert len(rows) == EXPECTED["total_hands"]
    assert sum(r["net"] for r in rows) == pytest.approx(EXPECTED["total_net_usd"], abs=0.01)
    for l in stats.leaks(con, None, cfg):
        assert {r["id"] for r in rows if l["key"] in r["flags"]} == set(l["hand_ids"])
    assert data["text_mode"] == "all" and len(data["texts"]) == len(rows)


def test_sessions(data):
    ss = data["sessions"]
    assert len(ss) == len(EXPECTED["sessions"])
    assert sum(s["hands"] for s in ss) == EXPECTED["total_hands"]
    assert sum(s["busted"] for s in ss) >= 1 and all("vpip" in s["stats"] for s in ss)


def test_size_budget_keeps_only_flagged_text(con, cfg):
    d = build.build_data(con, cfg, size_budget=100_000)
    flagged = {h[0] for h in d["hands"] if h[-1]}
    assert d["text_mode"] == "flagged" and set(d["texts"]) == flagged


def test_empty_db(tmp_path):
    c = db.connect(tmp_path / "empty.db")
    d = build.build_data(c, Config(hero=HERO))
    assert d["hands"] == [] and all(v is None for v in d["views"].values())
    assert "pl-data" in build.render(d)


# ---------------------------------------------------------------- html file

def test_html_self_contained(html, html_path):
    assert html_path.name == "dashboard.html"
    assert html_path.stat().st_size < 2_000_000
    assert "/*@@" not in html
    assert not re.search(r'(src|href)\s*=\s*["\']?(https?:)?//', html, re.I)
    assert not re.search(r"@import|url\(\s*['\"]?https?:", html, re.I)
    app = html.split('<script id="pl-app">', 1)[1]
    assert not re.search(r"\bfetch\(|XMLHttpRequest|WebSocket|sendBeacon", app)
    assert "var uPlot=" in html


def test_html_embeds_data(html, data):
    d = embedded(html)
    assert d["views"] == data["views"] and d["summaries"] == data["summaries"]
    assert d["texts"].keys() == data["texts"].keys()
    assert "</script" not in html.split('id="pl-data">', 1)[1].split("</script>", 1)[0]


def test_design_tokens(html):
    for token in ("#F5F5F7", "#1C1C1E", "#34C759", "#FF3B30", "#FF9F0A", "#0A84FF", "prefers-color-scheme: dark",
                  "prefers-reduced-motion", "backdrop-filter: blur(20px)", "tabular-nums", "border-radius: 14px"):
        assert token in html, token
    for page in ("page-overview", "page-sessions", "page-leaks", "page-hands"):
        assert f'id="{page}"' in html
    assert "No tournaments yet" in html


# ---------------------------------------------------------------- CLI

def test_cli_build(monkeypatch, tmp_path, capsys, dbfile):
    cfgfile = tmp_path / "config.toml"
    cfgfile.write_text(f'hero = "{HERO}"\ndb_path = "{dbfile}"\nout_dir = "{tmp_path / "out"}"\n')
    monkeypatch.setattr(guard, "running_processes", lambda: [])
    assert cli.main(["--config", str(cfgfile), "build", "--no-open"]) == 0
    assert (tmp_path / "out" / "dashboard.html").is_file()
    assert "dashboard.html" in capsys.readouterr().out


def test_cli_build_guarded(monkeypatch, tmp_path, capsys, dbfile):
    cfgfile = tmp_path / "config.toml"
    cfgfile.write_text(f'db_path = "{dbfile}"\nout_dir = "{tmp_path / "out"}"\n')
    monkeypatch.setattr(guard, "running_processes", lambda: ["/Applications/ACR.app/Contents/MacOS/ACR"])
    with pytest.raises(SystemExit):
        cli.main(["--config", str(cfgfile), "build", "--no-open"])
    assert guard.MESSAGE in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------- JS (optional: needs deno)

HARNESS = """
const DATA = JSON.parse(Deno.readTextFileSync(Deno.args[0]));
const rows = PL.rowsOf(DATA);
const out = {};
for (const [key, idx] of Object.entries(DATA.views)) {
  const [game, fmt, stake, date] = key.split("|");
  const hs = PL.filterHands(rows, DATA, { game, fmt, stake, date });
  const c = PL.curve(hs, "$"), b = PL.curve(hs, "bb");
  out[key] = { n: hs.length, net: c.net[c.net.length - 1], ev: c.ev[c.ev.length - 1], bb: b.net[b.net.length - 1],
               sessions: PL.bySession(hs, DATA.sessions).length, idx };
}
const h = rows.find(r => r.cards === "6d 6c");
out._cards = [PL.cardsMatch("Ah Kh", "AKs"), PL.cardsMatch("Ah Kd", "AKs"), PL.cardsMatch("Kd Ah", "ako"),
              PL.cardsMatch("Ah Kd", "Kd"), PL.cardsMatch("Ah Kd", "QQ"),
              PL.handFilter(rows, { q: "66", flag: "" }).length > 0, h ? h.cards : null];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("deno"), reason="deno not installed")
def test_js_matches_python(html, data, tmp_path):
    app = html.split('<script id="pl-app">', 1)[1].split("</script>", 1)[0]
    (tmp_path / "app.js").write_text(app + HARNESS)
    (tmp_path / "data.json").write_text(json.dumps(data))
    r = subprocess.run(["deno", "run", "--no-prompt", f"--allow-read={tmp_path}", str(tmp_path / "app.js"),
                        str(tmp_path / "data.json")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out.pop("_cards") == [True, False, True, True, False, True, "6d 6c"]
    for key, js in out.items():
        if js["idx"] is None:
            assert js["n"] == 0, key
            continue
        k = data["summaries"][js["idx"]]["kpis"]
        assert js["n"] == k["hands"], key
        assert js["net"] == pytest.approx(k["net"], abs=0.011), key
        assert js["bb"] == pytest.approx(k["net_bb"], abs=0.011), key
        assert js["ev"] == pytest.approx(k["allin_adj_net"], abs=0.011), key
        assert js["sessions"] == k["sessions"], key
