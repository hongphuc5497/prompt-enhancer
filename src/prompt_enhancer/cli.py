#!/usr/bin/env python3
"""
prompt-enhancer CLI — unified entry point.

Usage:
    pe persona "a Rust dev who likes functional style"     # 7-section persistent system prompt
    pe enhance-task "fix the login bug"                    # inline task refinement
    pe install "a security reviewer" --agent claude         # safe install with backup
    pe benchmark --enhance "a Go backend dev"               # benchmark before/after
    pe store stats                                          # analytics
    pe doctor                                               # health check
    pe init                                                 # interactive config setup

Install:
    pip install git+https://github.com/hongphuc5497/prompt-enhancer.git
    brew install hongphuc5497/tap/prompt-enhancer
    curl -fsSL https://raw.githubusercontent.com/hongphuc5497/prompt-enhancer/main/install.sh | sh
"""

import json
import os
import sys
import time
import shutil
import argparse
import subprocess
import urllib.request
import urllib.error
from pathlib import Path

from . import __version__ as VERSION
from . import term

# ═══════════════════════════════════════════════════════════════════
# Config
# ═══════════════════════════════════════════════════════════════════

STORE_DIR = Path.home() / ".prompt-enhancer"
STORE_FILE = STORE_DIR / "store.jsonl"

AGENT_CONFIGS = {
    "claude":    {"path": "CLAUDE.md", "desc": "Claude Code — auto-loaded every session"},
    "codex":     {"path": ".codex/system.md", "desc": "Codex CLI — system-level instructions"},
    "opencode":  {"path": "AGENTS.md", "desc": "OpenCode"},
    "cursor":    {"path": ".cursorrules", "desc": "Cursor"},
    "auggie":    {"path": "AGENTS.md", "desc": "Auggie (Augment)"},
    "copilot":   {"path": ".github/copilot-instructions.md", "desc": "GitHub Copilot"},
    "aider":     {"path": None, "desc": "Aider (prints launch command)"},
}

PROFILES = ["senior-dev", "architect", "reviewer", "sre", "product", "mentor"]

CONTEXT_PATTERNS = ["AGENTS.md", "CLAUDE.md", ".cursorrules", ".github/copilot-instructions.md"]
STACK_SIGNALS = ["package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile", "docker-compose.yml"]

# Dirs never worth scanning for context — heavy, vendored, or VCS internals.
IGNORE_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__",
               "dist", "build", "target", ".next", ".nuxt", ".mypy_cache",
               ".pytest_cache", ".ruff_cache", ".tox", "vendor", ".idea",
               ".gradle", ".cache"}

# Filenames/suffixes we never read into a prompt (avoid leaking secrets to the LLM).
SENSITIVE_EXACT = {"id_rsa", "id_ed25519", "id_dsa", "id_ecdsa"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")

# Context discovery never descends deeper than this — agent configs live near
# the root, and unbounded walks stall `pe persona` on monorepos/network mounts.
CONTEXT_WALK_MAX_DEPTH = 6


def load_config():
    env_file = Path.home() / ".prompt-enhancer.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, val = line.partition("=")
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    if base_url.endswith("/v1"):
        base_url = base_url[:-len("/v1")]
    return {
        "api_key": os.environ.get("LLM_API_KEY", ""),
        "base_url": base_url,
        "model": os.environ.get("LLM_MODEL", "deepseek-chat"),
    }


# ═══════════════════════════════════════════════════════════════════
# Workspace Context (Auggie's #1 blocker fix)
# ═══════════════════════════════════════════════════════════════════

def _is_sensitive(name):
    """True if a filename looks like a secret we shouldn't ship to an LLM."""
    return (name in SENSITIVE_EXACT
            or name.startswith(".env")
            or name.endswith(SENSITIVE_SUFFIXES))


def collect_context(project_dir, max_content=2000):
    """Discover and read project context files. Mirrors Auggie's workspace
    awareness. Prunes heavy/vendored dirs (IGNORE_DIRS) and skips
    secret-looking files so they never reach the LLM."""
    root = Path(project_dir).resolve()
    context_parts = []

    # Context files (AGENTS.md, CLAUDE.md, etc.) — recursive but pruned;
    # the shallowest match for each pattern wins. Hidden dirs are skipped
    # (except .github, which holds copilot-instructions.md) so agent-tooling
    # trees like .claude/ or .agents/ never leak nested configs into prompts.
    wanted = {Path(p).name for p in CONTEXT_PATTERNS}
    found = {}  # basename -> (depth, Path)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth >= CONTEXT_WALK_MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS
                           and (not d.startswith(".") or d == ".github")]
        for fn in filenames:
            if fn in wanted and not _is_sensitive(fn):
                prev = found.get(fn)
                if prev is None or depth < prev[0]:
                    found[fn] = (depth, Path(dirpath) / fn)
        if len(found) == len(wanted) and all(d == 0 for d, _ in found.values()):
            break  # every pattern already matched at the root — can't improve

    for pattern in CONTEXT_PATTERNS:  # stable, documented order
        entry = found.get(Path(pattern).name)
        if not entry:
            continue
        # Never follow symlinks out of the project — a committed symlink named
        # CLAUDE.md pointing at ~/.aws/credentials must not reach the LLM.
        if entry[1].is_symlink():
            continue
        try:
            content = entry[1].read_text()
        except (PermissionError, OSError, UnicodeDecodeError):
            continue
        if len(content) > max_content:
            content = content[:max_content] + "\n... (truncated)"
        context_parts.append(f"## {entry[1].name}\n```\n{content}\n```")

    # Stack signals (package.json, Cargo.toml, etc.) — project root only.
    for signal in STACK_SIGNALS:
        path = root / signal
        if path.exists() and not path.is_symlink() and not _is_sensitive(path.name):
            try:
                content = path.read_text()
            except (PermissionError, OSError, UnicodeDecodeError):
                continue
            if len(content) > max_content:
                content = content[:max_content] + "\n... (truncated)"
            context_parts.append(f"## {signal} (tech stack)\n```\n{content}\n```")

    return "\n\n".join(context_parts)


# ═══════════════════════════════════════════════════════════════════
# LLM
# ═══════════════════════════════════════════════════════════════════

class LLMError(Exception):
    """An LLM API call failed. Raised instead of exiting so the enhancement
    functions stay importable; the CLI boundary in main() turns it into a
    clean error message."""


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _endpoint(base_url, suffix):
    """Join base_url with an OpenAI-style path suffix without doubling /v1.

    Handles a bare host, a host ending in /v1, or a full URL already ending in
    the suffix. `suffix` is given without a leading slash (e.g. 'chat/completions').
    """
    base = base_url.rstrip("/")
    suffix = suffix.strip("/")
    if base.endswith("/" + suffix):
        return base
    if base.endswith("/v1"):
        return f"{base}/{suffix}"
    return f"{base}/v1/{suffix}"


def _sleep_backoff(attempt, retry_after=None):
    """Exponential backoff (1s, 2s, 4s, ...), honoring a Retry-After header."""
    delay = float(2 ** attempt)
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except (TypeError, ValueError):
            pass
    time.sleep(delay)


def call_llm(prompt, config, model=None, max_tokens=4096, temperature=0.7,
             retries=3, timeout=180):
    """Call an OpenAI-compatible chat-completions endpoint.

    Retries transient failures (timeouts, connection errors, 429/5xx) with
    exponential backoff. Raises LLMError on unrecoverable failures.
    """
    url = _endpoint(config["base_url"], "chat/completions")
    body = json.dumps({
        "model": model or config["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode()

    last_err = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {config['api_key']}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read().decode())
            try:
                content = result["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"Unexpected API response: {json.dumps(result)[:200]}")
            if content is None:
                raise LLMError(f"Unexpected API response: {json.dumps(result)[:200]}")
            return content
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode(errors="replace")[:500]
            except Exception:
                detail = ""
            last_err = LLMError(f"API error ({e.code}): {detail}")
            if e.code in RETRYABLE_STATUS and attempt < retries - 1:
                _sleep_backoff(attempt, e.headers.get("Retry-After") if e.headers else None)
                continue
            raise last_err
        except (urllib.error.URLError, TimeoutError) as e:
            reason = getattr(e, "reason", e)
            last_err = LLMError(f"Connection error: {reason} (check LLM_BASE_URL: {config['base_url']})")
            if attempt < retries - 1:
                _sleep_backoff(attempt)
                continue
            raise last_err
        except json.JSONDecodeError:
            raise LLMError("API returned invalid JSON. Check your LLM_BASE_URL.")
    raise last_err or LLMError("LLM call failed after retries")


# ═══════════════════════════════════════════════════════════════════
# Store
# ═══════════════════════════════════════════════════════════════════

STORE_INITIALIZED = False

def store_init():
    """Show first-run privacy notice."""
    global STORE_INITIALIZED
    if STORE_INITIALIZED:
        return
    STORE_INITIALIZED = True
    marker = STORE_DIR / ".initialized"
    if not marker.exists():
        print("📊 Prompt Enhancer stores enhancement history locally.", file=sys.stderr)
        print(f"   Data saved to: {STORE_FILE}", file=sys.stderr)
        print("   Your seed and discovered workspace files are sent to the configured LLM", file=sys.stderr)
        print("   (LLM_BASE_URL, or the --via agent); pass --no-context to limit sharing.", file=sys.stderr)
        print("   Use 'pe store delete <id>' or 'pe store clear' to manage.", file=sys.stderr)
        print("   Use --no-store to skip saving. See README for details.", file=sys.stderr)
        print("", file=sys.stderr)
        _ensure_store_dir()
        marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def _ensure_store_dir():
    """Create the store dir/file with owner-only permissions — records
    contain prompt content, which may include project details. The file is
    pre-created 0600 so an append never creates it with the looser umask
    default."""
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        STORE_DIR.chmod(0o700)
        if not STORE_FILE.exists():
            STORE_FILE.touch(mode=0o600)
        else:
            STORE_FILE.chmod(0o600)
    except OSError:
        pass  # non-POSIX filesystems


def store_save(seed, enhanced, agent=None, project=None, profile=None, benchmark=None,
               duration_ms=None, generator=None):
    """Append one enhancement record.

    `agent` = install target (set by `pe install`); `generator` = how it was
    produced ("api" or the --via agent name). They were historically conflated
    in `agent`; readers fall back to `agent` for old records.
    """
    import uuid
    _ensure_store_dir()
    record = {
        "id": str(uuid.uuid4())[:12],
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seed": seed[:500],
        "seed_length": len(seed),
        "enhanced": enhanced[:5000],
        "enhanced_length": len(enhanced),
        "agent": agent,
        "generator": generator,
        "project": project or str(Path.cwd()),
        "profile": profile,
        "benchmark": benchmark,
        "model": os.environ.get("LLM_MODEL", "unknown"),
        "version": VERSION,
        "duration_ms": duration_ms,
    }
    with open(STORE_FILE, "a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record["id"]


def store_read():
    """All parseable records. Non-dict JSON lines (a hand-edited or corrupt
    store) are skipped rather than crashing every store command."""
    if not STORE_FILE.exists():
        return []
    records = []
    for line in STORE_FILE.read_text().strip().splitlines():
        if line.strip():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def store_delete(record_id):
    """Delete one record by id. Operates on raw lines so unparseable lines
    survive, and replaces the file atomically so a crash can't destroy it."""
    if not STORE_FILE.exists():
        return False
    kept, deleted = [], False
    for line in STORE_FILE.read_text().splitlines():
        if line.strip():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)
                continue
            if isinstance(record, dict) and record.get("id") == record_id:
                deleted = True
                continue
        kept.append(line)
    if not deleted:
        return False
    import tempfile
    fd, tmp_path = tempfile.mkstemp(dir=STORE_DIR, prefix=".store-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(kept) + ("\n" if kept else ""))
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, STORE_FILE)
    except OSError:
        os.unlink(tmp_path)
        raise
    return True


def store_clear():
    if STORE_FILE.exists():
        STORE_FILE.write_text("")
    return True


# ═══════════════════════════════════════════════════════════════════
# Persona Engine (7-section system prompt)
# ═══════════════════════════════════════════════════════════════════

PERSONA_PROMPT = """You are a prompt engineer. Transform a rough persona idea into a production-quality system prompt with 7 sections.

SECTIONS: ROLE (identity) → CONTEXT (project specifics) → BEHAVIORAL RULES → TECHNICAL GUIDELINES → OUTPUT FORMAT → PITFALLS/GUARDRAILS → EXAMPLES

RULES:
- Be CONCRETE — reference actual tools, patterns, and conventions from the workspace context
- Be ACTIONABLE — rules must translate directly into agent behavior
- Be CONCISE — 2-4 bullets per section
- Include a short "pro tip" at the end
- Output ONLY the system prompt markdown, no preamble"""


def persona(seed, config, workspace_context="", profile=None, concise=False):
    """Generate a 7-section system prompt."""
    profile_instruction = ""
    if profile:
        profiles = {
            "senior-dev": "Focus: technical depth, testing rigor, edge-case awareness.",
            "architect": "Focus: system design, trade-off analysis, scalability.",
            "reviewer": "Focus: security, performance, code smells, best-practices.",
            "sre": "Focus: observability, reliability, incident response, IaC.",
            "product": "Focus: user experience, feature prioritization, stakeholders.",
            "mentor": "Focus: teaching, explanation, onboarding, pair-programming.",
        }
        profile_instruction = f"\n\nProfile: {profiles.get(profile, '')}"

    concise_note = "\n\nMake this brief — 1-2 bullets per section. Skip EXAMPLES if zero-shot is viable." if concise else ""
    context_block = f"\n\n## Workspace context\n{workspace_context}" if workspace_context else ""

    prompt = f"""{PERSONA_PROMPT}{concise_note}

## Seed (rough persona idea)
{seed}
{profile_instruction}
{context_block}

## Output
Output ONLY the system prompt markdown. Start with "# System Prompt: <Role Name>"."""

    return call_llm(prompt, config, temperature=0.7)


# ═══════════════════════════════════════════════════════════════════
# Task Enhancer (inline — Auggie-style)
# ═══════════════════════════════════════════════════════════════════

TASK_ENHANCE_PROMPT = """You are a prompt enhancer for AI coding agents. Transform a vague task request into a clear, actionable prompt.

RULES:
- Add relevant file references and context from the workspace
- Structure the task into clear steps
- Include relevant coding conventions and patterns
- Ask clarifying questions if the task is ambiguous
- Keep it concise — 3-5 sentences
- Output ONLY the enhanced task prompt, no preamble"""


def enhance_task(seed, config, workspace_context=""):
    """Inline task refinement — like Auggie's Ctrl+P."""
    context_block = f"\n\n## Workspace context\n{workspace_context}" if workspace_context else ""
    prompt = f"""{TASK_ENHANCE_PROMPT}{context_block}

## Raw task request
{seed}

## Output
Output ONLY the enhanced task prompt."""

    return call_llm(prompt, config, temperature=0.5)


# ═══════════════════════════════════════════════════════════════════
# Benchmark Engine
# ═══════════════════════════════════════════════════════════════════

RUBRIC_PROMPT = """Score this prompt on 7 dimensions (1-5 each, max 35):
1. Role Clarity, 2. Context Sufficiency, 3. Instruction Specificity,
4. Format Structure, 5. Example Quality, 6. Constraint Tightness, 7. Output Validation

Return ONLY JSON:
{"role_clarity":{"score":N,"reasoning":"1 sentence"},"context_sufficiency":{"score":N,"reasoning":"1 sentence"},"instruction_specificity":{"score":N,"reasoning":"1 sentence"},"format_structure":{"score":N,"reasoning":"1 sentence"},"example_quality":{"score":N,"reasoning":"1 sentence"},"constraint_tightness":{"score":N,"reasoning":"1 sentence"},"output_validation":{"score":N,"reasoning":"1 sentence"},"total":N,"verdict":"production-ready|working-draft|needs-revision|rewrite","summary":"1-2 sentence assessment"}

Prompt to score:
---PROMPT_START---
__PROMPT_TEXT__
---PROMPT_END---"""


def benchmark_score(prompt_text, config, judge_via=None, judge_model=None):
    """Score a prompt with the 7-dimension rubric.

    Blind judging: pass judge_via=<agent> to route the rubric prompt through a
    different agent CLI than the one used to generate the prompt. judge_model
    overrides the API model name (ignored when judge_via is set).
    """
    judge_prompt = RUBRIC_PROMPT.replace("__PROMPT_TEXT__", prompt_text)
    if judge_via:
        from . import agents as agent_mod
        result = agent_mod.run_via_agent(judge_prompt, judge_via)
    else:
        result = call_llm(judge_prompt, config, model=judge_model, temperature=0.3)
    cleaned = result.strip()
    # Judges wrap output in fences and prose in every shape imaginable —
    # extract the outermost JSON object rather than parsing fence syntax.
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start:end + 1]
    elif cleaned.endswith("```"):
        end = cleaned.rfind("}")
        if end != -1:
            cleaned = cleaned[:end + 1]
    try:
        scores = json.loads(cleaned)
    except json.JSONDecodeError:
        raise LLMError(f"Judge returned unparseable output (expected JSON rubric): {result.strip()[:200]}")
    if not isinstance(scores, dict):
        raise LLMError(f"Judge returned {type(scores).__name__} instead of a rubric object: {result.strip()[:200]}")
    return scores


# ═══════════════════════════════════════════════════════════════════
# CLI Commands
# ═══════════════════════════════════════════════════════════════════

def cmd_persona(args):
    """pe persona — generate 7-section system prompt."""
    via = getattr(args, 'via', None)
    seed = _get_seed(args)
    if not seed:
        die("Provide a seed prompt. Usage: pe persona 'a senior Rust developer...'")

    from . import view

    profile = getattr(args, 'profile', None)
    project = getattr(args, 'project', str(Path.cwd()))
    workspace = collect_context(project) if not getattr(args, 'no_context', False) else ""

    t0 = time.time()
    if via:
        # Delegate to existing agent — no API key needed
        from . import agents
        with view.Spinner(f"Enhancing via {via}"):
            enhanced = agents.enhance(seed, via_agent=via, workspace_context=workspace)
    else:
        config = load_config()
        if not config["api_key"]:
            die("LLM_API_KEY not set. Run 'pe init' to configure, or use --via <agent>.")
        concise = getattr(args, 'concise', False)
        with view.Spinner(f"Enhancing with {config['model']}"):
            enhanced = persona(seed, config, workspace, profile, concise)
    duration_ms = int((time.time() - t0) * 1000)

    # Save and copy BEFORE the interactive viewer — the viewer blocks on a
    # keypress, and a closed terminal there must not lose the enhancement.
    if not getattr(args, 'no_store', False):
        store_init()
        store_save(seed, enhanced, generator=(via or "api"), project=project,
                   profile=profile, duration_ms=duration_ms)
        if not getattr(args, 'json', False) and not getattr(args, 'raw', False):
            view.log_progress("Saved to store")

    if getattr(args, 'copy', False):
        if copy_to_clipboard(enhanced):
            print("[Copied to clipboard]", file=sys.stderr)
        else:
            print("[Clipboard unavailable — install xclip/wl-clipboard on Linux]", file=sys.stderr)

    # Output: rich viewer or raw
    if getattr(args, 'json', False):
        print(json.dumps({"status": "ok", "seed": seed[:200], "enhanced": enhanced, "via": via, "duration_ms": duration_ms}, ensure_ascii=False))
    elif getattr(args, 'raw', False) or not sys.stdout.isatty():
        print(enhanced)
    else:
        view.render_prompt(enhanced, agent=via, duration_ms=duration_ms)


def cmd_enhance_task(args):
    """pe enhance-task — inline task refinement."""
    via = getattr(args, 'via', None)
    seed = _get_seed(args)
    if not seed:
        die("Provide a task. Usage: pe enhance-task 'fix the login bug'")

    from . import view

    project = getattr(args, 'project', str(Path.cwd()))
    workspace = collect_context(project) if not getattr(args, 'no_context', False) else ""

    t0 = time.time()
    if via:
        from . import agents
        with view.Spinner(f"Enhancing via {via}"):
            enhanced = agents.enhance(seed, via_agent=via, workspace_context=workspace, task_mode=True)
    else:
        config = load_config()
        if not config["api_key"]:
            die("LLM_API_KEY not set. Run 'pe init' to configure, or use --via <agent>.")
        with view.Spinner(f"Enhancing task with {config['model']}"):
            enhanced = enhance_task(seed, config, workspace)
    duration_ms = int((time.time() - t0) * 1000)

    # Save and copy before the blocking interactive viewer (see cmd_persona).
    if not getattr(args, 'no_store', False):
        store_init()
        store_save(seed, enhanced, generator=(via or "api"), project=project, duration_ms=duration_ms)

    if getattr(args, 'copy', False):
        if copy_to_clipboard(enhanced):
            print("[Copied to clipboard]", file=sys.stderr)

    # Output
    if getattr(args, 'json', False):
        print(json.dumps({"status": "ok", "seed": seed[:200], "enhanced": enhanced, "via": via, "duration_ms": duration_ms}, ensure_ascii=False))
    elif getattr(args, 'raw', False) or not sys.stdout.isatty():
        print(enhanced)
    else:
        view.render_prompt(enhanced, agent=via, duration_ms=duration_ms)


def cmd_install(args):
    """pe install — safe install with backup and diff."""
    via = getattr(args, 'via', None)
    seed = _get_seed(args)
    if not seed:
        die("Provide a seed. Usage: pe install 'a security reviewer' --agent claude")

    profile = getattr(args, 'profile', None)
    project = getattr(args, 'project', str(Path.cwd()))
    workspace = collect_context(project) if not getattr(args, 'no_context', False) else ""

    from . import view
    t0 = time.time()
    if via:
        from . import agents as agent_mod
        with view.Spinner(f"Enhancing via {via}"):
            enhanced = agent_mod.enhance(seed, via_agent=via, workspace_context=workspace)
    else:
        config = load_config()
        if not config["api_key"]:
            die("LLM_API_KEY not set. Run 'pe init' to configure, or use --via <agent>.")
        with view.Spinner(f"Enhancing with {config['model']}"):
            enhanced = persona(seed, config, workspace, profile)
    duration_ms = int((time.time() - t0) * 1000)

    if getattr(args, 'json', False):
        print(json.dumps({"status": "ok", "seed": seed[:200], "enhanced": enhanced, "agent": args.agent, "duration_ms": duration_ms}, ensure_ascii=False))
        if not getattr(args, 'no_store', False) and not getattr(args, 'dry_run', False):
            store_init()
            store_save(seed, enhanced, args.agent, project, profile, duration_ms=duration_ms, generator=(via or "api"))
        return

    agents = list(AGENT_CONFIGS.keys()) if args.agent == "all" else [args.agent]
    for agent in agents:
        if agent == "aider":
            persona_file = Path(project) / ".aider-persona.md"
            if not getattr(args, 'dry_run', False):
                persona_file.write_text(enhanced)
            print(f"aider --system-prompt \"$(cat {persona_file})\"")
            continue

        cfg = AGENT_CONFIGS.get(agent, {})
        target = Path(project) / cfg["path"]

        # Dry run: show everything
        if getattr(args, 'dry_run', False):
            print(f"Target: {target}")
            print(f"  Exists: {'yes' if target.exists() else 'no (will create)'}")
            print(f"  Parent dir: {'exists' if target.parent.exists() else 'would create'}")
            print(f"  Content ({len(enhanced)} chars):\n---\n{enhanced[:500]}...\n---")
            continue

        # Force overwrite (no backup)
        if getattr(args, 'force', False):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(enhanced + "\n")
            print(f"{term.status_icon('ok')} {target} ({len(enhanced)} chars) — {cfg['desc']}")
            continue

        # Safe write: backup + overwrite. Never clobber an earlier backup —
        # the first .bak holds the user's original, pre-pe content.
        if target.exists():
            backup = target.with_suffix(target.suffix + ".bak")
            if backup.exists():
                backup = target.with_suffix(
                    target.suffix + f".{time.strftime('%Y%m%d-%H%M%S')}.bak")
            shutil.copy2(target, backup)
            print(f"{term.status_icon('skip')} Backed up to {backup}", file=sys.stderr)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(enhanced + "\n")
        print(f"{term.status_icon('ok')} {target} ({len(enhanced)} chars) — {cfg['desc']}")

    if not getattr(args, 'no_store', False) and not getattr(args, 'dry_run', False):
        store_init()
        store_save(seed, enhanced, args.agent, project, profile, duration_ms=duration_ms, generator=(via or "api"))


def cmd_benchmark(args):
    config = load_config()
    via = getattr(args, 'via', None)
    judge_via = getattr(args, 'judge_via', None)
    judge_model = getattr(args, 'judge_model', None)
    # API key only required when we still need it: --enhance uses the API for
    # generation unless --via delegates it; scoring uses the API only if no
    # judge_via override.
    needs_api = (bool(args.enhance) and not via) or not judge_via
    if needs_api and not config["api_key"]:
        die("LLM_API_KEY not set (pass --via/--judge-via to run without one, or run 'pe init')")

    from . import view

    def _score(text, label):
        with view.Spinner(f"Scoring {label}"):
            return benchmark_score(text, config, judge_via=judge_via, judge_model=judge_model)

    if args.enhance:
        seed = args.enhance
        project = getattr(args, 'project', str(Path.cwd()))
        workspace = collect_context(project) if not getattr(args, 'no_context', False) else ""
        t0 = time.time()
        if via:
            from . import agents as agent_mod
            with view.Spinner(f"Enhancing via {via}"):
                enhanced = agent_mod.enhance(seed, via_agent=via, workspace_context=workspace)
        else:
            with view.Spinner(f"Enhancing with {config['model']}"):
                enhanced = persona(seed, config, workspace)
        duration_ms = int((time.time() - t0) * 1000)
        before_scores = _score(seed, "BEFORE (raw seed)")
        after_scores = _score(enhanced, "AFTER (enhanced)")
        store_init()
        store_save(
            seed, enhanced,
            benchmark={
                "before": before_scores,
                "after": after_scores,
                "judge": {"via": judge_via, "model": judge_model} if (judge_via or judge_model) else None,
            },
            duration_ms=duration_ms,
            project=project,
            generator=(via or "api"),
        )
    else:
        def _read_prompt_arg(value, flag):
            """--before/--after take a file path; inline text still works,
            but a single pathless token like 'raw.tx' or 'prompts/raw.txt'
            is almost certainly a mistyped filename — die instead of
            scoring the literal string. Anything with whitespace is prose.
            """
            if not value:
                return ""
            path = Path(value).expanduser()
            if path.exists():
                return path.read_text()
            looks_like_path = (len(value.split()) == 1
                               and ("/" in value or "." in Path(value).name))
            if looks_like_path:
                die(f"{flag}: file not found: {value}")
            return value

        before_text = _read_prompt_arg(args.before, "--before")
        after_text = _read_prompt_arg(args.after, "--after")
        if not before_text and not after_text:
            die("Provide --before/--after or use --enhance")
        before_scores = _score(before_text, "BEFORE") if before_text else None
        after_scores = _score(after_text, "AFTER") if after_text else None

    if getattr(args, 'json', False):
        out = {}
        if before_scores: out["before"] = before_scores
        if after_scores: out["after"] = after_scores
        if judge_via or judge_model:
            out["judge"] = {"via": judge_via, "model": judge_model}
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return

    render_benchmark_report(before_scores, after_scores,
                            judge_via=judge_via, judge_model=judge_model,
                            generated=bool(args.enhance))


VERDICT_COLORS = {
    "production-ready": "green",
    "working-draft": "yellow",
    "needs-revision": "yellow",
    "rewrite": "red",
}

BENCH_DIMS = [
    ("role_clarity", "Role Clarity"), ("context_sufficiency", "Context Sufficiency"),
    ("instruction_specificity", "Instruction Specificity"), ("format_structure", "Format Structure"),
    ("example_quality", "Example Quality"), ("constraint_tightness", "Constraint Tightness"),
    ("output_validation", "Output Validation"),
]


def _as_number(value):
    """Coerce a judge-supplied score to a number, or None. Judges emit ints,
    floats, numeric strings, and garbage — never trust the shape."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value) if "." in value else int(value)
        except ValueError:
            return None
    return None


def _dim_score(scores, key):
    """Extract a dimension score, tolerating both {'score': N} and bare N."""
    if not scores:
        return None
    value = scores.get(key)
    if isinstance(value, dict):
        value = value.get("score")
    return _as_number(value)


def render_benchmark_report(before_scores, after_scores, judge_via=None,
                            judge_model=None, generated=False):
    """Human-readable benchmark report: totals with meter bars, verdict
    badges, and a per-dimension BEFORE/AFTER table."""
    width = term.terminal_width()
    use_ascii = os.environ.get("TERM") == "dumb"

    def verdict_badge(scores):
        verdict = str(scores.get("verdict", "?"))
        return term.colorize(verdict, VERDICT_COLORS.get(verdict, "white"), bold=True)

    def total_line(tag, scores):
        total = _as_number(scores.get("total"))
        bar = term.score_bar(total, max_value=35, width=14, use_ascii=use_ascii)
        shown = f"{total:g}/35" if total is not None else "?/35"
        return f"  {tag:<8} {shown:>6}  {bar}  {verdict_badge(scores)}"

    print()
    for line in term.header("pe benchmark — 7-dimension rubric", f"v{VERSION}", width):
        print(line)
    if judge_via or judge_model:
        judge_label = judge_via or (judge_model and f"model={judge_model}") or "default"
        gen_label = "API" if generated else "input"
        print(term.colorize(f"  judge: {judge_label}   generator: {gen_label}", "dim"))
    print()
    if before_scores:
        print(total_line("BEFORE", before_scores))
    if after_scores:
        print(total_line("AFTER", after_scores))
    b_total = _as_number(before_scores.get("total")) if before_scores else None
    a_total = _as_number(after_scores.get("total")) if after_scores else None
    if b_total is not None and a_total is not None:
        delta = a_total - b_total
        pct = (delta / max(b_total, 1)) * 100
        arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
        color = "green" if delta > 0 else ("red" if delta < 0 else "dim")
        print(f"  {'DELTA':<8} {term.colorize(f'{arrow}{abs(delta):g} points ({pct:+.0f}%)', color, bold=True)}")
    print()
    bar_w = 5
    head = f"  {'Dimension':<25} {'BEFORE':<{bar_w + 3}} {'AFTER':<{bar_w + 3}} {'Δ':>4}"
    print(term.colorize(head, "white", bold=True))
    print(f"  {term.rule(min(width - 4, 50), use_ascii)}")
    for key, label in BENCH_DIMS:
        b_s = _dim_score(before_scores, key)
        a_s = _dim_score(after_scores, key)
        b_cell = f"{term.score_bar(b_s, 5, bar_w, use_ascii)} {f'{b_s:g}' if b_s is not None else '—'}"
        a_cell = f"{term.score_bar(a_s, 5, bar_w, use_ascii)} {f'{a_s:g}' if a_s is not None else '—'}"
        if b_s is not None and a_s is not None:
            d = a_s - b_s
            d_str = term.colorize(f"+{d:g}" if d > 0 else f"{d:g}",
                                  "green" if d > 0 else ("red" if d < 0 else "dim"))
        else:
            d_str = term.colorize("—", "dim")
        print(f"  {term.pad(label, 25)} {term.pad(b_cell, bar_w + 3)} {term.pad(a_cell, bar_w + 3)} {term.pad(d_str, 4, align='right')}")
    # Judge's one-line assessment, when present.
    summary = (after_scores or before_scores or {}).get("summary")
    if summary:
        print()
        print(term.colorize(f"  {summary}", "dim"))
    print()
    print(term.rule(width))


def cmd_store(args):
    action = args.store_action or "list"
    if action == "list":
        records = store_read()
        records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        total_all = len(records)
        limit = max(1, getattr(args, 'limit', 20) or 20)
        records = records[:limit]
        if getattr(args, 'json', False):
            print(json.dumps(records, indent=2, ensure_ascii=False))
            return
        width = term.terminal_width()
        print()
        for line in term.header("pe store — recent enhancements", f"v{VERSION}", width):
            print(line)
        if not records:
            print(term.colorize("  No records yet. Run 'pe persona' or 'pe enhance-task' to get started.", "dim"))
            print(term.rule(width))
            return
        seed_w = max(20, width - 14 - 10 - 10 - 8 - 8)
        head = f"  {'ID':<13} {'When':<9} {'Via':<9} {'Score':<7} Seed"
        print(term.colorize(head, "white", bold=True))
        print(f"  {term.rule(width - 4)}")
        for r in records:
            rid = term.colorize(f"{(r.get('id') or '—'):<13}", "cyan")
            when = term.colorize(f"{term.relative_time(r.get('timestamp', '')):<9}", "dim")
            gen = f"{(r.get('generator') or r.get('agent') or 'api'):<9}"
            bm = r.get("benchmark") or {}
            after_total = (bm.get("after") or {}).get("total")
            score = f"{after_total}/35" if isinstance(after_total, int) else "—"
            score_col = "green" if isinstance(after_total, int) and after_total >= 28 else "white"
            seed = term.truncate((r.get("seed") or "").replace("\n", " "), seed_w)
            print(f"  {rid} {when} {gen} {term.colorize(f'{score:<7}', score_col)} {seed}")
        print(term.rule(width))
        print(term.footer([f"showing {len(records)} of {total_all}",
                           "pe store show <id>", "pe store stats"]))
    elif action == "stats":
        records = store_read()
        width = term.terminal_width()
        print()
        for line in term.header("pe store — analytics", f"v{VERSION}", width):
            print(line)
        if not records:
            print(term.colorize("  No records yet.", "dim"))
            print(term.rule(width))
            return
        total = len(records)
        agents = {}
        for r in records:
            a = r.get("generator") or r.get("agent") or "api"
            agents[a] = agents.get(a, 0) + 1
        total_chars = sum(r.get("enhanced_length", 0) for r in records)
        with_bench = sum(1 for r in records if r.get("benchmark"))
        durations = [r["duration_ms"] for r in records
                     if isinstance(r.get("duration_ms"), (int, float)) and r["duration_ms"] > 0]
        first_ts = min((r.get("timestamp", "") for r in records if r.get("timestamp")), default="")
        rows = [
            ("Total enhancements", f"{total}"),
            ("With benchmarks", f"{with_bench}"),
            ("Chars stored", f"{total_chars:,}"),
        ]
        if durations:
            rows.append(("Avg duration", f"{sum(durations) / len(durations) / 1000:.1f}s"))
        if first_ts:
            rows.append(("First record", term.relative_time(first_ts)))
        for label, value in rows:
            print(f"  {term.colorize(term.pad(label, 20), 'dim')} {term.colorize(value, 'white', bold=True)}")
        print()
        print(term.colorize("  By generator", "white", bold=True))
        print(term.bar_chart(sorted(agents.items(), key=lambda x: -x[1]),
                             max_width=min(30, width - 30), value_fmt="{value}"))
        print(term.rule(width))
    elif action == "search":
        query = args.query.lower()
        records = store_read()
        matches = [r for r in records if query in (r.get("seed", "") + r.get("enhanced", "")).lower()]
        if getattr(args, 'json', False):
            print(json.dumps(matches, indent=2, ensure_ascii=False))
            return
        width = term.terminal_width()
        print()
        for line in term.header(f"pe store — search '{args.query}'", f"{len(matches)} match(es)", width):
            print(line)
        if not matches:
            print(term.colorize("  No matches.", "dim"))
            print(term.rule(width))
            return
        for r in matches[:10]:
            rid = term.colorize(r.get("id", "—"), "cyan", bold=True)
            when = term.colorize(term.relative_time(r.get("timestamp", "")), "dim")
            gen = term.colorize(r.get("generator") or r.get("agent") or "api", "violet")
            print(f"\n  {rid}  {when}  {gen}")
            seed = (r.get("seed") or "").replace("\n", " ")
            print(f"    {term.truncate(seed, width - 6)}")
        if len(matches) > 10:
            print(term.colorize(f"\n  … and {len(matches) - 10} more (use --json for all)", "dim"))
        print()
        print(term.rule(width))
    elif action == "export":
        records = store_read()
        if getattr(args, 'format', 'json') == "csv":
            import csv, io
            output = io.StringIO()
            if records:
                # Union of keys across all records — schemas evolved over
                # versions, so a single record's keys aren't enough.
                fieldnames = []
                for r in records:
                    for k in r:
                        if k not in fieldnames:
                            fieldnames.append(k)
                w = csv.DictWriter(output, fieldnames=fieldnames)
                w.writeheader()
                for r in records:
                    w.writerow({k: (json.dumps(v, ensure_ascii=False)
                                    if isinstance(v, (dict, list)) else v)
                                for k, v in r.items()})
            print(output.getvalue())
        else:
            print(json.dumps(records, indent=2, ensure_ascii=False))
    elif action == "show":
        records = store_read()
        for r in records:
            if r.get("id") == args.id:
                print(json.dumps(r, indent=2, ensure_ascii=False))
                return
        die(f"Record not found: {args.id}")
    elif action == "delete":
        if store_delete(args.id):
            print(f"{term.status_icon('ok')} Deleted {args.id}")
        else:
            die(f"Record not found: {args.id}")
    elif action == "clear":
        if store_clear():
            print(f"{term.status_icon('ok')} Store cleared")
    else:
        die(f"Unknown store action: {action}")


def cmd_doctor(args):
    """pe doctor — health check.

    Checks are grouped and tiered: critical failures (broken Python, dead
    LLM endpoint, no usable backend at all) exit 1; missing optional agent
    CLIs and absent workspace configs are informational.
    """
    config = load_config()
    sections = []       # (title, [(state, name, detail), ...])
    critical_fail = []

    # ── Environment ──
    env_checks = []
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 12)
    env_checks.append(("ok" if py_ok else "fail", f"Python {py_ver}", ">= 3.12 required"))
    if not py_ok:
        critical_fail.append("Python version")

    env_file = Path.home() / ".prompt-enhancer.env"
    env_checks.append(("ok" if env_file.exists() else "skip", "Config file",
                       str(env_file) if env_file.exists() else "not created — run 'pe init'"))

    api_set = bool(config["api_key"])
    env_checks.append(("ok" if api_set else "skip", "API key",
                       f"LLM_API_KEY set (model: {config['model']})" if api_set
                       else "not set — run 'pe init' or use --via <agent>"))

    if api_set:
        try:
            url = _endpoint(config['base_url'], "models")
            req = urllib.request.Request(url)
            req.add_header("Authorization", f"Bearer {config['api_key']}")
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
                models = len(data.get("data", [])) if isinstance(data, dict) else "ok"
            env_checks.append(("ok", "LLM connectivity", f"{models} models at {config['base_url']}"))
        except urllib.error.HTTPError as e:
            if e.code in (404, 405):
                # Provider has no /models route — not evidence the chat
                # endpoint is broken, so informational only.
                env_checks.append(("skip", "LLM connectivity",
                                   f"no /models route at {config['base_url']} (HTTP {e.code}) — can't verify"))
            else:
                env_checks.append(("fail", "LLM connectivity", f"HTTP {e.code} from {config['base_url']}"))
                critical_fail.append("LLM connectivity")
        except Exception as e:
            env_checks.append(("fail", "LLM connectivity", str(e)[:60]))
            critical_fail.append("LLM connectivity")
    sections.append(("Environment", env_checks))

    # ── Store ──
    store_exists = STORE_FILE.exists()
    n_records = len(store_read()) if store_exists else 0
    sections.append(("Store", [
        ("ok" if store_exists else "skip", "History",
         f"{STORE_FILE} ({n_records} records)" if store_exists else "no records yet"),
    ]))

    # ── Workspace configs (informational) ──
    ws_checks = []
    for name, cfg in AGENT_CONFIGS.items():
        if cfg["path"]:
            target = Path.cwd() / cfg["path"]
            ws_checks.append(("ok" if target.exists() else "skip", name,
                              cfg["path"] if target.exists() else "not found in CWD"))
    sections.append(("Workspace configs (current dir)", ws_checks))

    # ── Agent CLIs for --via (informational) ──
    from . import agents as agent_mod
    via_checks = []
    any_agent = False
    for agent, binary, status in agent_mod.get_available_agents():
        ready = status == "ready"
        any_agent = any_agent or ready
        via_checks.append(("ok" if ready else "skip", agent, binary or "not installed"))
    sections.append(("Agent CLIs (--via)", via_checks))

    # No API key AND no agent CLI → the tool can't enhance anything.
    if not api_set and not any_agent:
        critical_fail.append("no usable backend (no API key, no agent CLI)")

    # ── Print ──
    width = term.terminal_width()
    print()
    for line in term.header("pe doctor — health check", f"v{VERSION}", width):
        print(line)
    for title, checks in sections:
        print(f"\n  {term.colorize(title, 'white', bold=True)}")
        for state, name, detail in checks:
            print(f"    {term.status_icon(state)} {term.pad(name, 18)} {term.colorize(detail, 'dim')}")
    print()
    print(term.rule(width))
    if critical_fail:
        print(f"  Overall: {term.status_icon('fail')} "
              f"{term.colorize('Issues: ' + ', '.join(critical_fail), 'red', bold=True)}")
        sys.exit(1)
    print(f"  Overall: {term.status_icon('ok')} {term.colorize('Healthy', 'green', bold=True)}")


def cmd_init(args):
    """pe init — interactive setup: write ~/.prompt-enhancer.env safely."""
    env_file = Path.home() / ".prompt-enhancer.env"
    if not sys.stdin.isatty():
        die(f"pe init is interactive. To configure non-interactively, write {env_file} "
            "with LLM_API_KEY, LLM_BASE_URL, and LLM_MODEL lines.")

    width = term.terminal_width()
    print()
    for line in term.header("pe init — configuration", f"v{VERSION}", width):
        print(line)

    existing = {}
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, val = line.partition("=")
                existing[key.strip()] = val.strip().strip('"').strip("'")
        print(term.colorize(f"  Existing config found at {env_file} — press Enter to keep current values.", "dim"))
    print()

    def ask(label, default, secret=False):
        shown = ("*" * 8 + default[-4:] if default and secret else default) or "none"
        prompt_str = f"  {label} [{shown}]: "
        if secret:
            import getpass
            answer = getpass.getpass(prompt_str)
        else:
            answer = input(prompt_str)
        return answer.strip() or default

    base_url = ask("LLM base URL", existing.get("LLM_BASE_URL", "https://api.deepseek.com"))
    model = ask("Model", existing.get("LLM_MODEL", "deepseek-chat"))
    api_key = ask("API key", existing.get("LLM_API_KEY", ""), secret=True)

    if not api_key:
        print(term.colorize("\n  No API key given — you can still use 'pe persona --via claude' etc.", "yellow"))

    if env_file.exists():
        backup = env_file.with_name(env_file.name + ".bak")
        shutil.copy2(env_file, backup)
        try:
            # The original may predate pe init with umask-default permissions;
            # the backup still holds the API key, so lock it down too.
            backup.chmod(0o600)
        except OSError:
            pass
        print(term.colorize(f"\n  Backed up existing config to {backup}", "dim"))

    lines = [
        "# prompt-enhancer configuration — any OpenAI-compatible endpoint works",
        f"LLM_BASE_URL={base_url}",
        f"LLM_MODEL={model}",
    ]
    if api_key:
        lines.append(f"LLM_API_KEY={api_key}")
    # Owner-only from the first byte, even when a permissive file already
    # exists: tighten the mode BEFORE the key is written (os.open's mode
    # only applies at creation), so no instant leaves the key world-readable.
    if env_file.exists():
        try:
            env_file.chmod(0o600)
        except OSError:
            pass
    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\n  {term.status_icon('ok')} Wrote {env_file} (permissions 600)")

    # Connectivity check with the new values.
    if api_key:
        try:
            req = urllib.request.Request(_endpoint(base_url, "models"))
            req.add_header("Authorization", f"Bearer {api_key}")
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
            n = len(data.get("data", [])) if isinstance(data, dict) else "?"
            print(f"  {term.status_icon('ok')} Connectivity OK — {n} models available")
        except Exception as e:
            print(f"  {term.status_icon('fail')} Connectivity check failed: {str(e)[:80]}")
            print(term.colorize("    Config was saved anyway — fix the values and re-run 'pe init'.", "dim"))
    print()
    print(term.rule(width))
    print(term.footer(["try: pe persona \"a senior Rust developer\"", "pe doctor"]))


def cmd_lint(args):
    """pe lint — static analysis of a system prompt (no LLM)."""
    from . import lint as lint_mod
    # Read from --file, positional path, stdin ('-'), or assume positional is inline text
    target = getattr(args, 'target', None)
    if getattr(args, 'file', None):
        path = Path(args.file).expanduser()
        if not path.exists():
            die(f"File not found: {path}")
        text = path.read_text()
    elif target == "-":
        text = sys.stdin.read()
    elif target and Path(target).expanduser().exists():
        text = Path(target).expanduser().read_text()
    elif target:
        text = target
    else:
        die("Provide a file path, inline text, or '-' for stdin")

    findings = lint_mod.lint(text)
    score_value = lint_mod.score(findings)

    if getattr(args, 'json', False):
        print(json.dumps({"score": score_value, "findings": findings}, indent=2, ensure_ascii=False))
    else:
        use_color = sys.stdout.isatty() and not getattr(args, 'no_color', False)
        print(lint_mod.format_report(findings, score_value, color=use_color))

    # Exit non-zero if any error-level finding so CI can gate on it
    if any(f["severity"] == "error" for f in findings):
        sys.exit(2)


# ═══════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════

def _get_seed(args):
    if getattr(args, 'file', None):
        path = Path(args.file).expanduser()
        if not path.exists():
            die(f"File not found: {path}")
        return path.read_text().strip()
    seed = args.seed
    if seed and seed == "-":
        return sys.stdin.read().strip()
    return seed


def die(msg):
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def copy_to_clipboard(text):
    """Copy text to system clipboard. Returns True on success."""
    import platform
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode(), check=True)
        elif system == "Linux":
            if shutil.which("wl-copy"):
                subprocess.run(["wl-copy"], input=text.encode(), check=True)
            elif shutil.which("xclip"):
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
            else:
                return False
        else:
            return False
        return True
    except Exception:
        return False


# ═══════════════════════════════════════════════════════════════════
# Main CLI
# ═══════════════════════════════════════════════════════════════════

EXAMPLES = """\
examples:
  pe init                                          interactive API setup
  pe persona "a senior Rust developer"             7-section system prompt
  pe enhance-task "fix the login bug" --copy       inline task refinement
  pe install "a security reviewer" --agent claude  write into CLAUDE.md (with backup)
  pe benchmark --enhance "a Go backend dev"        score before vs after
  pe lint enhanced.md                              static checks, no API key
  pe dashboard                                     live analytics TUI

GitHub: https://github.com/hongphuc5497/prompt-enhancer"""


def main():
    parser = argparse.ArgumentParser(
        prog="pe",
        description=f"pe — Prompt Enhancer v{VERSION}: rough ideas → production system prompts",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version",
                        version=f"prompt-enhancer {VERSION}")
    sub = parser.add_subparsers(dest="command")

    # persona (new name for enhance — 7-section system prompts)
    p_pers = sub.add_parser("persona", help="Generate a 7-section persistent system prompt",
                           aliases=["enhance"])  # backward compat
    p_pers.add_argument("seed", nargs="?", help="Rough persona idea (or '-' for stdin)")
    p_pers.add_argument("--file", "-f", help="Read seed from file")
    p_pers.add_argument("--profile", "-p", choices=PROFILES, help="Enhancement style")
    p_pers.add_argument("--project", default=str(Path.cwd()), help="Project for context discovery")
    p_pers.add_argument("--no-context", action="store_true", help="Skip workspace context")
    p_pers.add_argument("--concise", action="store_true", help="Shorter output (1-2 bullets/section)")
    p_pers.add_argument("--json", action="store_true", help="JSON output")
    p_pers.add_argument("--no-store", action="store_true", help="Skip saving to store")
    p_pers.add_argument("--via", choices=["claude", "codex", "auggie", "opencode"], help="Delegate to existing agent (no API key needed)")
    p_pers.add_argument("--copy", "-c", action="store_true", help="Copy enhanced output to clipboard")
    p_pers.add_argument("--raw", action="store_true", help="Raw text output (skip styled terminal UI)")

    # enhance-task (new — inline task refinement, Auggie-style)
    p_task = sub.add_parser("enhance-task", help="Inline task refinement (like Auggie Ctrl+P)")
    p_task.add_argument("seed", nargs="?", help="Task description (or '-' for stdin)")
    p_task.add_argument("--file", "-f", help="Read seed from file")
    p_task.add_argument("--project", default=str(Path.cwd()), help="Project for context")
    p_task.add_argument("--no-context", action="store_true")
    p_task.add_argument("--json", action="store_true")
    p_task.add_argument("--no-store", action="store_true")
    p_task.add_argument("--via", choices=["claude", "codex", "auggie", "opencode"], help="Delegate to existing agent")
    p_task.add_argument("--copy", "-c", action="store_true", help="Copy enhanced output to clipboard")

    # install (safe — with backup, --force, creates parent dirs)
    p_inst = sub.add_parser("install", help="Install enhanced persona into agent config")
    p_inst.add_argument("seed", nargs="?", help="Rough persona idea (or '-' for stdin)")
    p_inst.add_argument("--file", "-f", help="Read seed from file")
    p_inst.add_argument("--agent", "-a", required=True, choices=list(AGENT_CONFIGS.keys()) + ["all"], help="Target agent")
    p_inst.add_argument("--project", default=str(Path.cwd()), help="Project directory")
    p_inst.add_argument("--profile", "-p", choices=PROFILES)
    p_inst.add_argument("--no-context", action="store_true")
    p_inst.add_argument("--dry-run", action="store_true", help="Preview: no writes, no store")
    p_inst.add_argument("--force", action="store_true", help="Overwrite without backup")
    p_inst.add_argument("--json", action="store_true")
    p_inst.add_argument("--no-store", action="store_true")
    p_inst.add_argument("--via", choices=["claude", "codex", "auggie", "opencode"], help="Delegate to existing agent (no API key needed)")

    # benchmark
    p_bench = sub.add_parser("benchmark", help="Score prompts on 7-dimension rubric")
    p_bench.add_argument("--before", help="Path to raw/before prompt")
    p_bench.add_argument("--after", help="Path to enhanced/after prompt")
    p_bench.add_argument("--enhance", help="Enhance a seed and benchmark both")
    p_bench.add_argument("--project", default=str(Path.cwd()))
    p_bench.add_argument("--no-context", action="store_true")
    p_bench.add_argument("--json", action="store_true")
    p_bench.add_argument("--via", choices=["claude", "codex", "auggie", "opencode"], help="Delegate to existing agent (no API key needed)")
    p_bench.add_argument("--judge-via", choices=["claude", "codex", "auggie", "opencode"], dest="judge_via",
                         help="Blind judge: score via a different agent than the generator")
    p_bench.add_argument("--judge-model", dest="judge_model",
                         help="Blind judge: override API model name for the rubric call")

    # store
    p_store = sub.add_parser("store", help="Analytics store commands")
    p_store_sub = p_store.add_subparsers(dest="store_action")
    p_store_list = p_store_sub.add_parser("list")
    p_store_list.add_argument("--limit", type=int, default=20)
    p_store_list.add_argument("--json", action="store_true")
    p_store_sub.add_parser("stats")
    p_store_search = p_store_sub.add_parser("search")
    p_store_search.add_argument("query")
    p_store_search.add_argument("--json", action="store_true")
    p_store_show = p_store_sub.add_parser("show")
    p_store_show.add_argument("id")
    p_store_delete = p_store_sub.add_parser("delete", help="Delete a specific record")
    p_store_delete.add_argument("id")
    p_store_sub.add_parser("clear", help="Clear all stored data")
    p_store_export = p_store_sub.add_parser("export")
    p_store_export.add_argument("--format", choices=["json", "csv"], default="json")

    # doctor
    sub.add_parser("doctor", help="Health check (exits 1 on critical issues)")

    # init — interactive config setup
    sub.add_parser("init", help="Interactive setup: write ~/.prompt-enhancer.env")

    # lint — static analysis of a system prompt (no LLM)
    p_lint = sub.add_parser("lint", help="Static analysis of a system prompt (no API key needed)")
    p_lint.add_argument("target", nargs="?", help="Path to prompt file, inline text, or '-' for stdin")
    p_lint.add_argument("--file", "-f", help="Read prompt from file")
    p_lint.add_argument("--json", action="store_true", help="Machine-readable output")
    p_lint.add_argument("--no-color", action="store_true", help="Disable ANSI colors")

    # dashboard
    p_dash = sub.add_parser("dashboard", help="Terminal dashboard with analytics")
    p_dash.add_argument("--agent", help="Filter by agent")
    p_dash.add_argument("--since", help="Filter: 24h, 7d, 2026-06-01, today")
    p_dash.add_argument("--json", action="store_true", help="Machine-readable output")
    p_dash.add_argument("--ascii", action="store_true", help="ASCII-only mode (no Unicode)")
    p_dash.add_argument("--show-prompts", action="store_true", help="Show seed text in recent table")
    p_dash.add_argument("--refresh", type=int, default=0, help="Auto-refresh every N seconds")
    p_dash.add_argument("--store", help="Custom store path")

    # version
    sub.add_parser("version", help="Show version")

    args = parser.parse_args()

    try:
        _dispatch(parser, args)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
    except (LLMError, RuntimeError) as e:
        # LLM failures and agent-CLI failures both surface here with a
        # user-facing message — no traceback.
        die(str(e))
    except BrokenPipeError:
        # e.g. `pe store list | head` — exit quietly like other CLI tools.
        try:
            sys.stdout.close()
        except Exception:
            pass
        sys.exit(0)


def _dispatch(parser, args):
    if args.command in ("persona", "enhance"):
        cmd_persona(args)
    elif args.command == "enhance-task":
        cmd_enhance_task(args)
    elif args.command == "install":
        cmd_install(args)
    elif args.command == "benchmark":
        cmd_benchmark(args)
    elif args.command == "store":
        cmd_store(args)
    elif args.command == "doctor":
        cmd_doctor(args)
    elif args.command == "init":
        cmd_init(args)
    elif args.command == "lint":
        cmd_lint(args)
    elif args.command == "dashboard":
        from . import dashboard
        dashboard.cmd_dashboard(
            store_path=getattr(args, 'store', None),
            agent=args.agent,
            since=args.since,
            json_out=args.json,
            ascii_mode=args.ascii,
            show_prompts=getattr(args, 'show_prompts', False),
            refresh=getattr(args, 'refresh', 0),
        )
    elif args.command == "version":
        print(f"prompt-enhancer {VERSION}")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
