using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Dueframe Setup")]
[assembly: System.Reflection.AssemblyProduct("Dueframe")]
[assembly: System.Reflection.AssemblyDescription("Set up the Dueframe self-hosted finance workspace.")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace DueframeSetup
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] arguments)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            ServicePointManager.SecurityProtocol = SecurityProtocolType.SystemDefault;
            if (arguments.Length == 2 && arguments[0] == "--capture-guide")
            {
                SetupWindow.CaptureGuide(arguments[1]);
                return 0;
            }
            if (arguments.Length == 1 && arguments[0] == "--self-test")
            {
                if (!SetupEngine.IsPrivateAddress("192.168.1.12") || !SetupEngine.IsPrivateAddress("172.31.0.2") ||
                    SetupEngine.IsPrivateAddress("172.32.0.2") || SetupEngine.IsPrivateAddress("127.0.0.1") ||
                    SetupEngine.IsPrivateAddress("192.168.1.1:443") || SetupEngine.IsPrivateAddress("0.0.0.0") ||
                    SetupEngine.Quote(@"C:\Users\A User\") != "\"C:\\Users\\A User\\\\\"") return 1;
                return 0;
            }
            bool firstInstance;
            using (var mutex = new Mutex(true, @"Local\Dueframe.Managed.Setup", out firstInstance))
            {
                if (!firstInstance)
                {
                    MessageBox.Show("Dueframe Setup is already open.", "Dueframe Setup");
                    return 0;
                }
                using (var window = new SetupWindow()) Application.Run(window);
            }
            return 0;
        }
    }

    internal sealed class SetupWindow : Form
    {
        private readonly SetupEngine engine = new SetupEngine();
        private readonly Label status;
        private readonly Label backupName;
        private readonly Button open;
        private readonly Button phone;
        private readonly List<Button> actions = new List<Button>();
        private string backup;
        private bool busy;

        internal SetupWindow(bool capture = false)
        {
            Text = "Dueframe Setup";
            ClientSize = new Size(724, 560);
            MinimumSize = new Size(740, 600);
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Segoe UI", 10);
            BackColor = Color.White;
            AutoScaleMode = AutoScaleMode.Dpi;

            var page = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                WrapContents = false, AutoScroll = true, Padding = new Padding(24, 18, 24, 16) };
            Controls.Add(page);
            page.Controls.Add(Heading("Set up Dueframe", 22));
            page.Controls.Add(Copy("Dueframe runs on this PC. Its automatic backups stay in your Windows account."));
            page.Controls.Add(Heading("Prepare this PC", 13));
            page.Controls.Add(Copy("If Docker Desktop already runs on this PC, go straight to Set up Dueframe below. Otherwise, prepare WSL, install Docker Desktop, and open it to finish its first-run prompts."));
            var prerequisites = Row();
            prerequisites.Controls.Add(ActionButton("Set up or update WSL", async delegate { await Work(async delegate {
                SetStatus("Follow the Windows prompt to prepare WSL. Restart if Windows asks, then reopen Dueframe Setup.");
                await Task.Run(() => SetupEngine.InstallWsl());
                SetStatus("If Windows asked for a restart, restart this PC. Then reopen Dueframe Setup and continue.");
            }); }));
            prerequisites.Controls.Add(ActionButton("Install Docker Desktop", async delegate { await Work(async delegate {
                await Task.Run(() => engine.InstallDocker(PostStatus));
                SetStatus("Open Docker Desktop and complete its first-run prompts. When it says the engine is running, return here.");
            }); }));
            prerequisites.Controls.Add(ActionButton("Open Docker Desktop", delegate { OpenExternal(() => SetupEngine.StartDocker()); }));
            page.Controls.Add(prerequisites);

            page.Controls.Add(Heading("Start a ledger or restore a backup", 13));
            page.Controls.Add(Copy("Choose a backup ZIP only if you're moving an existing ledger into this installation. You will sign in with the owner login from that backup."));
            var restore = Row();
            restore.Controls.Add(ActionButton("Choose backup ZIP…", delegate {
                using (var picker = new OpenFileDialog { Filter = "Dueframe backups (*.zip)|*.zip", CheckFileExists = true })
                    if (picker.ShowDialog(this) == DialogResult.OK) { backup = picker.FileName; backupName.Text = Path.GetFileName(backup); }
            }));
            restore.Controls.Add(ActionButton("Clear selection", delegate { ClearBackup(); }));
            backupName = new Label { AutoEllipsis = true, Width = 290, Height = 31, TextAlign = ContentAlignment.MiddleLeft,
                Text = "Start with an empty ledger", Margin = new Padding(5, 2, 0, 0) };
            restore.Controls.Add(backupName);
            page.Controls.Add(restore);

            var launch = Row();
            var setup = ActionButton("Set up Dueframe", async delegate { await Work(Install); });
            setup.BackColor = Color.FromArgb(36, 73, 107);
            setup.ForeColor = Color.White;
            setup.FlatStyle = FlatStyle.Flat;
            launch.Controls.Add(setup);
            open = ActionButton("Open Dueframe", delegate { OpenExternal(() => OpenUrl(engine.Url())); });
            launch.Controls.Add(open);
            phone = ActionButton("Connect a phone…", delegate { ShowPhone(); });
            launch.Controls.Add(phone);
            page.Controls.Add(launch);

            status = new Label { Width = 654, Height = 64, Text = "When setup is ready, sign in on this PC. You can connect an Android phone later.",
                ForeColor = Color.FromArgb(40, 63, 86), Margin = new Padding(0, 5, 0, 3), AutoEllipsis = true };
            page.Controls.Add(status);
            var guide = new LinkLabel { Text = "Open the installation and troubleshooting guide", AutoSize = true };
            guide.LinkClicked += delegate { OpenExternal(() => OpenUrl(SetupEngine.Guide)); };
            page.Controls.Add(guide);
            open.Enabled = phone.Enabled = false;
            AcceptButton = setup;
            if (!capture) Shown += async delegate { await Resume(); };
        }

        private static FlowLayoutPanel Row()
        {
            return new FlowLayoutPanel { Width = 660, AutoSize = true, WrapContents = false, Margin = new Padding(0, 1, 0, 5) };
        }

        private static Label Heading(string text, float size)
        {
            return new Label { Text = text, AutoSize = true, Font = new Font("Segoe UI Semibold", size),
                ForeColor = Color.FromArgb(21, 42, 62), Margin = new Padding(0, 7, 0, 3) };
        }

        private static Label Copy(string text)
        {
            return new Label { Text = text, AutoSize = true, MaximumSize = new Size(654, 0), Margin = new Padding(0, 0, 0, 6) };
        }

        private static Button ButtonFor(string text, EventHandler handler)
        {
            var button = new Button { Text = text, AutoSize = true, MinimumSize = new Size(114, 33), Margin = new Padding(0, 2, 8, 2) };
            button.Click += handler;
            return button;
        }

        private Button ActionButton(string text, EventHandler handler)
        {
            var button = ButtonFor(text, handler);
            actions.Add(button);
            return button;
        }

        private void SetStatus(string text) { status.Text = text; }
        private void PostStatus(string text)
        {
            if (!IsDisposed) BeginInvoke(new Action(() => SetStatus(text)));
        }

        private void ClearBackup() { backup = null; backupName.Text = "Start with an empty ledger"; }

        private void SetReady()
        {
            open.Enabled = phone.Enabled = true;
            SetStatus("Dueframe is ready at " + engine.Url() + " Sign in on this PC before connecting a phone.");
        }

        private async Task Resume()
        {
            try { engine.ReadConfig(); }
            catch (Exception error) { SetStatus(error.Message); return; }
            await Work(async delegate {
                if (engine.Config == null || !File.Exists(engine.Certificate))
                {
                    SetStatus("Checking Docker Desktop and WSL on this PC.");
                    SetStatus(await Task.Run(() => SetupEngine.NextPrerequisite()));
                    return;
                }
                SetStatus("Checking your existing Dueframe installation.");
                var ready = await Task.Run(() => engine.IsReady());
                if (ready) SetReady();
                else SetStatus("Select Set up Dueframe to continue or restart your installation.");
            });
        }

        private async Task Work(Func<Task> operation)
        {
            if (busy) return;
            busy = true;
            UseWaitCursor = true;
            var enabled = actions.ConvertAll(button => button.Enabled);
            foreach (var button in actions) button.Enabled = false;
            try { await operation(); }
            catch (Exception error)
            {
                SetStatus("Setup paused. Check the message and retry the step when ready.");
                MessageBox.Show(this, error.Message, "Dueframe Setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            finally
            {
                for (int index = 0; index < actions.Count; index++) actions[index].Enabled |= enabled[index];
                UseWaitCursor = false;
                busy = false;
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs args)
        {
            if (busy && args.CloseReason == CloseReason.UserClosing)
            {
                args.Cancel = true;
                SetStatus("Wait for this step to finish before closing Dueframe Setup.");
            }
            base.OnFormClosing(args);
        }

        private async Task Install()
        {
            var selectedBackup = backup;
            SetStatus("Checking Docker Desktop on this PC.");
            var state = await Task.Run(() => engine.PrepareInstallation(selectedBackup, PostStatus));
            ClearBackup();
            if (!engine.HasTrust())
            {
                using (var trust = TrustDialog(engine.Fingerprint()))
                    if (trust.ShowDialog(this) != DialogResult.OK)
                    {
                        SetStatus("Local HTTPS is ready to approve. Select Set up Dueframe when you're ready.");
                        return;
                    }
                engine.TrustCertificate();
            }
            await Task.Run(() => engine.CheckHttps());
            if (state == "needs-owner")
            {
                using (var owner = new OwnerWindow())
                {
                    while (owner.ShowDialog(this) == DialogResult.OK)
                    {
                        try
                        {
                            var username = owner.Username;
                            var password = owner.Password;
                            await Task.Run(() => engine.CreateOwner(username, password));
                            state = "ready";
                            break;
                        }
                        catch (InvalidOperationException error)
                        {
                            MessageBox.Show(this, error.Message, "Create the owner login");
                        }
                    }
                }
            }
            if (state != "ready")
            {
                SetStatus("Select Set up Dueframe again when you're ready to create your owner login.");
                return;
            }
            engine.AddShortcut();
            SetReady();
            OpenUrl(engine.Url());
        }

        private static void OpenUrl(string url) { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }

        private void OpenExternal(Action openExternal)
        {
            try { openExternal(); }
            catch (Exception error) { MessageBox.Show(this, error.Message, "Dueframe Setup"); }
        }

        private void ShowPhone()
        {
            using (var dialog = new PhoneWindow(engine)) dialog.ShowDialog(this);
        }

        private static Form TrustDialog(string fingerprint)
        {
            var dialog = Dialog("Approve HTTPS on this PC", 355);
            var page = (FlowLayoutPanel)dialog.Controls[0];
            page.Controls.Add(Heading("Trust this Dueframe certificate?", 16));
            page.Controls.Add(Copy("Dueframe made a certificate authority for this installation. Approving it adds it to your Windows account's trusted roots. It allows your browser to verify Dueframe over HTTPS."));
            page.Controls.Add(Copy("SHA-256 certificate fingerprint"));
            var fingerprintBox = new TextBox { Text = fingerprint, Width = 650, ReadOnly = true, Font = new Font("Consolas", 10) };
            page.Controls.Add(fingerprintBox);
            page.Controls.Add(Copy("Keep the certificate authority's private key in Docker. Only share dueframe-root.crt with devices you want to connect."));
            var buttons = Row();
            var trust = ButtonFor("Trust certificate", delegate { dialog.DialogResult = DialogResult.OK; });
            var cancel = ButtonFor("Cancel", delegate { dialog.DialogResult = DialogResult.Cancel; });
            buttons.Controls.Add(trust);
            buttons.Controls.Add(cancel);
            page.Controls.Add(buttons);
            dialog.CancelButton = cancel;
            return dialog;
        }

        private static Form Dialog(string title, int height)
        {
            var form = new Form { Text = title, ClientSize = new Size(704, height), StartPosition = FormStartPosition.CenterParent,
                Font = new Font("Segoe UI", 10), BackColor = Color.White, FormBorderStyle = FormBorderStyle.FixedDialog,
                MinimizeBox = false, MaximizeBox = false, AutoScaleMode = AutoScaleMode.Dpi };
            form.Controls.Add(new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, WrapContents = false,
                Dock = DockStyle.Fill, AutoScroll = true, Padding = new Padding(22, 14, 22, 14) });
            return form;
        }

        private sealed class OwnerWindow : Form
        {
            private readonly TextBox user = new TextBox { Width = 380, MaxLength = 150, Text = "owner" };
            private readonly TextBox password = new TextBox { Width = 380, UseSystemPasswordChar = true, MaxLength = 1024 };
            private readonly TextBox confirmation = new TextBox { Width = 380, UseSystemPasswordChar = true, MaxLength = 1024 };
            internal string Username { get { return user.Text.Trim(); } }
            internal string Password { get { return password.Text; } }

            internal OwnerWindow()
            {
                Text = "Create the owner login";
                ClientSize = new Size(460, 300);
                StartPosition = FormStartPosition.CenterParent;
                Font = new Font("Segoe UI", 10);
                BackColor = Color.White;
                FormBorderStyle = FormBorderStyle.FixedDialog;
                MaximizeBox = MinimizeBox = false;
                var page = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                    WrapContents = false, Padding = new Padding(20, 12, 20, 12) };
                Controls.Add(page);
                page.Controls.Add(Heading("Create the owner login", 16));
                page.Controls.Add(Copy("Username"));
                page.Controls.Add(user);
                page.Controls.Add(Copy("Password"));
                page.Controls.Add(password);
                page.Controls.Add(Copy("Confirm password"));
                page.Controls.Add(confirmation);
                var buttons = Row();
                buttons.Width = 410;
                var create = ButtonFor("Create login", delegate {
                    if (Username.Length == 0 || Password.Length == 0 || Password != confirmation.Text)
                        MessageBox.Show(this, "Enter a username and matching passwords.", Text);
                    else DialogResult = DialogResult.OK;
                });
                var cancel = ButtonFor("Cancel", delegate { DialogResult = DialogResult.Cancel; });
                buttons.Controls.Add(create);
                buttons.Controls.Add(cancel);
                page.Controls.Add(buttons);
                AcceptButton = create;
                CancelButton = cancel;
            }
        }

        private sealed class PhoneWindow : Form
        {
            private readonly SetupEngine engine;
            private readonly Label outcome;
            private readonly ComboBox networks;
            private readonly TextBox address;
            private readonly Button connect;
            private readonly Button disconnect;
            private bool busy;

            internal PhoneWindow(SetupEngine engine, bool sample = false)
            {
                this.engine = engine;
                Text = "Connect a phone";
                ClientSize = new Size(705, 535);
                StartPosition = FormStartPosition.CenterParent;
                Font = new Font("Segoe UI", 10);
                BackColor = Color.White;
                var page = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                    WrapContents = false, AutoScroll = true, Padding = new Padding(22, 14, 22, 14) };
                Controls.Add(page);
                page.Controls.Add(Heading("Connect a phone", 19));
                page.Controls.Add(Copy("Sign in on the PC first. Connect the phone to the same home Wi-Fi, then choose that network below. Use your router's address reservation to keep the PC's address stable."));
                networks = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = 655 };
                var choices = sample ? new List<NetworkChoice> { new NetworkChoice { Name = "Home Wi-Fi", Address = "192.168.1.25" } } : SetupEngine.HomeNetworks();
                foreach (var choice in choices) networks.Items.Add(choice);
                if (networks.Items.Count > 0) networks.SelectedIndex = 0;
                page.Controls.Add(networks);
                var buttons = Row();
                connect = ButtonFor("Enable phone access", async delegate { await Apply(networks.SelectedItem as NetworkChoice); });
                connect.Enabled = networks.Items.Count > 0;
                disconnect = ButtonFor("Turn off phone access", async delegate { await Apply(null); });
                buttons.Controls.Add(connect);
                buttons.Controls.Add(disconnect);
                page.Controls.Add(buttons);
                address = new TextBox { ReadOnly = true, Width = 655 };
                page.Controls.Add(address);
                page.Controls.Add(Heading("On your Android phone", 13));
                page.Controls.Add(Copy("Copy dueframe-root.crt to your phone over USB. In Android Settings, search for Install a certificate, choose CA certificate, and select the file. After approving it, open the address above in Chrome and sign in."));
                var files = Row();
                files.Controls.Add(ButtonFor("Show certificate file", delegate {
                    if (engine != null) Process.Start("explorer.exe", "/select," + SetupEngine.Quote(engine.Certificate));
                }));
                files.Controls.Add(ButtonFor("Copy web address", delegate { if (address.Text.Length > 0) Clipboard.SetText(address.Text); }));
                page.Controls.Add(files);
                page.Controls.Add(Copy("If Chrome can't connect, open the guide for a Private-network firewall rule and help with guest Wi-Fi. Keep router port forwarding disabled."));
                var guide = new LinkLabel { Text = "Open the phone setup guide", AutoSize = true };
                guide.LinkClicked += delegate { OpenUrl(SetupEngine.Guide + "#connect-an-android-phone"); };
                page.Controls.Add(guide);
                this.outcome = new Label { Width = 650, Height = 55 };
                page.Controls.Add(this.outcome);
                if (sample) { address.Text = "https://192.168.1.25:8843/"; disconnect.Enabled = true; }
                else UpdateAddress();
            }

            private void UpdateAddress()
            {
                disconnect.Enabled = !string.IsNullOrEmpty(engine.Config.PhoneAddress);
                address.Text = disconnect.Enabled ? engine.Url(engine.Config.PhoneAddress) : "";
                if (networks.Items.Count == 0) outcome.Text = "Connect this PC to your home Wi-Fi or Ethernet, then reopen this window.";
            }

            private async Task Apply(NetworkChoice choice)
            {
                if (busy) return;
                busy = true;
                connect.Enabled = disconnect.Enabled = networks.Enabled = false;
                outcome.Text = "Applying the home network settings. This can take a moment.";
                try
                {
                    await Task.Run(() => engine.ConnectPhone(choice));
                    outcome.Text = choice == null ? "Phone access is off." : "Open the address above on your phone after installing the certificate.";
                }
                catch (Exception error)
                {
                    outcome.Text = "Phone setup paused. Check the message and retry when ready.";
                    MessageBox.Show(this, error.Message, Text);
                }
                finally
                {
                    UpdateAddress();
                    networks.Enabled = true;
                    connect.Enabled = networks.Items.Count > 0;
                    busy = false;
                }
            }

            protected override void OnFormClosing(FormClosingEventArgs args)
            {
                if (busy && args.CloseReason == CloseReason.UserClosing) args.Cancel = true;
                base.OnFormClosing(args);
            }
        }

        internal static void CaptureGuide(string directory)
        {
            Directory.CreateDirectory(directory);
            using (var wizard = new SetupWindow(true)) SaveScreenshot(wizard, directory, "setup.png");
            using (var trust = TrustDialog("B4C6AD15C83BE23AC039E494F1B0248F2DA57437D4DDB35FBF829A6FD56B1E90"))
                SaveScreenshot(trust, directory, "certificate.png");
            using (var owner = new OwnerWindow()) SaveScreenshot(owner, directory, "owner.png");
            using (var phone = new PhoneWindow(null, true)) SaveScreenshot(phone, directory, "phone.png");
        }

        private static void SaveScreenshot(Form form, string directory, string name)
        {
            const int extendedStyle = -20;
            const int noActivate = 0x08000000;
            form.ShowInTaskbar = false;
            form.StartPosition = FormStartPosition.Manual;
            form.Location = new Point(SystemInformation.VirtualScreen.Left - form.Width - 100,
                SystemInformation.VirtualScreen.Top - form.Height - 100);
            SetWindowLong(form.Handle, extendedStyle, GetWindowLong(form.Handle, extendedStyle) | noActivate);
            form.Show();
            form.PerformLayout();
            using (var bitmap = new Bitmap(form.Width, form.Height))
            {
                form.DrawToBitmap(bitmap, new Rectangle(Point.Empty, bitmap.Size));
                bitmap.Save(Path.Combine(directory, name));
            }
            form.Hide();
        }

        [DllImport("user32.dll")]
        private static extern int GetWindowLong(IntPtr window, int index);

        [DllImport("user32.dll")]
        private static extern int SetWindowLong(IntPtr window, int index, int value);
    }
}
