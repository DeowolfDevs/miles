"""Brains that run a command-line AI the owner is already signed in to.

    claude_code  Claude Code, signed in with a Claude Pro/Max subscription
    gemini_cli   Gemini CLI, signed in with a Google account

Miles's tools reach them through `miles mcp` (a small MCP server).
Each turn is a fresh run with the recent conversation written into the prompt.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import paths
from .base import Brain, BrainError

TIMEOUT = 300


def _candidates(name):
    home = Path.home()
    exe = ".exe" if sys.platform == "win32" else ""
    return [home / ".local" / "bin" / f"{name}{exe}", home / f".{name}" / "local" / name,
            Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name,
            Path(os.environ.get("APPDATA", home)) / "npm" / f"{name}.cmd"]


def find(name):
    found = shutil.which(name)
    if found:
        return found
    for c in _candidates(name):
        if c.exists():
            return str(c)
    return None


def mcp_server_spec():
    cmd = paths.self_command()
    from .. import family
    env = {"MILES_HOME": str(paths.home())}
    if family.speaker_id():
        env["MILES_SPEAKER"] = str(family.speaker_id())   # so tools know who "me" is
    if not paths.frozen():  # running from source: let `python -m miles` find the package
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    return {"command": cmd[0], "args": cmd[1:] + ["mcp"], "env": env}


def _prompt(system, history, text):
    from .. import family
    who = family.speaker_name() or "Family member"
    convo = "\n".join(f"{who if m['role'] == 'user' else 'You'}: {m['text']}" for m in history[-12:])
    return (f"<instructions>\n{system}\nYour tools are the 'miles' MCP tools. Reply with only your message "
            f"to {who}.\n</instructions>\n\n"
            + (f"<recent_conversation>\n{convo}\n</recent_conversation>\n\n" if convo else "")
            + f"{who}'s new message: {text}")


def _run(cmd, stdin_text, cwd):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        p = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, encoding="utf-8",
                           timeout=TIMEOUT, cwd=str(cwd), creationflags=flags)
    except FileNotFoundError:
        raise BrainError(f"{cmd[0]} isn't installed any more.") from None
    except subprocess.TimeoutExpired:
        raise BrainError("That took too long and was stopped. Try something smaller.") from None
    return p


class ClaudeCode(Brain):
    type = "claude_code"
    label = "Claude (subscription, via Claude Code)"

    def __init__(self, model=""):
        self.bin = find("claude")
        self.model = model

    def reply(self, history, text):
        if not self.bin:
            raise BrainError("Claude Code isn't installed. Open Miles's settings page to set it up.")
        cmd = [self.bin, "-p", "--output-format", "json",
               "--mcp-config", json.dumps({"mcpServers": {"miles": mcp_server_spec()}}),
               "--strict-mcp-config",
               # only web search from Claude's own tools: no files, no commands, no page fetching
               # (pages go through Miles's read_web_page, which refuses local addresses)
               "--tools", "WebSearch", "--allowedTools", "mcp__miles,WebSearch",
               "--disable-slash-commands"]
        if self.model:
            cmd += ["--model", self.model]
        p = _run(cmd, _prompt(self.system(), history, text), paths.workspace_dir())
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            err = (p.stderr or p.stdout).strip()
            if "login" in err.lower() or "auth" in err.lower():
                raise BrainError("Claude Code isn't signed in. Run `claude` once in a terminal and sign in.") from None
            raise BrainError(f"Claude Code failed: {err[:300] or 'no output'}") from None
        result = (out.get("result") or "").strip()
        if out.get("is_error"):
            low = result.lower()
            if "limit" in low:
                raise BrainError("Your Claude plan's usage limit is reached. It resets in a few hours.")
            if "login" in low or "auth" in low or "api key" in low:
                raise BrainError("Claude Code isn't signed in. Run `claude` once in a terminal and sign in.")
            raise BrainError(f"Claude Code: {result[:300]}")
        return result

    def ask(self, prompt):
        """Claude Code with every tool switched off: it can only read and answer."""
        if not self.bin:
            raise BrainError("Claude Code isn't installed.")
        cmd = [self.bin, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
               "--mcp-config", json.dumps({"mcpServers": {}}), "--disable-slash-commands"]
        if self.model:
            cmd += ["--model", self.model]
        p = _run(cmd, prompt, paths.workspace_dir())
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise BrainError(f"Claude Code failed: {(p.stderr or p.stdout).strip()[:300] or 'no output'}") from None
        if out.get("is_error"):
            raise BrainError(f"Claude Code: {(out.get('result') or '')[:300]}")
        return (out.get("result") or "").strip()


class GeminiCli(Brain):
    type = "gemini_cli"
    label = "Gemini (Google sign-in, via Gemini CLI)"

    def __init__(self, model=""):
        self.bin = find("gemini")
        self.model = model

    def _workspace(self):
        ws = paths.workspace_dir()
        d = ws / ".gemini"
        d.mkdir(exist_ok=True)
        spec = dict(mcp_server_spec(), trust=True)
        settings = {"mcpServers": {"miles": spec},
                    # only web search from Gemini CLI's own tools: no shell, files or page fetching
                    "coreTools": ["google_web_search"],
                    "tools": {"core": ["google_web_search"]}}
        (d / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
        return ws

    def write(self, prompt):
        return self.reply([], prompt)

    def reply(self, history, text):
        if not self.bin:
            raise BrainError("Gemini CLI isn't installed. Open Miles's settings page to set it up.")
        cmd = [self.bin, "--output-format", "json"]
        if self.model:
            cmd += ["--model", self.model]
        p = _run(cmd, _prompt(self.system(), history, text), self._workspace())
        raw = p.stdout.strip()
        try:
            out = json.loads(raw[raw.index("{"):])
            if out.get("error"):
                raise BrainError(f"Gemini CLI: {str(out['error'].get('message', out['error']))[:300]}")
            return (out.get("response") or "").strip()
        except ValueError:
            if p.returncode != 0:
                err = (p.stderr or raw).strip()
                if "auth" in err.lower() or "login" in err.lower():
                    raise BrainError("Gemini CLI isn't signed in. Run `gemini` once in a terminal and sign in.") from None
                if "quota" in err.lower() or "429" in err:
                    raise BrainError("Gemini's free daily limit is used up. It resets tomorrow.") from None
                raise BrainError(f"Gemini CLI failed: {err[:300]}") from None
            return raw
