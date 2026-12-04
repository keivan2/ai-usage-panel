"""Run: python3 -m pytest test_server.py  (or python3 test_server.py)"""
import server


def asst(mid, stop, content=(), t="2026-12-04T10:00:00Z"):
    return {"type": "assistant", "timestamp": t, "message": {
        "id": mid, "model": "m", "stop_reason": stop, "content": list(content),
        "usage": {"input_tokens": 1, "output_tokens": 10, "cache_read_input_tokens": 100,
                  "cache_creation_input_tokens": 5}}}


def test_claude_dedupes_message_blocks_and_tracks_state():
    rows = [{"type": "user", "message": {"content": "<system-reminder>x</system-reminder>"}},
            {"type": "user", "message": {"content": "build the panel"}},
            asst("a", None, [{"type": "tool_use", "name": "Bash", "input": {"description": "list files"}}]),
            asst("a", "tool_use")]  # same API message logged twice
    s = server.parse_claude(rows)
    assert len(s["usage"]) == 1
    assert s["prompt"] == "build the panel"
    assert s["tool"] == "Bash: list files"
    assert s["state"] == "working"
    s = server.parse_claude(rows + [asst("b", "end_turn")])
    assert s["state"] == "idle" and len(s["usage"]) == 2


def test_codex_state_and_limit_rollover():
    rl = {"primary": {"used_percent": 40.0, "window_minutes": 300, "resets_at": 1000},
          "secondary": {"used_percent": 16.0, "window_minutes": 10080, "resets_at": 9000}, "plan_type": "plus"}
    rows = [{"type": "event_msg", "payload": {"type": "task_started"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
                                                  "input": '{"cmd": ["ls", "-la"]}'}},
            {"type": "event_msg", "timestamp": "2026-12-04T10:00:00Z", "payload": {
                "type": "token_count", "rate_limits": rl,
                "info": {"last_token_usage": {"input_tokens": 50, "cached_input_tokens": 30, "output_tokens": 7}}}}]
    s = server.parse_codex(rows)
    assert s["state"] == "working" and s["tool"] == "exec: ls -la"
    assert s["usage"][0][1] == {"input": 20, "cache_read": 30, "output": 7}
    assert server.parse_codex(rows + [{"type": "event_msg", "payload": {"type": "task_complete"}}])["state"] == "idle"
    assert server.codex_limit(rl["primary"], now=2000)["used_pct"] == 0      # window already reset
    assert server.codex_limit(rl["secondary"], now=2000)["used_pct"] == 16.0


def test_route_requires_token():
    server.TOKEN = "s3cret"
    assert server.route("/s3cret/") == ""
    assert server.route("/s3cret/api/status?x=1") == "api/status"
    assert server.route("/") is None
    assert server.route("/api/status") is None
    assert server.route("/wrong/api/status") is None
    assert server.route("/s3cret") is None  # handler redirects this to the slash form


def test_load_env_quotes_and_token_creation(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nA="quoted"\nCMD=exec node "$D/x.cjs"\nEMPTY=\n')
    env = server.load_env(env_file)
    assert env["A"] == "quoted"
    assert env["CMD"] == 'exec node "$D/x.cjs"'  # trailing quote kept: not a matching pair
    assert "# comment" not in env
    token = server.load_token(env, env_file)     # no PANEL_TOKEN yet -> generated and saved
    assert token and server.load_env(env_file)["PANEL_TOKEN"] == token
    assert server.load_token(server.load_env(env_file), env_file) == token


def test_update_note():
    assert server.update_note("2.1.336", "2.1.336", "2.1.337") == "update v2.1.337"
    assert server.update_note("2.1.336", "2.1.337", "2.1.337") == "restart for v2.1.337"  # installed, not running
    assert server.update_note(None, "0.174.0", "0.174.0") is None
    assert server.update_note(None, "0.9.0", "0.10.0") == "update v0.10.0"   # numeric, not string compare
    assert server.update_note("2.1.338", "2.1.338", "2.1.337") is None      # ahead of npm
    assert server.update_note(None, None, "1.0.0") is None                   # unknown local version
    assert server.update_note("1.0.0", "1.0.0", None) is None                # offline


if __name__ == "__main__":
    test_update_note()
    import pathlib
    import tempfile
    test_load_env_quotes_and_token_creation(pathlib.Path(tempfile.mkdtemp()))
    test_claude_dedupes_message_blocks_and_tracks_state()
    test_codex_state_and_limit_rollover()
    test_route_requires_token()
    print("ok")
