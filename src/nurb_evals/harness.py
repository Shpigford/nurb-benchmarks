"""The agent CLIs a row can be run on.

A row is measured through a harness's own CLI on the contributor's own subscription,
because that is how nurb is actually used: the score belongs to the model, the harness,
and the shipped skill together. An adapter is a command line and a usage parser,
nothing more; anything smarter belongs to the harness itself.

Usage parsing is best-effort on purpose. A harness that stops reporting cost still
produces a score; the row just carries less metadata.
"""

import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile


class ClaudeCode:
    """claude -p, print mode. --effort is native (low, medium, high, xhigh, max).

    Permissions are skipped because the trial runs unattended in a throwaway project
    directory; that is the same trust model as any headless agent run on this machine.
    """

    name = "claude"

    def environment(self, env):
        return contextlib.nullcontext(dict(env))

    def command(self, prompt, model=None, effort=None, instructions=None):
        cmd = [
            "claude",
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--dangerously-skip-permissions",
        ]
        if instructions:
            cmd += ["--append-system-prompt", instructions]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        return cmd

    def usage(self, stdout):
        result = None
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and (event.get("type") == "result" or "usage" in event):
                result = event
                break
        if result is None:
            return {}
        keep = {}
        for key in ("total_cost_usd", "num_turns", "duration_ms"):
            if key in result:
                keep[key] = result[key]
        # The models that actually served the session. --model accepts floating
        # aliases ("opus"), and rows pool on the model string, so the resolved ids
        # are what keeps two runs of an alias from pooling across a model release.
        served = result.get("modelUsage")
        if isinstance(served, dict) and served:
            keep["models"] = sorted(served)
        tokens = result.get("usage") or {}
        if not isinstance(tokens, dict):
            return keep
        for key in ("input_tokens", "output_tokens"):
            if key in tokens:
                keep[key] = tokens[key]
        return keep


class Codex:
    """codex exec, non-interactive mode, in codex's own workspace-write sandbox."""

    name = "codex"

    @contextlib.contextmanager
    def environment(self, env):
        source = pathlib.Path(
            env.get("CODEX_HOME", pathlib.Path.home() / ".codex")
        ).expanduser().resolve()
        auth = source / "auth.json"
        if not auth.is_file():
            raise RuntimeError(f"codex subscription auth not found at {auth}")
        with tempfile.TemporaryDirectory(prefix="nurb-codex-home-") as raw:
            home = pathlib.Path(raw)
            os.symlink(auth, home / "auth.json")
            clean = dict(env)
            clean["CODEX_HOME"] = str(home)
            yield clean

    def command(self, prompt, model=None, effort=None, instructions=None):
        cmd = [
            "codex",
            "exec",
            prompt,
            "--json",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "--ephemeral",
            "-s",
            "workspace-write",
        ]
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={effort}"]
        return cmd

    def usage(self, stdout):
        # JSONL events; the token_count event carries the totals when present.
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            info = event.get("info") or event.get("usage") or {}
            if isinstance(info, dict):
                tokens = {
                    k: info[k]
                    for k in ("input_tokens", "output_tokens", "total_tokens")
                    if k in info
                }
                if tokens:
                    return tokens
        return {}


# Isolated GROK_HOME has no user config, and Grok's Claude/Cursor compat
# defaults on. Without this, a trial still auto-scans ~/.claude/skills.
_ISOLATED_GROK_CONFIG = """\
[compat.claude]
skills = false
rules = false
agents = false
mcps = false
hooks = false

[compat.cursor]
skills = false
rules = false
agents = false
mcps = false
hooks = false
"""


class GrokBuild:
    """grok -p, headless single-turn. --reasoning-effort is native (low, medium, high, xhigh).

    Permissions are skipped because the trial runs unattended in a throwaway project
    directory; that is the same trust model as any headless agent run on this machine.
    """

    name = "grok"

    @contextlib.contextmanager
    def environment(self, env):
        source = pathlib.Path(
            env.get("GROK_HOME", pathlib.Path.home() / ".grok")
        ).expanduser().resolve()
        auth = source / "auth.json"
        if not auth.is_file():
            raise RuntimeError(f"grok subscription auth not found at {auth}")
        with tempfile.TemporaryDirectory(prefix="nurb-grok-home-") as raw:
            home = pathlib.Path(raw)
            os.symlink(auth, home / "auth.json")
            (home / "config.toml").write_text(_ISOLATED_GROK_CONFIG, encoding="utf-8")
            clean = dict(env)
            clean["GROK_HOME"] = str(home)
            # Env beats config.toml. A leftover GROK_CLAUDE_SKILLS_ENABLED=true
            # would re-open ~/.claude/skills.
            for key in list(clean):
                if key == "GROK_AGENT" or key.startswith(("GROK_CLAUDE_", "GROK_CURSOR_")):
                    clean.pop(key)
            yield clean

    def command(self, prompt, model=None, effort=None, instructions=None):
        cmd = [
            "grok",
            "-p",
            prompt,
            "--output-format",
            "streaming-json",
            "--always-approve",
            "--no-plan",
            "--no-ask-user",
            "--no-memory",
        ]
        if instructions:
            cmd += ["--rules", instructions]
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["--reasoning-effort", effort]
        return cmd

    def usage(self, stdout):
        # streaming-json ends with type=end; streaming-messages-json uses type=result.
        result = None
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and (
                event.get("type") in {"end", "result"} or "usage" in event
            ):
                result = event
                break
        if result is None:
            return {}
        keep = {}
        for key in ("total_cost_usd", "num_turns", "duration_ms"):
            if key in result:
                keep[key] = result[key]
        tokens = result.get("usage") or {}
        if not isinstance(tokens, dict):
            return keep
        for key in ("input_tokens", "output_tokens"):
            if key in tokens:
                keep[key] = tokens[key]
        return keep


# Pin default mode, always-proceed artifact review, and workspace-only access,
# and deny MCP tool calls for the session so personal settings and MCP servers
# do not alter or block a trial.
_AGY_SETTINGS = json.dumps(
    {
        "agentMode": "",
        "artifactReviewPolicy": "always-proceed",
        "allowNonWorkspaceAccess": False,
        "permissions": {"allow": [], "ask": [], "deny": ["mcp(*)"]},
    },
    separators=(",", ":"),
)


class Antigravity:
    """agy -p, headless print mode. --effort is native (low, medium, high, xhigh).

    agy reads AGENTS.md from the workspace directory automatically, so the
    materialized skill reaches the model without a separate flag. Permissions
    are skipped because the trial runs unattended in a throwaway project
    directory; that is the same trust model as any headless agent run on this
    machine.

    agy -p has no supported switch to skip the contributor's global skills
    (~/.gemini/skills, ~/.agents/skills), global rules (~/.gemini/GEMINI.md and
    ~/.gemini/AGENTS.md), plugins, or hooks, and saves each session under
    ~/.gemini/antigravity-cli/conversations. Run agy rows from a clean profile
    that has none of these.
    """

    name = "antigravity"
    binary = "agy"

    def environment(self, env):
        clean = dict(env)
        # Disable background self-updates so concurrent trials never race on
        # update.lock, get cycled mid-session, or drift harness_version mid-run.
        clean["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        return contextlib.nullcontext(clean)

    def command(self, prompt, model=None, effort=None, instructions=None):
        cmd = [
            self.binary,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--settings",
            _AGY_SETTINGS,
        ]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        return cmd

    def usage(self, stdout):
        # stream-json ends with {"event": "result", "result": {...}};
        # plain json output emits the result object directly at top level.
        result = None
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("event") == "result" and isinstance(event.get("result"), dict):
                result = event["result"]
                break
            if "event" not in event and isinstance(event.get("usage"), dict):
                result = event
                break
        if result is None:
            return {}
        keep = {}
        if "num_turns" in result:
            keep["num_turns"] = result["num_turns"]
        duration = result.get("duration_seconds")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            keep["duration_ms"] = round(duration * 1000)
        tokens = result.get("usage") or {}
        if not isinstance(tokens, dict):
            return keep
        for key in ("input_tokens", "output_tokens", "thinking_tokens"):
            if key in tokens:
                keep[key] = tokens[key]
        # agy's input_tokens excludes cached reads; map cache_read_tokens to
        # pricing.py's cache_read_input_tokens so list-price cost stays exact.
        if "cache_read_tokens" in tokens:
            keep["cache_read_input_tokens"] = tokens["cache_read_tokens"]
        return keep


HARNESSES = {h.name: h for h in (ClaudeCode(), Codex(), GrokBuild(), Antigravity())}


def binary(name):
    """The CLI executable for a harness (defaults to the harness name)."""
    h = HARNESSES.get(name)
    return getattr(h, "binary", name)


def version(name):
    """The harness's own version string, recorded on every row: two runs of the same
    model through different harness versions are different rows."""
    exe = binary(name)
    if shutil.which(exe) is None:
        return None
    try:
        done = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (done.stdout or done.stderr).strip().splitlines()
    return lines[0] if lines else None
