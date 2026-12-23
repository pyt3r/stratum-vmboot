# Security

Report a vulnerability through [GitHub private vulnerability reporting](https://github.com/pyt3r/stratum-vmboot/security/advisories/new). Please do not open a public issue for it.

Fixes go into the newest release. Older releases are not patched.

The published boxes contain Vagrant's well-known insecure key so that Vagrant can log in once. Vagrant replaces it on first boot. If you boot a box without Vagrant, replace `/home/vagrant/.ssh/authorized_keys` before the VM is reachable from a network.
