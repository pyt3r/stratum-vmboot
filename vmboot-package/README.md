# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package is the host and guest side of the Stratum lab. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose and talks to Komodo. The standard library is enough. Nothing in this package is installed from Azure Artifacts.

The guest runs the published image `ghcr.io/pyt3r/stratum-platform/vmboot:<version>`. The version is the `version` in this directory's `pyproject.toml`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```
