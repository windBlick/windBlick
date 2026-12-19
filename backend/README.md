# Backend API

FastAPI backend for the wind turbine visualization. Conventions: see [`AGENTS.md`](../AGENTS.md).

## Quick start

1. Install [uv](https://docs.astral.sh/uv/) once, then restart VS Code:

   ```bash
   winget install --id=astral-sh.uv -e                  # Windows
   curl -LsSf https://astral.sh/uv/install.sh | sh      # macOS / Linux
   ```

2. From the `backend/` folder:

   ```bash
   uv sync             # like `npm install`
   uv run fastapi dev  # like `npm run dev`
   ```

3. Open http://127.0.0.1:8000/docs

Visualization requests fetch terrain elevations from Geobasis NRW over HTTPS. The test suite uses local fixtures. [NRW DGM1 WCS](../docs/api-contract.md#nrw-dgm1-terrain-sampling)

## Blender rendering

Include `"visualization": "blender"` at the root of the multipart `parameters` JSON to request a 3D standstill. The Docker backend builds for `linux/amd64` and installs the pinned [Blender 5.3 Linux release](https://download.blender.org/release/Blender5.3/) and the [tevy Wind Turbine v2 LOD2 asset](https://tevy.dev/models/wind-turbine) under CC0 1.0. The Dockerfile verifies both downloads.

For native development, set `WINDBLICK_BLENDER` to the Blender 5.3 executable and `WINDBLICK_TURBINE_MODEL` to the pinned [LOD2 GLB](https://tevy.dev/models/wind-turbine/v2/lod2.glb). The API launches Blender headlessly when requested. See the [API contract](../docs/api-contract.md#blender-visualization) for time and raster limits.

## Commands

| Command | What it does |
|---|---|
| `uv sync` | Install dependencies (run again after pulling) |
| `uv run fastapi dev` | Start dev server with auto-reload |
| `uv run pytest` | Run tests |
| `uv run ruff check .` / `uv run ruff format .` | Lint / format |
| `uv add <pkg>` / `uv add --dev <pkg>` | Add a dependency (commit `uv.lock` too) |

## Testing & CI

Before pushing, run these from `backend/`:

```bash
uv run ruff format --check .   # check formatting
uv run ruff check .            # check linting
uv run pytest                  # run tests
```

Fix formatting problems automatically with `uv run ruff format .`
(and `uv run ruff check . --fix` for auto-fixable lint issues).

The CI workflow runs the same checks on every pull request.

## Structure

```text
src/wind_turbine_visualization/
├── main.py          # creates the app
└── api/routes/      # one file per endpoint group
```

Only `api/` imports FastAPI. Calculations go into plain Python modules.

## Problems?

- `uv` not found: restart VS Code completely.
- Run all commands from `backend/`.
- Import errors in VS Code: *Python: Select Interpreter* → `backend/.venv`.
