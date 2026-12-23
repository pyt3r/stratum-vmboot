# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package boots and updates Stratum guests. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose. The standard library is enough.

The guest image is `ghcr.io/pyt3r/stratum-vmboot/vmboot:latest`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```

Lab inventory, hostnames, and secret files live in the private `stratum-platform` checkout. This package reads `vm/inventory.toml` from that tree and writes `profile.json` for Vagrant. `core_vm` and `registry_vm` are optional. `vmboot host render` writes every profile. `vmboot host init` writes a one-VM starter inventory and refuses to overwrite. It does not ship a tailnet name or a registry URL.
