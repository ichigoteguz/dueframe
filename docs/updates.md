# In-app updates

Sign in as the owner and open **About → Updates**. Dueframe checks GitHub daily. Select **Check for updates** to refresh immediately. When a compatible release is available, select **Install update** and confirm. Leave About open to follow progress, including during a short restart. If verification fails, the updater restores the previous image and data checkpoint before reopening Dueframe.

The host updater needs Docker access under the account that owns the Compose project. Keep its configuration, logs, and `private` directory on the host. The app receives access only to the request directory and read-only status directory. Checkpoints include the entire private app volume. The 30-day backup cleanup applies to ZIPs in the backup folder. Checkpoints in the updater’s private folder and rollback image tags are kept for recovery.

## Linux hosts

Place `updater/host.py` and `updater/dueframe-updater.service` under `~/dueframe/updater`. Create a private `~/dueframe/updater/config.json` with the existing project, paths, certificate, and HTTPS endpoint. Replace the example home directory and URL with the values for your installation.

```json
{
  "project": "dueframe",
  "project_dir": "/home/dueframe-owner/dueframe",
  "compose_files": ["/home/dueframe-owner/dueframe/compose.yaml"],
  "docker": "/usr/bin/docker",
  "services": ["web", "backup", "bank-refresh", "reminders"],
  "certificate": "/home/dueframe-owner/dueframe/dueframe-root.crt",
  "health_url": "https://dueframe.example.test:8843/health/"
}
```

```sh
cd ~/dueframe
chmod 600 updater/config.json
python3 updater/host.py --config updater/config.json --init
docker compose -f compose.yaml -f updater/compose.dueframe-update.json up -d --wait web backup bank-refresh reminders
mkdir -p ~/.config/systemd/user
install -m 644 updater/dueframe-updater.service ~/.config/systemd/user/
systemctl --user daemon-reload
loginctl enable-linger "$(id -un)"
systemctl --user enable --now dueframe-updater.service
```

Use both Compose files for subsequent maintenance. The persistent override selects the current image and provides the update interface. The original stack, backup directory, HTTPS certificate, and named volumes are reused.

## Windows packages

The setup wizard registers the per-user updater during setup. Run the newer wizard from the same Windows profile to enroll an existing managed project. The manual Docker ZIP ships `updater\Register-Windows.ps1` and an independent Python runtime. From the extracted ZIP, run the following after completing HTTPS setup. Adjust the port or project directory if you changed the original installation.

```powershell
$manual = Join-Path $env:LOCALAPPDATA 'Dueframe\Manual'
.\updater\Register-Windows.ps1 -Project dueframe-manual -ProjectDirectory $PWD.Path `
    -Image (Get-Content .\image.txt -Raw).Trim() -Version (Get-Content .\version.txt -Raw).Trim() `
    -Backups (Join-Path $manual 'Backups') -Certificate (Join-Path $manual 'dueframe-root.crt') -Port 8943
```

For an older manual installation, enroll it from the original Compose directory using the new ZIP’s `updater` folder and the digest from the original installation. Omit `-Version` when the current version is unknown. If your existing image predates **About → Updates**, use the one-time upgrade below. Run it from the updater directory and replace `vX.Y.Z` with the current stable release shown on GitHub.

```powershell
$project = 'dueframe-manual' # Use dueframe-managed for the wizard.
$task = "Dueframe update service ($project)"
Stop-ScheduledTask -TaskName $task
try { .\python\python.exe .\host.py --config .\config.json --install vX.Y.Z }
finally { Start-ScheduledTask -TaskName $task }
```

The wizard updater directory is `%LOCALAPPDATA%\Dueframe\Managed\Updater`. Keep the manual ZIP’s extracted installation directory in place. Use the extra `-f updater/compose.dueframe-update.json` argument after `-f compose.managed.yaml` when managing the manual installation after enrollment.

## Recovery

If About reports a failure, check `updater/private/updater.log` on the host and confirm Docker is running. The updater retries an interrupted recovery. After a successful switch, a background service restart failure is retried while the new version remains available. Preserve the private checkpoint and the `dueframe-rollback` image tag while investigating. For a release that requires a newer updater, obtain the newer updater from the official package and rerun enrollment before trying the app update.
