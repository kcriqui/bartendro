import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "check_demo_log", Path(__file__).resolve().parent.parent / "scripts" / "check_demo_log.py")
cdl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cdl)

# IPs below are from the documentation ranges (RFC 5737: 192.0.2.x, 198.51.100.x, 203.0.113.x) or
# well-known public resolvers, not real visitors.
NOW = datetime(2026, 10, 3, 20, 0, tzinfo=UTC)


def entry(minutes_ago, ip, m, path, status):
    t = NOW - timedelta(minutes=minutes_ago)
    return {"t": t.isoformat(), "time": t, "ip": ip, "m": m, "path": path, "status": status}


def test_routine_scanning_and_visitors_are_ok():
    entries = [entry(50, "203.0.113.10", "GET", "/.git/config", 404),
               entry(40, "203.0.113.20", "GET", "/wp-config.php", 404),
               entry(30, "198.51.100.50", "GET", "/", 200), entry(30, "198.51.100.50", "WS", "/ws", 101),
               entry(25, "198.51.100.50", "GET", "/sim", 200),  # the simulator page (2026-10-31)
               entry(25, "198.51.100.50", "WS", "/ws/sim", 101),
               entry(20, "100.64.0.38", "POST", "/admin/party/3", 303)]   # our tailnet (100.64.0.0/10)
    alerts, notes = cdl.check(entries, None, NOW)
    assert alerts == []
    assert any("routine scanning: 2 probes" in n for n in notes)
    assert any(n.startswith("visitor 198.51.100.50") for n in notes)


def test_alerts():
    entries = [entry(50, "203.0.113.30", "POST", "/api/pumps/run", 202),     # an outsider changing things
               entry(40, "9.9.9.9", "GET", "/.env", 200),                  # a probe that got somewhere
               entry(30, "8.8.8.8", "GET", "/admin", 500)]
    entries += [entry(10, "1.2.3.4", "GET", "/", 200) for _ in range(cdl.FLOOD_PER_MIN + 1)]
    alerts, _ = cdl.check(entries, None, NOW)
    text = "\n".join(alerts)
    assert "203.0.113.30 changed things" in text and "/api/pumps/run" in text
    assert "9.9.9.9 GET /.env -> 200" in text
    assert "1 server error(s)" in text
    assert "1.2.3.4 made 121 requests in one minute" in text


def test_only_new_entries_and_stale_log():
    old = [entry(60 * 48, "198.51.100.50", "POST", "/admin/options", 303)]
    alerts, notes = cdl.check(old, old[0]["time"], NOW)
    assert any("nothing logged since" in a for a in alerts)   # 48 h of silence
    assert "no new requests since the last check" in notes
    assert cdl.check([], None, NOW)[0][0].startswith("no access log")


def test_crawlers_are_named_and_not_called_scanners():
    bot = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"
    entries = [dict(entry(50, "198.51.100.151", "GET", "/robots.txt", 404), ua=bot)]
    entries += [dict(entry(40 - i, "198.51.100.151", "GET", f"/admin/drink/{i}", 200), ua=bot) for i in range(5)]
    entries += [entry(30, "203.0.113.40", "GET", "/wp-login.php", 404), entry(29, "203.0.113.40", "GET", "/", 200)]
    alerts, notes = cdl.check(entries, None, NOW)
    assert alerts == []
    assert "crawler ClaudeBot: 6 requests (5 admin pages) from 198.51.100.151" in notes
    scanning = next(n for n in notes if n.startswith("routine scanning"))
    assert "198.51.100.151" not in scanning and "203.0.113.40 (1 probes / 2 requests)" in scanning
