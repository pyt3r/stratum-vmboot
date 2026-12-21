# stratum-vmboot

Lab CLI repo for Stratum. Python packages share two virtual environments at the repo root: `.venv` for tests and code, and `.venv-ide` for notebooks.

The lab checkout is the sibling repo `../stratum-platform`. It installs `vmboot-package` from this tree and builds the lab `vmboot` image from `vmboot-package/`.

## Setup

Requires [uv](https://docs.astral.sh/uv/). From the repo root:

```bash
make sync
```

That creates `.venv` and installs every workspace package in editable mode, plus the shared `dev` tools (pytest, ruff). It also creates `.venv-ide`, which is that environment plus Jupyter. Cursor uses `.venv/bin/python` for code and tests. Notebooks use `.venv-ide`. Do not set `PYTHONPATH`.

Each environment imports workspace packages through an editable install. A `.pth` file in `site-packages` points at the package source, so `import vmboot` reads the source tree and edits show up on the next import. `make build` writes an sdist and wheel under `dist/` and is not how either environment imports the package.

## Everyday commands

```bash
make test                          # all packages
make test PKG=vmboot-package       # one package
make lint
make fmt
make build                         # sdist and wheel for every member
make build PKG=vmboot-package
```

Inside `vmboot-package/`, `make test`, `make lint`, and `make build` do the same job for that package.

## Layout

| Path | Role |
| --- | --- |
| `pyproject.toml` | Workspace root and shared dependencies |
| `uv.lock` | Locked resolution for the whole workspace |
| `.venv/` | Environment for tests and code (not committed) |
| `.venv-ide/` | `.venv` plus Jupyter, for notebooks (not committed) |
| `vmboot-package/` | Lab CLI. Distribution `vmboot-package`, import `vmboot`, command `vmboot` |
| `scripts/stage.sh` | Stamp a package version onto `build/stage/<package>` for release |
| `.github/workflows/` | CI, and release of the wheel to Azure Artifacts and `vmboot` to GHCR |

Add a library by giving it a `pyproject.toml` and listing it under `[tool.uv.workspace] members`. Put package-specific dependencies in that file. Put dependencies every package should have in the root `[project].dependencies`, then run `make lock` and `make sync`. List it in the release workflow's package matrix.

A package that needs a conflicting dependency or its own interpreter does not belong in this workspace.

## Release

People set MAJOR.MINOR in each package's `pyproject.toml` with patch `0`. `scripts/stage.sh` replaces that patch on a staged copy. GitHub Actions publishes that stamp on every push to `master`, after CI passes. The wheel goes to Azure Artifacts. The vmboot image is `ghcr.io/pyt3r/stratum-vmboot/vmboot` at that version and at `:latest`. The image installs the wheel that was just published.

`../stratum-platform` publishes the same wheel and image to the lab registry. The registry host and the desktop host both need this checkout beside the platform repo.
