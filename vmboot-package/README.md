# vmboot-package

Distribution name `vmboot-package`. Import name `vmboot`. The console script is `vmboot`.

The package boots and updates lab guests. On the machine that owns a VM it wraps Vagrant. Inside a guest it starts Docker Compose. The standard library is enough.

The guest image is `ghcr.io/pyt3r/stratum-vmboot/vmboot:latest`.

From the workspace root:

```bash
make test PKG=vmboot-package
make lint
```

Lab inventory, hostnames, and secret files live in the lab checkout. This package reads `vm/inventory.toml` from that tree and writes `profile.json` for Vagrant. `core_vm` and `registry_vm` are optional. `vmboot host render` writes every profile and assembles `build/guest/` from the package assets plus the lab's `vm/guest/` overlay. `vmboot host init` writes a one-VM starter inventory and refuses to overwrite. It does not ship a tailnet name or a registry URL.

Neutral defaults apply when the inventory omits them: prefix, box namespace, image namespace, and guest slug `vmboot`, work directory `/work/vmboot`, and compose project `vmboot`. A lab that needs today's names pins `title`, `box_namespace`, `image_namespace`, `[guest]`, `[tailscale]`, and `refresh = true` on the images that `host refresh` rebuilds.

`vmboot host tailscale-client <vm>` adds the guest tag to the tailnet policy and writes that guest's OAuth client secret. `--dry-run` prints the policy diff and stops.
