# Contributing

```powershell
.venv\Scripts\python -m pip install -e ".[voice,mcp,dev]"
.venv\Scripts\python -m pytest -n 4
.venv\Scripts\ruff check .
```

- A bug fix comes with a test that fails without it.
- After a change to `control/`, run `python scripts/control_check.py` (and once with `--front`, away from the keyboard).
- After a change to `voice/`, run `python scripts/voice_check.py` and put its last line in the pull request.
- A new tool: read [docs/adding-a-tool.md](docs/adding-a-tool.md), and say in the pull request why each flag is set or not.
- Changes to `core/gate.py` or the checks in `skills/browse.py` need a test with the attack they stop.
- No keys, recordings of people or personal paths in the repository. CI scans for keys.
