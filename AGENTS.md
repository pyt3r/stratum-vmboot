# Stratum vmboot

Python packages share one uv workspace, one `uv.lock`, and two environments at this repo root. `.venv` is for tests and code. `.venv-ide` is that environment plus Jupyter. Imports come from editable installs: a `.pth` file in the environment points at the package source. Do not set `PYTHONPATH`. `make build` writes distribution artifacts and is not on the import path.

The lab that installs this package is the sibling checkout `../stratum-platform`. That repo depends on `vmboot` as an editable path source, and `vm/inventory.toml` there points the lab build at `../stratum-vmboot/vmboot-package`.

## Commands

From the repo root:

- `make sync` creates or updates `.venv` (`uv sync --all-packages`) and `.venv-ide` (`UV_PROJECT_ENVIRONMENT=.venv-ide uv sync --all-packages --group ide`).
- `make test`, `make lint`, `make fmt`, `make build`.
- `PKG=vmboot-package` limits `test` to that member. `make build PKG=vmboot` builds it.

Use `.venv/bin/python` for code and tests. Notebooks use `.venv-ide/bin/python`. Add dependencies with `uv add` (and `--package vmboot` for the member). Add Jupyter-only tools with `uv add --group ide`. Do not `pip install` into either environment.

## Where things go

- This workspace member is the `vmboot-package/` directory, distribution name `vmboot`. Package-only dependencies go in that member. Shared third-party dependencies go in the root `[project].dependencies`. Then `make lock` and `make sync`.
- Unit tests live in `vmboot-package/tests`. Tests that only need a sample inventory read `vmboot-package/tests/fixtures/`. Setup-variation tests cover a plain VM, optional admin and registry, a custom prefix, secrets outside the repo, and two hosts on one platform. The fixture lab uses neutral names. A second inventory pins every setting. A guard fails if `src/vmboot` contains a lab VM name, tailnet, or the pinned `stratum/`, `stratum-platform`, or `stratum-vps` values. Package assets live in `vmboot-package/src/vmboot/assets/`. Lab-consistency tests that read the real `vm/` tree stay in `../stratum-platform/tests`.
- `python3 scripts/stage.py <package> <stamp>` copies that package to `build/stage/<package>`, rewrites the version to `<MAJOR>.<MINOR>.<stamp>`, and prints the version. People set MAJOR.MINOR in `pyproject.toml` with patch `0`. `docker.yml` and `release.yml` use this instead of a lab CLI. Local lab publishes stamp `<MAJOR>.<MINOR>.<stamp>.dev`. `scripts/download_parent.sh` and `scripts/build_boxes.sh` are the public box build steps, and the lab offline publish uses that same `box build` path.

A package that needs a conflicting dependency or its own interpreter stays out of this workspace.

## CI

`.github/workflows/ci.yml` syncs the workspace, runs ruff and pytest, and smoke-builds the Dockerfile. Actions are pinned to commit SHAs.

`.github/workflows/docker.yml` runs on every push to `master`. It publishes `ghcr.io/pyt3r/stratum-vmboot/vmboot` as the stamped version and `:latest`, which is the development build the lab pulls, and copies it to Docker Hub as `pyt3r/vmboot:main`.

`.github/workflows/release.yml` runs on every push to `master`, and on demand. On `master` it publishes `vmboot` to PyPI, the images as `MAJOR.MINOR.<UTC stamp>` plus Docker Hub `:latest`, `stratum/base` and `stratum/agent` as that same version to a GitHub release, and the Vagrant catalogs to GitHub Pages, including the mirrored `debian/trixie64` parent. A run from another branch builds and boot-tests everything and publishes nothing.

Every public publish needs the repository variable `PUBLIC_RELEASE` to be `true`. `ci/vm/inventory.toml` is the inventory for the public box builds.
