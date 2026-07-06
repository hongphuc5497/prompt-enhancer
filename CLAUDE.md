# prompt-enhancer

Zero-dependency Python CLI (`pe`) that turns rough persona ideas into 7-section system prompts for AI coding agents. Stdlib only — including the TUI.

## Commands

```bash
python3 -m unittest tests.test_all -v   # full test suite (no network, no API key)
pip install -e .                        # editable install; CLI is `pe` / `prompt-enhancer`
```

## Conventions

- Zero runtime dependencies beyond the Python stdlib — do not add packages.
- Every command must degrade gracefully when piped (no ANSI, no hangs) and on `TERM=dumb`.
- Version is single-sourced in `src/prompt_enhancer/__init__.py`.
- Terminal primitives live in `term.py`; UI code must use them instead of raw ANSI.

## Skill routing

When the user's request matches an available skill, invoke it via the Skill tool. When in doubt, invoke the skill.

Key routing rules:
- Product ideas/brainstorming → invoke /office-hours
- Strategy/scope → invoke /plan-ceo-review
- Architecture → invoke /plan-eng-review
- Design system/plan review → invoke /design-consultation or /plan-design-review
- Full review pipeline → invoke /autoplan
- Bugs/errors → invoke /investigate
- QA/testing site behavior → invoke /qa or /qa-only
- Code review/diff check → invoke /review
- Visual polish → invoke /design-review
- Ship/deploy/PR → invoke /ship or /land-and-deploy
- Save progress → invoke /context-save
- Resume context → invoke /context-restore
