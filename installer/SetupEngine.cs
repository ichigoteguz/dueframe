using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Security;
using System.Net.Sockets;
using System.Reflection;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

namespace DueframeSetup
{
    public sealed class Configuration
    {
        public int Port { get; set; }
        public string Image { get; set; }
        public string Version { get; set; }
        public string PhoneAddress { get; set; }
    }

    internal sealed class NetworkChoice
    {
        internal string Address;
        internal string Name;
        internal int Index;
        public override string ToString() { return Name + " (" + Address + ")"; }
    }

    internal sealed class CommandResult
    {
        internal int Code;
        internal string Output;
        internal string Error;
    }

    internal sealed class SetupEngine
    {
        internal const string Project = "dueframe-managed";
        internal const string Guide = "https://github.com/ichigoteguz/dueframe/blob/main/docs/install-windows.md";
        private const string DockerDownload = "https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe";
        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        internal readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Dueframe", "Managed");
        internal string Backups { get { return Path.Combine(Root, "Backups"); } }
        internal string Certificate { get { return Path.Combine(Root, "dueframe-root.crt"); } }
        private string ConfigPath { get { return Path.Combine(Root, "settings.json"); } }
        private string UpdaterRoot { get { return Path.Combine(Root, "Updater"); } }
        internal Configuration Config { get; private set; }

        private static string DockerPath(string relative)
        {
            foreach (var directory in new[] {
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "DockerDesktop"),
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Docker", "Docker") })
            {
                var path = Path.Combine(directory, relative);
                if (File.Exists(path)) return path;
            }
            throw new InvalidOperationException("Docker Desktop is missing. Select Install Docker Desktop first.");
        }

        private static string SystemPath(string relative) { return Path.Combine(Environment.SystemDirectory, relative); }

        internal static string Quote(string argument)
        {
            return "\"" + Regex.Replace(argument, "(\\\\*)(\"|$)", match =>
                new string('\\', match.Groups[1].Length * 2 + (match.Groups[2].Value == "\"" ? 1 : 0)) + match.Groups[2].Value) + "\"";
        }

        private static CommandResult Run(string executable, IEnumerable<string> arguments, int seconds,
            IDictionary<string, string> environment = null, string input = null)
        {
            var start = new ProcessStartInfo(executable, string.Join(" ", arguments.Select(Quote))) {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
                RedirectStandardError = true, RedirectStandardInput = true
            };
            foreach (string key in start.EnvironmentVariables.Keys.Cast<string>().ToArray())
            {
                if (key.StartsWith("COMPOSE_", StringComparison.OrdinalIgnoreCase) ||
                    key.StartsWith("DUEFRAME_", StringComparison.OrdinalIgnoreCase) ||
                    key.Equals("DOCKER_HOST", StringComparison.OrdinalIgnoreCase) ||
                    key.Equals("DOCKER_CONTEXT", StringComparison.OrdinalIgnoreCase))
                    start.EnvironmentVariables.Remove(key);
            }
            if (environment != null)
                foreach (var pair in environment) start.EnvironmentVariables[pair.Key] = pair.Value;
            using (var process = Process.Start(start))
            {
                var output = process.StandardOutput.ReadToEndAsync();
                var error = process.StandardError.ReadToEndAsync();
                if (input != null)
                {
                    byte[] bytes = Encoding.UTF8.GetBytes(input);
                    process.StandardInput.BaseStream.Write(bytes, 0, bytes.Length);
                    Array.Clear(bytes, 0, bytes.Length);
                }
                process.StandardInput.Close();
                if (!process.WaitForExit(seconds * 1000))
                {
                    process.Kill();
                    throw new TimeoutException("This step took too long. Check Docker Desktop or your internet connection, then try again.");
                }
                return new CommandResult { Code = process.ExitCode, Output = output.Result.Trim(), Error = error.Result.Trim() };
            }
        }

        private static string Checked(CommandResult result, string message)
        {
            if (result.Code != 0)
            {
                var detail = result.Error.Length == 0 ? result.Output : result.Error;
                if (detail.Length > 1200) detail = detail.Substring(detail.Length - 1200);
                throw new InvalidOperationException(message + (detail.Length == 0 ? "" : "\n\n" + detail));
            }
            return result.Output;
        }

        private static string Docker(int seconds, params string[] args)
        {
            return Checked(Run(DockerPath(@"resources\bin\docker.exe"), new[] { "--context", "desktop-linux" }.Concat(args), seconds),
                "Docker Desktop couldn't complete this step.");
        }

        internal static void CheckDocker()
        {
            var endpoint = Docker(12, "context", "inspect", "desktop-linux", "--format", "{{.Endpoints.docker.Host}}");
            if (!endpoint.Equals("npipe:////./pipe/dockerDesktopLinuxEngine", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Start Docker Desktop in Linux containers mode on this PC.");
            var info = Docker(15, "info", "--format", "{{.OSType}} {{.ServerVersion}}").Split(' ');
            Version version;
            if (info.Length != 2 || info[0] != "linux" || !Version.TryParse(info[1].Split('-')[0], out version) || version.Major < 28)
                throw new InvalidOperationException("Update Docker Desktop to a version with Docker Engine 28 or newer, then open it in Linux containers mode.");
            Docker(12, "compose", "version");
        }

        internal static string NextPrerequisite()
        {
            try
            {
                CheckDocker();
                return "Docker is ready. Select Set up Dueframe when you are ready to start.";
            }
            catch (Exception error)
            {
                if (!(error is InvalidOperationException) && !(error is TimeoutException)) throw;
                if (File.Exists(SystemPath("wsl.exe")))
                {
                    var version = Run(SystemPath("wsl.exe"), new[] { "--version" }, 15);
                    var match = Regex.Match(version.Output.Replace("\0", ""), @"\d+\.\d+\.\d+(?:\.\d+)?");
                    Version installed;
                    if (version.Code != 0 || !match.Success || !Version.TryParse(match.Value, out installed) || installed < new Version(2, 1, 5))
                        return "Select Set up or update WSL. Restart if Windows asks, then reopen Dueframe Setup.";
                }
                else return "This PC needs WSL. See Prepare Docker Desktop in the installation guide.";
                try { DockerPath("Docker Desktop.exe"); }
                catch (InvalidOperationException) { return "Select Install Docker Desktop, then open Docker and follow its first-run prompts."; }
                return "Select Open Docker Desktop and wait for the Linux engine to start. If Docker offers an update, install it before retrying.";
            }
        }

        internal static void StartDocker()
        {
            Process.Start(new ProcessStartInfo(DockerPath("Docker Desktop.exe")) { UseShellExecute = true });
        }

        internal static void InstallWsl()
        {
            var wsl = SystemPath("wsl.exe");
            var status = Run(wsl, new[] { "--status" }, 25);
            var version = Run(wsl, new[] { "--version" }, 25);
            var args = status.Code == 0 && version.Code == 0 ? "--update" : "--install --no-distribution";
            using (var installer = Process.Start(new ProcessStartInfo(wsl, args) { UseShellExecute = true, Verb = "runas" }))
                installer.WaitForExit();
        }

        internal void InstallDocker(Action<string> progress)
        {
            Directory.CreateDirectory(Root);
            var download = Path.Combine(Root, "Docker Desktop Installer-" + Guid.NewGuid().ToString("N") + ".exe");
            try
            {
                progress("Downloading Docker Desktop from Docker. This can take several minutes.");
                Checked(Run(SystemPath("curl.exe"), new[] { "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
                    "--max-time", "900", "--output", download, DockerDownload }, 925), "Couldn't download Docker Desktop.");
                var environment = new Dictionary<string, string> { { "DUEFRAME_VENDOR_INSTALLER", download } };
                var result = Run(SystemPath(@"WindowsPowerShell\v1.0\powershell.exe"), new[] { "-NoProfile", "-NonInteractive", "-Command",
                    "$s = Get-AuthenticodeSignature -LiteralPath $env:DUEFRAME_VENDOR_INSTALLER; " +
                    "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) -notmatch '^Docker Inc\\.?$') { exit 1 }" },
                    60, environment);
                Checked(result, "Windows couldn't verify Docker's publisher signature. Use Docker's official download page.");
                progress("Follow Docker's setup window, choose the per-user installation with WSL 2, and open Docker Desktop when it finishes.");
                using (var installer = Process.Start(new ProcessStartInfo(download) { UseShellExecute = true }))
                    installer.WaitForExit();
            }
            finally { if (File.Exists(download)) File.Delete(download); }
        }

        private static byte[] Resource(string name)
        {
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            using (var bytes = new MemoryStream())
            {
                if (stream == null) throw new InvalidOperationException("This download is missing a setup file. Download Dueframe Setup again.");
                stream.CopyTo(bytes);
                return bytes.ToArray();
            }
        }

        internal void ReadConfig()
        {
            Config = File.Exists(ConfigPath) ? json.Deserialize<Configuration>(File.ReadAllText(ConfigPath, Encoding.UTF8)) : null;
            if (Config != null && (Config.Port < 8843 || Config.Port > 8899 || !ValidImage(Config.Image) ||
                (!string.IsNullOrEmpty(Config.PhoneAddress) && !IsPrivateAddress(Config.PhoneAddress))))
                throw new InvalidOperationException("The saved setup settings are invalid. Open the installation guide for recovery steps.");
        }

        internal static bool ValidImage(string image)
        {
            return image != null && Regex.IsMatch(image, @"\Aghcr\.io/ichigoteguz/dueframe@sha256:[a-f0-9]{64}\z");
        }

        private void SaveConfig()
        {
            WriteFile(ConfigPath, Encoding.UTF8.GetBytes(json.Serialize(Config)));
        }

        private static void WriteFile(string path, byte[] bytes)
        {
            if (File.Exists(path) && File.ReadAllBytes(path).SequenceEqual(bytes)) return;
            var pending = path + ".pending";
            File.WriteAllBytes(pending, bytes);
            if (File.Exists(path)) File.Replace(pending, path, null);
            else File.Move(pending, path);
        }

        private void Prepare()
        {
            ReadConfig();
            Directory.CreateDirectory(Backups);
            Directory.CreateDirectory(Path.Combine(Root, "deploy"));
            if (Config == null)
            {
                if (Docker(15, "ps", "-aq", "--filter", "label=com.docker.compose.project=" + Project).Length > 0 ||
                    Docker(15, "volume", "ls", "-q", "--filter", "label=com.docker.compose.project=" + Project).Length > 0)
                    throw new InvalidOperationException("Docker already has a managed Dueframe project. Use its original Windows profile or the recovery steps in the guide.");
                var image = Encoding.UTF8.GetString(Resource("image.txt")).Trim();
                if (!ValidImage(image)) throw new InvalidOperationException("Download a complete Dueframe release from GitHub.");
                Config = new Configuration { Port = FindPort(), Image = image, PhoneAddress = "",
                    Version = Encoding.UTF8.GetString(Resource("version.txt")).Trim() };
                SaveConfig();
            }
            WriteFile(Path.Combine(Root, "compose.managed.yaml"), Resource("compose.managed.yaml"));
            WriteFile(Path.Combine(Root, "deploy", "Caddyfile"), Resource("Caddyfile"));
        }

        private static int FindPort()
        {
            for (int port = 8843; port <= 8899; port++)
            {
                var listener = new TcpListener(IPAddress.Loopback, port);
                try { listener.ExclusiveAddressUse = true; listener.Start(); return port; }
                catch (SocketException) { }
                finally { listener.Stop(); }
            }
            throw new InvalidOperationException("Close another app using Dueframe's local ports 8843 through 8899, then retry.");
        }

        private string Compose(int timeout, string input, params string[] args)
        {
            var environment = new Dictionary<string, string> {
                {"DUEFRAME_MANAGED_IMAGE", Config.Image}, {"DUEFRAME_MANAGED_PORT", Config.Port.ToString()},
                {"DUEFRAME_MANAGED_BACKUPS", Backups.Replace('\\', '/')}, {"DUEFRAME_MANAGED_LAN", Config.PhoneAddress ?? ""}
            };
            var command = new[] { "--context", "desktop-linux", "compose", "--project-name", Project,
                "--project-directory", Root, "--file", Path.Combine(Root, "compose.managed.yaml") };
            var updateOverride = Path.Combine(UpdaterRoot, "compose.dueframe-update.json");
            if (File.Exists(updateOverride)) command = command.Concat(new[] { "--file", updateOverride }).ToArray();
            return Checked(Run(DockerPath(@"resources\bin\docker.exe"), command.Concat(args), timeout, environment, input),
                "Dueframe couldn't complete this Docker step.");
        }

        private void StartLocal() { Compose(180, null, "up", "-d", "--wait", "--wait-timeout", "150", "web", "backup", "caddy"); }

        internal string PrepareInstallation(string backup, Action<string> progress)
        {
            CheckDocker();
            Prepare();
            progress("Downloading the Dueframe release. You can retry this step if your connection drops.");
            Compose(900, null, "pull", "--policy", "missing", "web", "caddy");
            if (!string.IsNullOrEmpty(backup))
            {
                progress("Checking the installation and validating your backup.");
                if (Compose(90, null, "run", "--rm", "-T", "--no-deps", "web", "python", "manage.py", "prepare_dueframe_install", "status") != "empty")
                    throw new InvalidOperationException("This installation already has a database. Clear the selected backup to reopen it. Your existing data has been kept.");
                if (new FileInfo(backup).Length > 2147483648L)
                    throw new InvalidOperationException("Choose a Dueframe backup ZIP smaller than 2 GB.");
                var staged = ".restore-" + Guid.NewGuid().ToString("N") + ".zip";
                var copy = Path.Combine(Backups, staged);
                try
                {
                    File.Copy(backup, copy);
                    Compose(420, null, "run", "--rm", "-T", "--no-deps", "web", "python", "manage.py", "prepare_dueframe_install", "restore", "/backups/" + staged);
                }
                finally { if (File.Exists(copy)) File.Delete(copy); }
            }
            progress("Starting Dueframe and its automatic backup service.");
            StartLocal();
            progress("Preparing this installation's HTTPS certificate.");
            ExportCertificate();
            progress("Connecting the Dueframe update service.");
            RegisterUpdater();
            return Compose(60, null, "exec", "-T", "web", "python", "manage.py", "prepare_dueframe_install", "status");
        }

        private void RegisterUpdater()
        {
            Directory.CreateDirectory(UpdaterRoot);
            using (var bytes = new MemoryStream(Resource("updater-runtime.zip")))
            using (var bundle = new ZipArchive(bytes, ZipArchiveMode.Read))
            {
                foreach (var entry in bundle.Entries)
                {
                    var target = Path.Combine(UpdaterRoot, entry.FullName);
                    if (File.Exists(target)) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    entry.ExtractToFile(target);
                }
            }
            var arguments = new List<string> { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", Path.Combine(UpdaterRoot, "Register-Windows.ps1"), "-Project", Project,
                "-ProjectDirectory", Root, "-Image", Config.Image, "-Backups", Backups, "-Certificate", Certificate,
                "-Port", Config.Port.ToString(), "-Version", Config.Version ?? "Local build",
                "-Docker", DockerPath(@"resources\bin\docker.exe") };
            if (!string.IsNullOrEmpty(Config.PhoneAddress)) arguments.AddRange(new[] { "-Lan", Config.PhoneAddress });
            Checked(Run(SystemPath(@"WindowsPowerShell\v1.0\powershell.exe"), arguments, 240),
                "Dueframe couldn't register its update service.");
        }

        internal void CreateOwner(string username, string password)
        {
            var credentials = json.Serialize(new { username, password });
            Compose(60, credentials, "exec", "-T", "web", "python", "manage.py", "prepare_dueframe_install", "owner");
        }

        internal bool IsReady()
        {
            try
            {
                if (!HasTrust() || Compose(15, null, "exec", "-T", "web", "python", "manage.py", "prepare_dueframe_install", "status") != "ready") return false;
                CheckHttps();
                return true;
            }
            catch (InvalidOperationException) { return false; }
        }

        private void ExportCertificate()
        {
            for (int attempt = 0; attempt < 15; attempt++)
            {
                try
                {
                    var temporary = Certificate + ".pending";
                    Compose(20, null, "cp", "caddy:/data/caddy/pki/authorities/local/root.crt", temporary);
                    using (var certificate = ReadRoot(temporary))
                        WriteFile(Certificate, File.ReadAllBytes(temporary));
                    File.Delete(temporary);
                    return;
                }
                catch (InvalidOperationException) { if (attempt == 14) throw; Thread.Sleep(1000); }
            }
        }

        private static X509Certificate2 ReadRoot(string path)
        {
            var certificate = new X509Certificate2(path);
            var constraints = certificate.Extensions.OfType<X509BasicConstraintsExtension>().FirstOrDefault();
            if (constraints != null && constraints.CertificateAuthority && certificate.Subject == certificate.Issuer &&
                certificate.NotBefore <= DateTime.Now && certificate.NotAfter > DateTime.Now) return certificate;
            certificate.Dispose();
            throw new InvalidOperationException("Dueframe couldn't verify the HTTPS certificate from its Docker service.");
        }

        internal string Fingerprint()
        {
            using (var certificate = ReadRoot(Certificate))
            using (var sha256 = SHA256.Create()) return BitConverter.ToString(sha256.ComputeHash(certificate.RawData)).Replace("-", "");
        }

        internal bool HasTrust()
        {
            using (var certificate = ReadRoot(Certificate))
            using (var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser))
            {
                store.Open(OpenFlags.ReadOnly);
                return store.Certificates.Contains(certificate);
            }
        }

        internal void TrustCertificate()
        {
            using (var certificate = ReadRoot(Certificate))
            using (var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser))
            {
                store.Open(OpenFlags.ReadWrite);
                store.Add(certificate);
            }
        }

        internal string Url(string address = "127.0.0.1") { return "https://" + address + ":" + Config.Port + "/"; }

        internal void CheckHttps(string address = "127.0.0.1")
        {
            using (var expectedRoot = ReadRoot(Certificate))
            {
                CheckPage(new Uri(Url(address) + "health/"), expectedRoot, "ok");
                CheckPage(new Uri(Url(address) + "login/"), expectedRoot, "Dueframe");
            }
        }

        private static void CheckPage(Uri uri, X509Certificate2 root, string expected)
        {
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    var request = (HttpWebRequest)WebRequest.Create(uri);
                    request.Proxy = null;
                    request.Timeout = 5000;
                    request.ReadWriteTimeout = 5000;
                    request.AllowAutoRedirect = false;
                    request.ServerCertificateValidationCallback = (sender, certificate, chain, errors) =>
                        errors == SslPolicyErrors.None && chain != null && chain.ChainElements.Count > 0 &&
                        root.Equals(chain.ChainElements[chain.ChainElements.Count - 1].Certificate);
                    using (var response = (HttpWebResponse)request.GetResponse())
                    using (var body = new StreamReader(response.GetResponseStream()))
                        if (response.StatusCode == HttpStatusCode.OK && body.ReadToEnd().Contains(expected)) return;
                    throw new InvalidOperationException("Dueframe returned an unexpected HTTPS response.");
                }
                catch (WebException error)
                {
                    if (attempt == 7) throw new InvalidOperationException("Couldn't open the verified Dueframe sign-in page at " + uri.GetLeftPart(UriPartial.Authority) + ". Check the guide, then retry.", error);
                    Thread.Sleep(1000);
                }
            }
        }

        internal void AddShortcut()
        {
            var installed = Path.Combine(Root, "Dueframe-Setup.exe");
            var running = Assembly.GetExecutingAssembly().Location;
            if (!running.Equals(installed, StringComparison.OrdinalIgnoreCase))
                File.Copy(running, installed, true);
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            var path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Dueframe.lnk");
            dynamic shortcut = shell.CreateShortcut(path);
            shortcut.TargetPath = installed;
            shortcut.WorkingDirectory = Root;
            shortcut.Save();
        }

        internal static bool IsPrivateAddress(string address)
        {
            IPAddress ip;
            if (!IPAddress.TryParse(address, out ip) || ip.AddressFamily != AddressFamily.InterNetwork || ip.ToString() != address) return false;
            var bytes = ip.GetAddressBytes();
            return bytes[0] == 10 || (bytes[0] == 172 && bytes[1] >= 16 && bytes[1] <= 31) || (bytes[0] == 192 && bytes[1] == 168);
        }

        internal static List<NetworkChoice> HomeNetworks()
        {
            var choices = new List<NetworkChoice>();
            foreach (var adapter in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (adapter.OperationalStatus != OperationalStatus.Up || (adapter.NetworkInterfaceType != NetworkInterfaceType.Ethernet &&
                    adapter.NetworkInterfaceType != NetworkInterfaceType.Wireless80211)) continue;
                var properties = adapter.GetIPProperties();
                var v4 = properties.GetIPv4Properties();
                if (v4 == null || !properties.GatewayAddresses.Any(gateway => gateway.Address.AddressFamily == AddressFamily.InterNetwork &&
                    !gateway.Address.Equals(IPAddress.Any))) continue;
                foreach (var unicast in properties.UnicastAddresses)
                {
                    var address = unicast.Address.ToString();
                    if (IsPrivateAddress(address)) choices.Add(new NetworkChoice { Address = address, Name = adapter.Name, Index = v4.Index });
                }
            }
            return choices;
        }

        internal void ConnectPhone(NetworkChoice network)
        {
            if (network != null)
            {
                if (!HomeNetworks().Any(choice => choice.Address == network.Address && choice.Index == network.Index))
                    throw new InvalidOperationException("The selected network address changed. Reopen Connect a phone to choose it again.");
                var result = Run(SystemPath(@"WindowsPowerShell\v1.0\powershell.exe"), new[] { "-NoProfile", "-NonInteractive", "-Command",
                    "(Get-NetConnectionProfile -InterfaceIndex " + network.Index + " -ErrorAction Stop).NetworkCategory" }, 25);
                if (result.Code != 0 || result.Output != "Private")
                    throw new InvalidOperationException("In Windows Settings, set your trusted home connection's network profile to Private, then try again.");
            }
            var previous = Config.PhoneAddress;
            if (!string.IsNullOrEmpty(previous)) Compose(45, null, "--profile", "phone", "stop", "phone");
            Config.PhoneAddress = network == null ? "" : network.Address;
            SaveConfig();
            try
            {
                StartLocal();
                if (network != null)
                {
                    Compose(90, null, "--profile", "phone", "up", "-d", "--no-deps", "phone");
                    CheckHttps(network.Address);
                }
                if (File.Exists(Path.Combine(UpdaterRoot, "config.json"))) RegisterUpdater();
            }
            catch
            {
                // The loopback gateway has its own port binding and can still serve the PC.
                if (network != null) Compose(45, null, "--profile", "phone", "stop", "phone");
                Config.PhoneAddress = "";
                SaveConfig();
                StartLocal();
                throw;
            }
        }
    }
}
