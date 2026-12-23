# vmboot

vmboot boots and updates a small lab of Vagrant VMs from one inventory file. It runs Debian guests on QEMU (macOS) or libvirt (Linux), installs Docker in each one, joins it to your Tailscale tailnet, and keeps its containers current. An admin VM with [Komodo](https://komo.do) and a private registry VM are optional.

The guests are amd64. They run at full speed on an Intel or AMD host, and slowly under emulation elsewhere.

| Published as | Where |
| --- | --- |
| Command line tool | `vmboot` on PyPI |
| Guest image | `pyt3r/vmboot` on Docker Hub. `latest` is the newest release and `main` is the development build |
| Vagrant boxes | `stratum/base` and `stratum/agent`, versioned `MAJOR.MINOR.<UTC stamp>`, from this repository's GitHub releases. Catalogs live at `https://pyt3r.github.io/stratum-vmboot/boxes` |

## Quick start

You need [Vagrant](https://developer.hashicorp.com/vagrant/install), Python 3.12 or newer, and a Tailscale account.

- macOS: `brew install qemu` and `vagrant plugin install vagrant-qemu --plugin-version 0.8.0`
- Linux: QEMU, libvirt, and `vagrant plugin install vagrant-libvirt --plugin-version 0.12.2`

```bash
pip install vmboot
mkdir my-lab && cd my-lab
vmboot host init
```

`vmboot host init` writes `vm/inventory.toml` with one VM named `dev`. That starter pulls `pyt3r/vmboot:latest` from Docker Hub and the Debian parent box from this repository's catalog. Set `tailnet` in that file. In the Tailscale admin console, create an OAuth client that can write auth keys for `tag:vmboot-dev`, and put its secret in `secrets/vms/dev/tailscale.env` as `TS_AUTHKEY=tskey-client-...`. Then create the VM:

```bash
vmboot host create dev
```

A GitHub token in `secrets/ghcr-token` is only needed when the inventory names a private GHCR image. See [vmboot-package/README.md](vmboot-package/README.md) for the inventory.

## Use the boxes on their own

`stratum/base` is Debian 13 with Docker and vmboot. `stratum/agent` adds the guest images, already pulled.

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "stratum/agent"
  config.vm.box_url = "https://pyt3r.github.io/stratum-vmboot/boxes/stratum/agent.json"
end
```

The boxes carry Vagrant's standard insecure key, which Vagrant replaces on first boot. Each VM creates its own SSH host keys and machine ID.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
