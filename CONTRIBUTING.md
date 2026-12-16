# Contributing

Thanks for helping. Small pull requests are easiest to review.

## Development setup

```bash
git clone https://github.com/nicoleyangcoding/readme-runs
cd readme-runs
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

Container tests run once with Docker and once with Podman. Each is skipped automatically when that engine isn't running.

## Guidelines

- No runtime dependencies beyond Python and Docker or Podman.
- Call `docker` and `podman` with argument lists, never through a shell.
- Keep the default output to one line per block.
