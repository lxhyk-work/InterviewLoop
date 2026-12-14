# Repository Guidelines

## Project Structure

All commands run from the repository root.

- `app/main.py` starts the desktop assistant. `app/cli/` provides the terminal interface.
- `app/core/` coordinates sessions and events. `app/audio/` captures sound, and `app/asr/` transcribes it.
- `app/kb/` indexes interview materials. `app/llm/` builds prompts and calls the model.
- `app/web/server.py` defines FastAPI and WebSocket endpoints. Edit HTML, CSS, and JavaScript directly in `app/web/static/`.
- `scenarios/*.json` contains interview presets. `tests/` holds runnable scripts and sample documents.

## Local Development

Use Windows PowerShell with Python 3.10 or newer. No separate build step is required.

| Command | Purpose |
| --- | --- |
| `.\start.bat` | Create `.venv`, install dependencies on first run, and launch the desktop window. |
| `.\cli.bat --list-scenarios` | List available presets after initial setup. |
| `.\.venv\Scripts\python.exe -m app.main --web` | Open the interface in a browser. |
| `.\.venv\Scripts\python.exe -m app.selfcheck` | Check dependencies, audio devices, and indexed materials. |

## Coding Style

Use four spaces for Python, type hints on function signatures, `snake_case` for functions and variables, and `PascalCase` for classes. Follow the two-space indentation and `camelCase` names in `app.js`. No project-wide formatter or linter is configured.

## Testing

Tests use standalone Python scripts and plain assertions. Run `.\.venv\Scripts\python.exe tests\smoke.py` for core checks. Substitute `tests\server_smoke.py` for HTTP and WebSocket changes or `tests\pipeline_test.py` for session flows with a fake model.

Name new scripts `tests/<feature>_test.py` and call their `test_*` functions from `main()`. For prompt changes, run `tests\duel_test.py` and verify that each role sees only its own source materials. No numeric coverage threshold is configured.

## Commits and Pull Requests

Use short imperative subjects such as `Fix candidate material filtering`. In pull requests, describe the behavior change, link relevant issues, list tests run, and include redacted screenshots for UI changes.

## Security

Keep `config.json` and `data/` private. They can contain API keys, recordings, and résumés. Document new settings in `config.example.json` using placeholders.
