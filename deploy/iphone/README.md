## 在 iPhone 上连接 PGA

iOS 17.5 及以上可从 [原生 Companion](native/README.md) 直接配对。通过 [iroh 手机网关](../../docs/iroh.md) 可从 Safari 访问已有节点。以下步骤用于在手机的 Linux 虚拟机内运行完整节点。

# iPhone full-node experiment with UTM SE

This is an experimental path for running a complete PGA Linux node inside an ARM64 Debian or Ubuntu VM in UTM SE. It is separate from using iPhone as a browser client for another node.

## Limits to expect

UTM SE is an interpreter-based emulator without JIT, so Linux and PGA will be slow. UTM SE supports aarch64 guests, but the usable memory on non-jailbroken iOS is constrained. PGA's native dependencies such as OR-Tools and CTranslate2 may not have compatible ARM64 wheels for the guest's exact OS and Python version. The install script lets pip resolve those packages normally, so it may fail on a guest where no compatible wheels exist.

iOS may suspend or terminate UTM when it moves to the background. UTM offers a Continue Running preference using location access, but the OS may still terminate a memory-heavy VM. This cannot serve as an always-on or reliable long-running node. Keep UTM visible while using the guest.

Networking must be validated in the guest. Run the iroh pairing wizard inside Linux and use a sync invitation from an existing PGA node. For direct routes the guest needs outbound UDP. For relay routes it needs access to the configured HTTPS relay. Do not expose the PGA listener directly on a public interface.

## Create the guest

1. Install UTM SE from the App Store and obtain an Ubuntu Server 24.04 ARM64 installer ISO (Python 3.12).
2. Create a QEMU virtual machine with **aarch64** architecture, a small memory allocation suitable for the phone, a disk with enough free space, and a network device.
3. Install a minimal Debian or Ubuntu system. Create a normal user with `sudo` access. Keep the guest in the foreground while installing and running PGA.
4. Transfer this revision of the PGA source into the guest.

The guest image, networking, Linux distro, and model dependencies have not been validated on physical iPhone hardware. Start with a disposable VM and verify that the guest can reach package repositories.

## Install PGA

Copy/upload the current PGA checkout into the guest, then run the script as the normal guest user from that checkout:

```bash
cd /path/to/pga
bash deploy/iphone/install-utm-se.sh
```

The script checks for ARM64 and apt, installs system PostgreSQL, Python and Git, creates a local PostgreSQL role and database with Unix-socket peer authentication, and runs the existing installer against that PostgreSQL instance in the checkout. It does not fetch a different revision or use nested Docker. To choose another port or directory:

```bash
PGA_PORT=8010 PGA_DIR="$PWD" bash deploy/iphone/install-utm-se.sh
```

If a checkout or `.env` already exists, the script preserves it. Review its database URL and port before rerunning the PGA installer.

## Join the mesh

With PGA running in the guest, use the same one-time sync invitation as a desktop. Run the wizard from the guest checkout and paste the invitation when prompted.

```bash
.venv/bin/python scripts/network.py --transport iroh --role join
```

Keep UTM in the foreground through the initial sync. Check `/v1/mesh/status` in the guest for the peer cursor and latest event. See the [iroh guide](../../docs/iroh.md) for pairing, relays and device removal. Existing Tailscale installations can still select `--transport tailscale`.

## References

- UTM documents UTM SE as the non-JIT iOS build and lists aarch64 among supported guest architectures. [UTM iOS installation](https://docs.getutm.app/installation/ios/), [UTM guest architecture](https://docs.getutm.app/settings-qemu/system/)
- UTM documents its iOS Continue Running and autosave preferences. [UTM iOS preferences](https://docs.getutm.app/preferences/ios/)
- Tailscale documents installing its Linux client and using Serve for tailnet-only service access. [Install Tailscale on Linux](https://tailscale.com/docs/install/linux), [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve)
- Apple documents that iOS typically suspends apps shortly after they enter the background. [Apple background execution](https://developer.apple.com/documentation/xcode/configuring-background-execution-modes)
