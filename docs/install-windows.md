# Install Dueframe on Windows 11

Dueframe runs on your own Windows PC. You can use it there first and connect an Android phone later. Use a 64-bit Intel or AMD PC with virtualization enabled and a supported version of Windows 11. You need Internet access to download the software and run setup. Docker Desktop is free for personal use under its current terms. [Docker’s Windows requirements](https://docs.docker.com/desktop/setup/install/windows-install/)

## Download and run the wizard

1. Open [Dueframe Releases](https://github.com/ichigoteguz/dueframe/releases). Under **Assets** on the latest release, download **Dueframe-Setup.exe**. If no Windows release is listed, the [source checkout instructions](../README.md#set-up-from-a-source-checkout) are available now.
2. Open **Downloads** in File Explorer and double-click the file. Dueframe Setup is unsigned. Windows may warn about it or block it. If Windows blocks the file, use [the Docker setup below](#install-with-docker-if-the-wizard-is-blocked).
3. If you already have Docker Desktop running with Linux containers, go to **Set up Dueframe**. Otherwise, follow the next section first.

![Dueframe Setup showing Docker and WSL buttons, a backup picker, and the setup actions](windows-setup/setup.png)

## Prepare Docker Desktop

1. Choose **Set up or update WSL**. WSL is a Windows feature Docker can use to run Dueframe. If Windows asks **Do you want to allow this app to make changes to your device?**, confirm that it names Microsoft’s Windows Subsystem for Linux before approving. If Windows asks to restart, restart and reopen **Dueframe-Setup.exe** from Downloads.
2. Choose **Install Docker Desktop**. Dueframe downloads Docker’s installer and checks its publisher. In the Docker setup window choose **Per-user** and **WSL 2** if asked. Leave the standard settings selected and choose **Close** when it finishes. [Docker’s installation screens and options](https://docs.docker.com/desktop/setup/install/windows-install/#install-interactively)
3. Choose **Open Docker Desktop**. Read and accept Docker’s subscription agreement if you want to continue. Wait until Docker Desktop shows that its engine is running. If Docker is set to Windows containers, right-click the Docker tray icon and choose **Switch to Linux containers**. The menu offers **Switch to Windows containers** when Linux containers are already active. [Docker’s first-run instructions](https://docs.docker.com/desktop/setup/install/windows-install/#start-docker-desktop)
4. Return to Dueframe Setup. **Set up Dueframe** downloads the app and starts it. If Docker is still starting, wait for its engine to be ready and then select **Set up Dueframe** again.

## Create your login or restore your ledger

1. For a new ledger, leave the backup selection empty. To move an existing ledger, select **Choose backup ZIP** and select a private Dueframe backup. Go to **Set up Dueframe**. The wizard checks the ZIP before restoring it. It uses a separate Docker project so you can check the restored ledger before retiring your original installation.
2. During setup, review **Trust this Dueframe certificate?**. Select **Trust certificate** to allow HTTPS for the installation on your Windows account. Windows may show a **Security Warning** to confirm that you're importing a new root certificate. Approve it only when it follows the certificate action you just selected. If you cancel, reopen **Set up Dueframe** when you are ready to approve it.

   ![Dueframe Setup displaying a local certificate fingerprint before requesting approval](windows-setup/certificate.png)

3. For a new ledger, enter a username and a strong password in both password fields, then choose **Create login**. If you restored a backup, use the login from the original installation. The browser opens at the Dueframe sign-in screen.

   ![Dueframe Setup showing the username, password, and confirmation fields](windows-setup/owner.png)

4. Use the **Dueframe** shortcut in the Start menu to open the wizard again. Choose **Open Dueframe** to return to the browser. Keep Docker Desktop running while you use Dueframe. Automatic backup ZIPs are in `%LOCALAPPDATA%\Dueframe\Managed\Backups`. Open that folder from File Explorer's address bar and keep a copy of important backups in a second private location.

Dueframe remembers the sign-in on this browser for up to 30 days by default. Leave **Keep me signed in for 30 days on this device** checked on your own devices; uncheck it on shared devices to end the session when the browser closes. Sign out explicitly to revoke the session. Each browser needs its own sign-in, and restoring a backup requires signing in again. Existing users may need to sign in once after upgrading to enable remembered sign-in.

## Connect an Android phone

1. Sign in on Windows. Connect your phone to the same home Wi-Fi as the PC. Avoid the guest network. On the PC, open **Start → Settings → Network & internet → Wi-Fi** or **Ethernet**, open the active connection’s properties, and choose **Private network** for a trusted home network. [Windows network profiles](https://support.microsoft.com/windows/make-a-wi-fi-network-public-or-private-in-windows-04601185-8d3e-a7ac-f003-7a0da607448d)
2. Open **Dueframe** from Start, choose **Connect a phone**, and select your home Wi-Fi or Ethernet. Note the address next to the network name. Open your router’s app or settings page and look for **Address reservation**, **DHCP reservation**, or **Static lease**. Reserve that address for this PC. Your router’s manual can show the menu for its model. Choose **Enable phone access** in the wizard.

   ![Dueframe Setup showing the network selection, sample HTTPS address and certificate button](windows-setup/phone.png)

3. Choose **Show certificate file**. Connect the phone to the PC over USB, unlock the phone, and select **File transfer** in its USB notification. Copy `dueframe-root.crt` into the phone’s **Download** folder. Copy the certificate the wizard selects. The private signing key lives in Docker.
4. In Android **Settings**, search for **Install a certificate**. On a Pixel, the screen is normally under **Security & privacy → More security settings → Encryption & credentials**. Choose **CA certificate**, approve the Android warning using your screen lock, and select `dueframe-root.crt` from Downloads. Menu names vary by manufacturer. [Google’s certificate settings](https://support.google.com/pixelphone/answer/2844832)
5. In Chrome on the phone, type the full `https://` address shown in the wizard, including the port. Sign in after Chrome opens the page with a trusted connection. Open Chrome’s menu and select **Install app** or **Add to Home screen** if you want a shortcut. The wizard’s **Turn off phone access** button closes that network entry point.

### If the phone cannot connect

- If Chrome reports a certificate error, check the address and confirm you selected the certificate from this installation. On Android, confirm it was installed under **CA certificate**. If you changed routers or Wi-Fi, reopen **Connect a phone** and reselect the address.
- If the page times out and opens on the PC, check your phone’s Wi-Fi and the router’s guest or device isolation settings. A Windows firewall rule may also be needed. Open Start and search for **Windows Defender Firewall with Advanced Security**. Select **Inbound Rules → New Rule → Custom**. Use **All programs**, choose **TCP**, and set the local port to the port shown in Dueframe. On **Scope**, set the local IP to the Dueframe address and the remote IP to **Local subnet**. Choose **Allow the connection**, select the **Private** profile only, and name the rule **Dueframe home network**. Keep router port forwarding disabled.

## Install with Docker if the wizard is blocked

These steps use the prebuilt release and a separate Docker project named `dueframe-manual`. Use this path for a new installation. To repair a wizard installation, use the troubleshooting section below so that you reopen its data.

1. Install and open [Docker Desktop from Docker](https://docs.docker.com/desktop/setup/install/windows-install/). Use the per-user WSL 2 option, complete its first-run prompts, and wait for the Linux engine to be ready.
2. Download **Dueframe-Docker.zip** from [Dueframe Releases](https://github.com/ichigoteguz/dueframe/releases). In File Explorer, right-click the ZIP, choose **Extract All**, and open the extracted folder. Check that it contains `compose.managed.yaml`, `image.txt`, and a `deploy` folder.
3. Right-click in that folder and choose **Open in Terminal**. Use a **PowerShell** tab. Paste the block below and press **Enter**. It creates a private backup folder, downloads the app, starts it, and prompts for a strong owner password. If you are resuming an installation where you already created the owner, sign in with that login.

   ```powershell
   $env:DUEFRAME_MANAGED_BACKUPS = Join-Path $env:LOCALAPPDATA 'Dueframe\Manual\Backups'
   $env:DUEFRAME_MANAGED_IMAGE = (Get-Content -LiteralPath .\image.txt -Raw).Trim()
   $env:DUEFRAME_MANAGED_PORT = '8943'
   $env:DUEFRAME_MANAGED_LAN = ''
   New-Item -Path $env:DUEFRAME_MANAGED_BACKUPS -ItemType Directory -Force | Out-Null
   docker --context desktop-linux compose -p dueframe-manual -f compose.managed.yaml up -d --wait web backup caddy
   if ($LASTEXITCODE -eq 0) {
       docker --context desktop-linux compose -p dueframe-manual -f compose.managed.yaml exec web python manage.py createsuperuser --username owner
   }
   ```

4. In the same terminal, copy this installation’s public HTTPS certificate to your PC and print its certificate fingerprint. If Docker says the file does not exist yet, wait several seconds and retry the copy.

   ```powershell
   $certificate = Join-Path $env:LOCALAPPDATA 'Dueframe\Manual\dueframe-root.crt'
   docker --context desktop-linux compose -p dueframe-manual -f compose.managed.yaml cp caddy:/data/caddy/pki/authorities/local/root.crt $certificate
   certutil -dump $certificate
   ```

5. In File Explorer, open `%LOCALAPPDATA%\Dueframe\Manual`. Double-click `dueframe-root.crt`, select **Install Certificate → Current User**, choose **Place all certificates in the following store**, select **Trusted Root Certification Authorities**, then choose **Finish** and confirm the Windows prompt. Open [Dueframe on this PC](https://127.0.0.1:8943/) and sign in with the name and password from step 3.

To restore a backup instead of creating an owner, copy your backup to `%LOCALAPPDATA%\Dueframe\Manual\Backups` after setting the variables in step 3. Before the first `up` command, run the following with your backup filename and then run `up` without `createsuperuser`. Sign in with the restored login.

```powershell
docker --context desktop-linux compose -p dueframe-manual -f compose.managed.yaml run --rm --no-deps web python manage.py prepare_dueframe_install restore /backups/your-backup.zip
```

## Keep Dueframe up to date

Use **About → Updates** after signing in as the owner. The setup wizard registers the updater automatically. If you installed from the Docker ZIP, follow the [manual update enrollment steps](updates.md#windows-packages) after completing HTTPS setup.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| Docker’s engine is stopped or setup cannot connect | Open Docker Desktop and finish any first-run prompts. Wait for it to show that the engine is running, and retry. If the app asks for a newer engine, update Docker Desktop. |
| Windows asks for a restart, or reports WSL or virtualization is unavailable | Restart and reopen setup. If the same issue appears, follow [Microsoft’s WSL troubleshooting](https://learn.microsoft.com/en-us/windows/wsl/troubleshooting) or [Docker’s virtualization help](https://docs.docker.com/desktop/troubleshoot-and-support/troubleshoot/topics/). |
| A download or startup is interrupted | Reopen **Dueframe Setup** and choose **Set up Dueframe**. If you restored the backup but setup stopped later, clear the backup selection first. Dueframe keeps the restored database. |
| Dueframe says a backup is invalid or an existing database is present | Check that you selected a Dueframe backup ZIP. A restore in the wizard is for a fresh managed installation. If you already set it up, clear the selection and reopen that ledger. |
| The wizard says it cannot reopen a saved managed project | Sign in to the Windows profile used for the original install. Keep `%LOCALAPPDATA%\Dueframe\Managed` and the Docker volumes together. If the settings are missing, keep the existing project and use a verified backup for a separate installation. |
| Your browser displays a certificate error | Use the exact HTTPS address reported by the wizard. Retry setup to review the certificate belonging to this installation. |

If you want to stop Dueframe, use Docker Desktop’s **Containers** list to stop **dueframe-managed** or **dueframe-manual**. The named Docker volumes contain the ledger. Keep the volumes and your private backup ZIPs if you may want to return to this installation.
