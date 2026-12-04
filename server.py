#!/usr/bin/env python3
"""Usage panel server: reads local Claude Code + Codex logs, serves /api/status and the phone page.
Listens on the LAN at http://<laptop-ip>:<PORT>/<PANEL_TOKEN>/ ; every path needs the secret token
because the page shows your prompts. Settings live in .env next to this file (see .env.example)."""
import os
import hmac
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home()
CLAUDE_LOGS = HOME / ".claude/projects"
CODEX_LOGS = HOME / ".codex/sessions"
CLAUDE_LIMITS = HOME / ".claude/usage-panel/statusline.json"
PAGE = Path(__file__).with_name("index.html")
ENV_FILE = Path(__file__).with_name(".env")
MANIFEST = json.dumps({"name": "AI Usage", "short_name": "AI Usage", "start_url": "./",
                       "display": "fullscreen", "orientation": "portrait",
                       "background_color": "#0e0e10", "theme_color": "#111111"}).encode()
UPDATE_EVERY = 6 * 3600   # how often to ask npm for the latest CLI versions
STALE = 600        # a session log silent this long is not "working"
SCAN_DAYS = 8      # weekly window + slack

_cache = {}        # path -> (mtime, size, parsed)


def ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


def cached(path, parse):
    st = path.stat()
    hit = _cache.get(path)
    if hit and hit[:2] == (st.st_mtime, st.st_size):
        return hit[2]
    rows = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass  # half-written last line
    val = parse(rows)
    val["mtime"] = st.st_mtime
    _cache[path] = (st.st_mtime, st.st_size, val)
    return val


def recent(root, pattern):
    cutoff = time.time() - SCAN_DAYS * 86400
    files = [p for p in root.glob(pattern) if p.stat().st_mtime >= cutoff]
    return sorted(files, key=lambda p: p.stat().st_mtime)


def short(text, n=160):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_tool(name, inp):
    if isinstance(inp, dict):
        for k in ("description", "file_path", "pattern", "url", "query", "command", "prompt", "skill"):
            if isinstance(inp.get(k), str) and inp[k].strip():
                return short(f"{name}: {inp[k]}", 120)
    return name


def token_sums(events, since):
    s = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    for t, u in events:
        if t >= since:
            for k in s:
                s[k] += u.get(k, 0)
    s["total"] = sum(s.values())
    return s


# ---------------- Claude Code ----------------

def parse_claude(rows):
    usage, seen = [], set()
    title = prompt = tool = model = None
    state, context = "idle", 0
    for r in rows:
        kind = r.get("type")
        if kind == "ai-title":
            title = r.get("aiTitle")
        if kind not in ("user", "assistant") or r.get("isSidechain"):
            continue
        msg = r.get("message") or {}
        content = msg.get("content")
        if kind == "user":
            texts = [content] if isinstance(content, str) else [
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
            texts = [t for t in texts if t.strip() and not t.lstrip().startswith("<")]
            if texts:
                prompt, tool = texts[0], None
            state = "working"  # a prompt or tool result is waiting for the model
            continue
        model = msg.get("model") or model
        u = msg.get("usage") or {}
        if msg.get("id") not in seen and u:
            seen.add(msg.get("id"))  # one API message is logged once per content block
            ev = {"input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0),
                  "cache_read": u.get("cache_read_input_tokens", 0),
                  "cache_write": u.get("cache_creation_input_tokens", 0)}
            usage.append((ts(r.get("timestamp")), ev))
            context = ev["input"] + ev["cache_read"] + ev["cache_write"]
        for c in content or []:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                tool = describe_tool(c.get("name"), c.get("input"))
        state = "idle" if msg.get("stop_reason") == "end_turn" else "working"
    return {"usage": usage, "title": title, "prompt": prompt, "tool": tool,
            "model": model, "state": state, "context": context}


def limit(block, window_h):
    if not isinstance(block, dict):
        return None
    pct = block.get("used_percentage", block.get("used_percent", block.get("utilization")))
    reset = block.get("resets_at")
    if isinstance(reset, str):
        reset = ts(reset)
    return {"used_pct": pct, "resets_at": reset, "window_h": window_h}


def claude_status(now):
    files = recent(CLAUDE_LOGS, "*/*.jsonl")
    sessions = [cached(p, parse_claude) for p in files]
    events = [e for s in sessions for e in s["usage"]]
    cur = sessions[-1] if sessions else {}
    working = bool(cur) and cur["state"] == "working" and now - cur["mtime"] < STALE

    line = {}
    try:
        line = json.loads(CLAUDE_LIMITS.read_text())
    except (OSError, ValueError):
        pass
    rl = line.get("rate_limits") or {}
    five, week = limit(rl.get("five_hour"), 5), limit(rl.get("seven_day"), 168)
    if five and five["resets_at"] and five["resets_at"] < now:
        five["used_pct"] = 0  # window rolled over since Claude Code last reported
    start5 = five["resets_at"] - 5 * 3600 if five and five["resets_at"] else now - 5 * 3600
    start7 = week["resets_at"] - 7 * 86400 if week and week["resets_at"] else now - 7 * 86400
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cost = (line.get("cost") or {}).get("total_cost_usd")
    return {
        "name": "Claude Code",
        "working": working,
        "title": cur.get("title"),
        "prompt": short(cur.get("prompt") or "", 220),
        "activity": cur.get("tool") if working else None,
        "model": cur.get("model") or (line.get("model") or {}).get("display_name"),
        "last_active": cur.get("mtime"),
        "five_hour": five, "weekly": week,
        "tokens_window": token_sums(events, start5),
        "tokens_today": token_sums(events, midnight),
        "tokens_week": token_sums(events, start7),
        "context_tokens": cur.get("context"),
        "context_max": (line.get("context_window") or {}).get("context_window_size"),
        "session_cost_usd": cost,
        "sessions_today": sum(1 for s in sessions if s["mtime"] >= midnight),
        "limits_source": "statusline" if rl else None,
        "running_version": line.get("version"),
    }


# ---------------- Codex ----------------

def parse_codex(rows):
    usage, limits, prompt, tool, model, plan = [], None, None, None, None, None
    state, context, ctx_max = "idle", 0, None
    for r in rows:
        p = r.get("payload") or {}
        kind = (r.get("type"), p.get("type"))
        if kind == ("turn_context", None):
            model = p.get("model") or model
        elif kind == ("event_msg", "task_started"):
            state, tool = "working", None
        elif kind == ("event_msg", "task_complete"):
            state = "idle"
        elif kind == ("response_item", "message") and p.get("role") == "user":
            texts = [c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict)]
            texts = [t for t in texts if t.strip() and not t.lstrip().startswith("<")]
            if texts:
                prompt = texts[0]
        elif kind[0] == "response_item" and p.get("type") in ("custom_tool_call", "function_call"):
            tool = describe_codex_tool(p)
        elif kind == ("event_msg", "token_count"):
            info = p.get("info") or {}
            last = info.get("last_token_usage") or {}
            if last:
                cached_in = last.get("cached_input_tokens", 0)
                usage.append((ts(r.get("timestamp")), {
                    "input": last.get("input_tokens", 0) - cached_in, "cache_read": cached_in,
                    "output": last.get("output_tokens", 0)}))
                context = last.get("input_tokens", 0)
            ctx_max = info.get("model_context_window") or ctx_max
            if p.get("rate_limits"):
                limits = (ts(r.get("timestamp")), p["rate_limits"])
                plan = p["rate_limits"].get("plan_type") or plan
    return {"usage": usage, "limits": limits, "prompt": prompt, "tool": tool, "model": model,
            "plan": plan, "state": state, "context": context, "ctx_max": ctx_max}


def describe_codex_tool(p):
    raw = p.get("input") or p.get("arguments") or ""
    try:
        args = json.loads(raw)
        if isinstance(args, dict):
            cmd = args.get("cmd") or args.get("command")
            return short(f"{p.get('name')}: {' '.join(cmd) if isinstance(cmd, list) else cmd or raw}", 120)
    except ValueError:
        pass
    return short(f"{p.get('name')}: {raw}", 120)


def codex_limit(block, now):
    if not isinstance(block, dict):
        return None
    reset = block.get("resets_at")
    pct = block.get("used_percent")
    if reset and reset < now:
        pct = 0  # window rolled over since Codex last reported
    return {"used_pct": pct, "resets_at": reset, "window_h": (block.get("window_minutes") or 0) / 60}


def codex_status(now):
    files = recent(CODEX_LOGS, "*/*/*/*.jsonl")
    sessions = [cached(p, parse_codex) for p in files]
    events = [e for s in sessions for e in s["usage"]]
    cur = sessions[-1] if sessions else {}
    working = bool(cur) and cur["state"] == "working" and now - cur["mtime"] < STALE
    reported = [s["limits"] for s in sessions if s["limits"]]
    rl = max(reported, key=lambda x: x[0])[1] if reported else {}
    five, week = codex_limit(rl.get("primary"), now), codex_limit(rl.get("secondary"), now)
    start5 = five["resets_at"] - 5 * 3600 if five and five["resets_at"] else now - 5 * 3600
    start7 = week["resets_at"] - 7 * 86400 if week and week["resets_at"] else now - 7 * 86400
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return {
        "name": "Codex",
        "working": working,
        "title": None,
        "prompt": short(cur.get("prompt") or "", 220),
        "activity": cur.get("tool") if working else None,
        "model": cur.get("model"),
        "plan": rl.get("plan_type"),
        "last_active": cur.get("mtime"),
        "five_hour": five, "weekly": week,
        "tokens_window": token_sums(events, start5),
        "tokens_today": token_sums(events, midnight),
        "tokens_week": token_sums(events, start7),
        "context_tokens": cur.get("context"),
        "context_max": cur.get("ctx_max"),
        "sessions_today": sum(1 for s in sessions if s["mtime"] >= midnight),
        "limits_source": "codex log" if rl else None,
    }


# ---------------- version / update check ----------------

PACKAGES = {"claude": ("@anthropic-ai/claude-code", "claude"), "codex": ("@openai/codex", "codex")}
_versions = {}     # key -> {"installed": str|None, "latest": str|None}


def vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def update_note(running, installed, latest):
    """Badge text, or None when the version in use is current (or unknown)."""
    current = running or installed
    if not (latest and current and vkey(latest) > vkey(current)):
        return None
    if installed and vkey(installed) >= vkey(latest):
        return f"restart for v{latest}"  # auto-updater already installed it; this session is older
    return f"update v{latest}"


def cli_version(cmd):
    exe = shutil.which(cmd) or shutil.which(cmd, path=f"{HOME}/.local/bin:{HOME}/.npm-global/bin")
    if not exe:
        return None
    out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15).stdout
    m = re.search(r"\d+\.\d+\.\d+", out)
    return m.group(0) if m else None


def npm_latest(pkg):
    with urllib.request.urlopen(f"https://registry.npmjs.org/{pkg}/latest", timeout=10) as r:
        return json.load(r).get("version")


def refresh_versions():
    for key, (pkg, cmd) in PACKAGES.items():
        info = {}
        for field, fn, arg in (("installed", cli_version, cmd), ("latest", npm_latest, pkg)):
            try:
                info[field] = fn(arg)
            except Exception:  # offline or CLI missing: just no badge
                info[field] = None
        _versions[key] = info


def version_loop():
    while True:
        refresh_versions()
        time.sleep(UPDATE_EVERY)


def with_versions(key, d, running=None):
    v = _versions.get(key, {})
    d["version"] = running or v.get("installed")
    d["update"] = update_note(running, v.get("installed"), v.get("latest"))
    return d


def status():
    now = time.time()
    out = {"now": now}
    for key, fn in (("claude", claude_status), ("codex", codex_status)):
        try:
            out[key] = fn(now)
            with_versions(key, out[key], out[key].pop("running_version", None))
        except Exception as e:  # one broken log must not blank the other half
            out[key] = {"error": f"{type(e).__name__}: {e}"}
    return out


def load_env(path=ENV_FILE):
    """Minimal KEY=VALUE .env reader; real environment variables win."""
    env = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, sep, val = line.partition("=")
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]  # only a matching pair: commands may end in a quote
            if sep and not key.strip().startswith("#"):
                env[key.strip()] = val
    env.update({k: v for k, v in os.environ.items() if k in env or k.startswith("PANEL_")})
    return env


def load_token(env, path=ENV_FILE):
    token = env.get("PANEL_TOKEN")
    if not token:  # first run: create a token and keep it in .env
        token = secrets.token_urlsafe(9)
        with open(path, "a") as f:
            f.write(f"PANEL_TOKEN={token}\n")
        path.chmod(0o600)
    return token


TOKEN = None


def route(path):
    """'/<token>/rest?query' -> 'rest' ('' for the page); None when the token is wrong."""
    parts = path.split("?", 1)[0].split("/", 2)  # ['', token, rest]
    if len(parts) < 3 or not hmac.compare_digest(parts[1].encode(), TOKEN.encode()):
        return None
    return parts[2]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        sub = route(self.path)
        if sub is None:
            if self.path.split("?")[0] == f"/{TOKEN}":  # missing trailing slash breaks relative URLs
                self.send_response(301)
                self.send_header("Location", f"/{TOKEN}/")
                self.end_headers()
            else:
                self.send_error(404)
            return
        if sub == "api/status":
            body, ctype = json.dumps(status()).encode(), "application/json"
        elif sub in ("", "index.html"):
            body, ctype = PAGE.read_bytes(), "text/html; charset=utf-8"
        elif sub == "manifest.json":
            body, ctype = MANIFEST, "application/manifest+json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    env = load_env()
    TOKEN = load_token(env)
    threading.Thread(target=version_loop, daemon=True).start()
    host, port = env.get("PANEL_HOST", "0.0.0.0"), int(env.get("PANEL_PORT", 8787))
    print(f"panel: http://<laptop-ip>:{port}/<PANEL_TOKEN from .env>/", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()
