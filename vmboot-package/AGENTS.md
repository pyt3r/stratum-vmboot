# vmboot-package

Distribution name `vmboot`. The directory is `vmboot-package/`. Import name `vmboot`. Source lives in `src/vmboot/`. Package assets live in `src/vmboot/assets/`. Tests live in `tests/`.

This package is a member of the stratum-vmboot workspace. The workspace root owns the lockfile, `.venv`, and `.github/workflows/`. CI is `.github/workflows/ci.yml`. The development image is `.github/workflows/docker.yml`, and a stable release is `.github/workflows/release.yml`. The lab in `../stratum-platform` installs this directory from `../stratum-vmboot/vmboot-package`.

From this directory:

- `make test` runs pytest for this package.
- `make lint` runs ruff.
- `make build` writes an sdist and a wheel under the workspace `dist/` directory via `uv build`.

Add a dependency of this package with `uv add --package vmboot "name==x.y.z"` from the stratum-vmboot root, then `make sync` if the environment is not already current.
