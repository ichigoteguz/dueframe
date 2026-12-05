# Windows release checklist

1. Run the **Dueframe Windows installer** workflow on `main` with **prepare-image**. The workflow publishes the image from the exact commit. On first use, an administrator makes the `dueframe` package **Public** in its GitHub package settings. The public image contains the application from the checkout. Docker volumes, `.env`, and backups are outside the image.
2. Pull the workflow’s image tag from the working PC, read the digest, and build the private wizard on Windows. `Build.ps1` uses the .NET Framework compiler included in Windows 11. Confirm its generated hash before sharing the binary with trusted testers.

   ```powershell
   $tag = 'ghcr.io/ichigoteguz/dueframe:git-<commit from workflow summary>'
   docker pull $tag
   $image = docker image inspect $tag --format '{{index .RepoDigests 0}}'
   .\installer\Build.ps1 -Image $image
   ```

3. Use synthetic data on a clean Windows 11 x64 PC with no Docker or GitHub login and a second Windows 11 x64 PC with Docker already running. Verify completing or cancelling WSL and Docker prompts, resuming after restart, downloading the image, retrying after an interrupted setup, creating an owner, trusting the certificate, and opening Dueframe from Start. Verify a fresh restore and the manual bundle. Confirm the existing installation keeps its data. Check the PC-only address is unreachable from another device until phone access is enabled. On a real Android phone, verify certificate transfer, sign-in, and turning off phone access.
4. From the same commit on `main`, run the workflow with **publish-release** and a new tag such as `v0.1.0`. This operation pulls the image on a clean runner without credentials, runs the synthetic Compose smoke test, builds the setup executable and manual bundle, and creates the release at that commit. Verify both asset links and their hashes in `SHA256SUMS.txt`. Run the existing demo workflow with publishing selected so its Windows download link goes live.

Local Docker smoke testing uses two disposable projects. Set `DUEFRAME_TEST_IMAGE` to a candidate image and run `python installer/smoke.py` with Docker running. The test confines its data to the test projects and checks HTTPS, owner creation, resuming, invalid archive handling, and isolated restore. Linux also tests the phone gateway against a second loopback address.
