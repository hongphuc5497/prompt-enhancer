# Contributing to Prompt Enhancer

Thanks for your interest! Here's how to get started.

## Development Setup

```bash
# Clone
git clone https://github.com/hongphuc5497/prompt-enhancer.git
cd prompt-enhancer

# Install in editable mode
python3 -m pip install --user -e .

# Configure your LLM API key (interactive)
pe init

# Verify
pe version
pe doctor
```

## Running Tests

```bash
# Full suite — stdlib unittest, zero dependencies, no network
python3 -m unittest tests.test_all -v

# Manual smoke checks
pe lint README.md            # no API key needed
pe store list                # check the store
```

## Project Structure

```
src/prompt_enhancer/   # The distributed package (what pip / brew install)
├── cli.py             # Unified CLI (persona, enhance-task, install, benchmark, store, dashboard, lint, doctor, init)
├── term.py            # Shared terminal primitives (ANSI, width math, charts, key input)
├── view.py            # Rich prompt viewer + spinner
├── dashboard.py       # Live analytics TUI
├── agents.py          # --via delegation to existing agent CLIs
├── lint.py            # Static prompt analysis (no API key)
└── __init__.py        # Package metadata + version (single source of truth)

tests/test_all.py      # Stdlib unittest suite
```

## Design Principles

- **Stdlib only**: Zero runtime dependencies beyond Python's stdlib — including the TUI; the build needs only `setuptools`.
- **Auto-store**: Every enhancement is logged automatically. No `--save` flag needed.
- **7-dimension rubric**: Benchmark scoring follows the SurePrompts Quality Rubric (Role Clarity, Context, Instructions, Format, Examples, Constraints, Validation).
- **Degrade gracefully**: Every command must work when piped (no ANSI, no hangs) and on `TERM=dumb`.

## Pull Request Guidelines

1. Keep changes small and focused — one concern per PR.
2. Run the test suite: `python3 -m unittest tests.test_all`
3. Test locally: `pe persona "test" --no-store` (or `--via claude` without an API key).
4. Update the CHANGELOG if your change is user-facing.

## Issues

- **Bugs**: Include the exact command, expected output, and actual output.
- **Features**: Describe the use case and why you need it.
- **Enhancement profiles**: Proposals for new `--profile` values are welcome — include example seed→enhanced pairs.

## License

MIT. See [LICENSE](LICENSE).
