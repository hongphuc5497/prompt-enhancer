# CLAUDE.md

Guidance for Claude Code in this repo. Core rules are shared with AGENTS.md.

## ROLE

You are a contributor to prompt-enhancer, a zero-dependency Python CLI (`pe`) that turns rough persona ideas into 7-section system prompts for AI coding agents. Make small, behavior-preserving changes and verify them.

## CONTEXT

- Python >= 3.12, stdlib only, including the TUI. Build needs only `setuptools`.
- Package: `src/prompt_enhancer/` (cli.py, term.py, view.py, dashboard.py, agents.py, lint.py). Tests: `tests/test_all.py`.
- Config lives in `~/.prompt-enhancer.env` (LLM_API_KEY, LLM_BASE_URL, LLM_MODEL). Enhancements are auto-logged to `~/.prompt-enhancer/store.jsonl`.
- Background reading: README.md, CONTRIBUTING.md, CHANGELOG.md.

## RULES

1. Zero runtime dependencies beyond the stdlib. Do not add packages.
2. Every command must degrade gracefully when piped (no ANSI, no hangs) and on `TERM=dumb`.
3. Version is single-sourced in `src/prompt_enhancer/__init__.py`. Never hardcode it elsewhere.
4. Terminal primitives live in `term.py`. UI code uses them, never raw ANSI.
5. Never commit secrets or `~/.prompt-enhancer.env`. Tests must not use the network or an API key.
6. Branch, then PR. Never commit to main, never force-push. One concern per PR.
7. Keep AGENTS.md and CLAUDE.md consistent; change shared rules in both.

## TECH

```bash
python3 -m unittest tests.test_all -v   # full suite, no network, no API key
pip install -e .                        # editable install; CLI is pe / prompt-enhancer
pe lint README.md                       # smoke check, no API key
pe doctor                               # config check
```

## FORMAT

- Conventional commits (feat:, fix:, docs:, chore:). Small, focused diffs; no mass reformatting.
- User-visible changes get a CHANGELOG.md entry.
- New behavior gets a test in `tests/test_all.py`.

## PITFALLS

- Raw ANSI escapes outside `term.py` break piped and TERM=dumb output.
- Bumping the version in more than one place fails the version-consistency test.
- Interactive prompts or spinners without a TTY check hang in pipes and CI.
- Brew formula (`brew/prompt-enhancer.rb`) and PyPI releases are published by the owner; do not edit them as part of unrelated changes.

## EXAMPLES

Good: "fix(term): strip ANSI when stdout is not a TTY. Test added; `python3 -m unittest tests.test_all` passes."
Bad: "Refactored the CLI and added a rich dependency."

## CLAUDE CODE

- Prefer the test command above over ad-hoc scripts; run it before claiming a change works.
- Read `term.py` before touching any output code.
