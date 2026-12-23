# vmboot

vmboot boots and updates a small lab of Vagrant VMs from one inventory file. On the machine that owns a VM it wraps Vagrant. Inside a guest it runs Docker Compose. It has no Python dependencies.

```bash
pip install vmboot
vmboot host init
```

You also need Vagrant, with `vagrant-qemu` on macOS or `vagrant-libvirt` on Linux, and a Tailscale account. The [project README](https://github.com/pyt3r/stratum-vmboot#quick-start) has the full steps.

The guest image is `pyt3r/vmboot` on Docker Hub. `vmboot host init` points a new lab at `pyt3r/vmboot:latest`. The development build is `ghcr.io/pyt3r/stratum-vmboot/vmboot:latest`.

## Inventory

Lab inventory, hostnames, and secret files live in the lab checkout. This package reads `vm/inventory.toml` from that tree and writes `profile.json` for Vagrant. `core_vm` and `registry_vm` are optional. `vmboot host render` writes every profile and assembles `build/guest/` from the package assets plus the lab's `vm/guest/` overlay. `vmboot host init` writes a one-VM starter inventory and refuses to overwrite. It does not ship a tailnet name or a registry URL. The starter sets `box_url` to the mirrored Debian parent catalog, so a new lab does not need the closed Vagrant registry.

Neutral defaults apply when the inventory omits them: prefix, box namespace, image namespace, and guest slug `vmboot`, work directory `/work/vmboot`, and compose project `vmboot`. A lab that needs today's names pins `title`, `box_namespace`, `image_namespace`, `[guest]`, `[tailscale]`, and `refresh = true` on the images that `host refresh` rebuilds.

`vmboot host tailscale-client <vm>` adds the guest tag to the tailnet policy and writes that guest's OAuth client secret. `--dry-run` prints the policy diff and stops.

`secrets/ghcr-token` is optional. Without it, guests pull public images and skip the GHCR login.

## Boxes

`vmboot host box package <base|agent>` downloads the parent, builds a box with the same path as the public release, and publishes it on the lab's registry VM as `MAJOR.MINOR.<stamp>.dev`. `vmboot host box build <base|agent> --version MAJOR.MINOR.STAMP --output FILE` only writes the file and needs no registry. The agent also needs `--parent` with the base box file. `--image` picks the vmboot image to pull into the box.

When `public_boxes` is set, Vagrant prefers that catalog and falls back to the registry catalog. `vmboot host registry backup` copies the last 3 public box, image, and wheel releases onto the registry and leaves `.dev` builds in place.
