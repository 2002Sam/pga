# Windows deployment through WSL 2

新安装时双击 `PGA安装.cmd` 准备 WSL2 运行环境。打开本机 PGA 的「设置 → 多设备协同」。在已有设备生成配对码，在新设备粘贴并点击「配对」。两端均需运行此版本的后端。


PGA runs as an independent Linux node inside WSL 2. Use Ubuntu 24.04 with Python 3.12. The PowerShell installer uses the current PGA checkout and runs the Linux installer as the normal WSL user.

## Double-click setup

Extract the deployment package and double-click **PGA组网.cmd**. It installs or reuses the WSL2 runtime and starts iroh pairing. Choose **2** on a new node and paste a sync invitation from an existing PGA computer. The Windows host does not need a separate VPN client. For an existing Tailscale setup, pass `-Transport tailscale`. See the [iroh deployment guide](../../docs/iroh.md).

The same launcher supports explicit non-networking paths from PowerShell or a Command Prompt:

```powershell
.\deploy\windows\network.ps1 -Mode Prepare  # Install/repair local PGA runtime; no mesh enrollment or Tailscale login.
.\deploy\windows\network.ps1 -Mode Check    # Read-only health, startup, mobile, agent-runtime and pairing-readiness summary.
.\deploy\windows\network.ps1 -Mode Repair   # Explicitly repair Windows-mounted CLI paths in agents.yaml; does not restart PGA.
.\deploy\windows\network.ps1 -Mode Versions # Run configured local CLI version checks through the managed service PATH.
```

`Check` does not install software, log in to Tailscale, create a task, restart PGA, or change mesh configuration. It reports status booleans and counts without printing tailnet names, account identifiers, pairing codes, or synchronized file contents. `Prepare` installs PGA and its local CLIs but leaves network enrollment for the default one-click setup path. `Repair` and `Versions` require the runtime module included in current deployment archives; use `Repair` only when the diagnostic reports Windows-mounted CLI paths.

The older `install-wsl.ps1` entry point remains available with its `-Distro`, `-Port`, and `-Checkout` parameters and now forwards to `Prepare`. For an existing active WSL checkout, `Prepare` may add only absent setup diagnostics; it leaves different existing helper files untouched, preserves user data, and does not restart the active PGA service.

An existing Linux installation uses the wizard from the newly extracted archive with its own service, database, and configuration. If the Linux source predates mesh pairing, update its application files and migrations to the same release before starting Setup.

After setup, the wizard starts a current-user scheduled task named `PGA-WSL-<Distro>` to keep the distro running and launch it at Windows logon. Signing out or shutting down still takes this node offline. To disable automatic start, disable this task in Task Scheduler. See the [step-by-step pairing and iPhone guide](../../docs/mesh.md).

## Prepare WSL manually

Install Ubuntu from an elevated PowerShell window if needed:

```powershell
wsl --install -d Ubuntu
```

Restart Windows if prompted, open Ubuntu, and create its normal Linux user. Enable WSL systemd in Ubuntu by adding this to `/etc/wsl.conf`:

```ini
[boot]
systemd=true
```

Then, from PowerShell, restart WSL and verify version 2:

```powershell
wsl --shutdown
wsl --set-version Ubuntu 2
wsl --list --verbose
```

## Install from this checkout

Extract the deployment source archive first. Prefer a checkout under the Ubuntu user’s home directory for native Linux file permissions and I/O. Windows can open that directory via `\\wsl.localhost\Ubuntu\home`. From the checkout in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-wsl.ps1
```

Optional parameters are `-Distro Ubuntu`, `-Port 8000`, and `-Checkout <path-to-current-checkout>`. The script rejects an invalid port, missing checkout, missing distribution, or a distribution that is not WSL 2. The Linux installer checks Python, Docker Compose, and service dependencies and installs missing packages where supported. Do not launch the installer as Linux root.

The installer creates a PGA service and PostgreSQL for this node. It does not copy `.env`, credentials, database contents, or user data into another checkout or machine.

## Connect over Tailscale

Install Tailscale on Windows and iPhone and sign into the same tailnet. Keep PGA bound to its default `127.0.0.1` listener inside WSL. Windows localhost forwarding lets the Windows Tailscale client publish that local service to the tailnet:

```powershell
tailscale serve --bg http://127.0.0.1:8000
tailscale serve status
```

Use the HTTPS URL shown by `tailscale serve status` on iPhone or another peer. The URL is available to authorized devices in your tailnet and is not a public Funnel endpoint.

## Manage PGA

In Ubuntu:

```bash
systemctl --user status pga
systemctl --user restart pga
journalctl --user -u pga -f
```

WSL must be running for PGA to be reachable. For a login-started host, run `wsl.exe -d Ubuntu --exec sleep infinity` as the normal Windows user at logon (for example with Task Scheduler), and enable `loginctl enable-linger` for the PGA user inside WSL. Confirm the HTTPS health endpoint again after reboot. To initialize this independent node in the PGA peer mesh, follow [Mesh setup](../../docs/mesh.md).

## iPhone

Install Tailscale from the App Store, sign in to the same tailnet, then open the HTTPS address displayed by `tailscale serve status` in Safari. Add it to the Home Screen for app-like access. iPhone acts as a browser client and does not host a Linux PGA service or local CLI tools.
