using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

sealed class Desktop : Form
{
    const string Token = "HEARTS2LINE_GITHUB_TOKEN";
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    readonly WebView2 view = new WebView2 { Dock = DockStyle.Fill };
    readonly ToolStrip bar = new ToolStrip { GripStyle = ToolStripGripStyle.Hidden, Padding = new Padding(7,5,7,5) };
    readonly ToolStripButton login = new ToolStripButton("账号登录");
    readonly ToolStripLabel status = new ToolStripLabel("正在启动…");
    readonly Process service = new Process();
    readonly bool test;
    readonly string home, settings;
    string url, browser, since, encrypted, inherited, startupError;
    bool finished, started, loginActive, closing, tested;

    [STAThread]
    static int Main(string[] args)
    {
        bool test = args.Length == 1 && args[0] == "--self-test";
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var instance = new Mutex(false, test ? null : @"Local\Hearts2Line.Desktop"))
        {
            try {
                if (!instance.WaitOne(0)) {
                    MessageBox.Show("桌面版已在运行，请切回原窗口。", "Hearts2Line");
                    return 1;
                }
            } catch (AbandonedMutexException) {}
            try {
                using (var window = new Desktop(test)) {
                    Application.Run(window);
                    if (test && !window.tested) return 1;
                }
                return Environment.ExitCode;
            } catch (Exception ex) {
                if (test) Console.Error.WriteLine(ex.GetType().Name);
                else MessageBox.Show("无法启动。请确认已完整解压并安装 Microsoft Edge WebView2 运行时。", "Hearts2Line");
                return 1;
            }
        }
    }

    Desktop(bool offline)
    {
        test = offline;
        home = test ? Path.Combine(Path.GetTempPath(), "H2L-" + Guid.NewGuid().ToString("N"))
                    : Environment.GetEnvironmentVariable("HEARTS2LINE_HOME") ?? Path.Combine(Local, "Hearts2Line");
        Directory.CreateDirectory(home);
        settings = Path.Combine(home, "desktop.cfg");
        inherited = test ? null : Environment.GetEnvironmentVariable(Token);
        Environment.SetEnvironmentVariable(Token, null);
        var config = File.Exists(settings) ? File.ReadAllLines(settings) : new string[0];
        browser = config.Length >= 1 ? config[0] : Environment.GetEnvironmentVariable("HEARTS2LINE_BROWSER");
        if (browser != "chrome" && browser != "msedge")
            browser = File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                @"Google\Chrome\Application\chrome.exe")) || File.Exists(Path.Combine(Local, @"Google\Chrome\Application\chrome.exe"))
                ? "chrome" : "msedge";
        since = config.Length >= 2 ? config[1] : Environment.GetEnvironmentVariable("HEARTS2LINE_CHECK_SINCE");
        DateTime date;
        if (!DateTime.TryParse(since, out date)) since = "2026-12-01";
        encrypted = config.Length >= 3 ? config[2] : "";
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Text = "Hearts2Line  ·  Ian";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1210, 850);
        MinimumSize = new Size(520, 480);
        if (test) { Opacity = 0; ShowInTaskbar = false; }
        bar.Font = new Font("Microsoft YaHei UI", 9);
        bar.Items.Add(login);
        bar.Items.Add("设置", null, (s,e) => Configure());
        bar.Items.Add("刷新阅读页", null, (s,e) => { if (url != null) view.Source = new Uri(url); });
        bar.Items.Add(new ToolStripSeparator());
        bar.Items.Add(status);
        login.Click += (s,e) => {
            loginActive = true;
            view.Enabled = false;
            login.Enabled = false;
            status.Text = "正在打开专用浏览器…";
            Send("login");
        };
        bar.Enabled = false;
        Controls.Add(view);
        Controls.Add(bar);
        ResumeLayout(true);
        Load += (s,e) => {
            var area = Screen.FromControl(this).WorkingArea;
            if (Width > area.Width || Height > area.Height) WindowState = FormWindowState.Maximized;
        };
        Shown += async (s,e) => await Start();
        FormClosing += OnExit;
    }

    static string Encode(string value)
    {
        return Convert.ToBase64String(ProtectedData.Protect(Encoding.UTF8.GetBytes(value), null, DataProtectionScope.CurrentUser));
    }
    static string Decode(string value)
    {
        return Encoding.UTF8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(value), null, DataProtectionScope.CurrentUser));
    }
    void Configure()
    {
        using (var dialog = new Form { Text = "设置 · 重启后生效", ClientSize = new Size(420, 280),
                FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
                MaximizeBox = false, MinimizeBox = false, Font = bar.Font })
        {
            dialog.SuspendLayout();
            dialog.AutoScaleDimensions = new SizeF(96, 96);
            dialog.AutoScaleMode = AutoScaleMode.Dpi;
            var channel = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Left = 160, Top = 16, Width = 233 };
            channel.Items.AddRange(new object[] { "Google Chrome", "Microsoft Edge" });
            channel.SelectedIndex = browser == "msedge" ? 1 : 0;
            var date = new DateTimePicker { Left = 160, Top = 57, Width = 233, Value = DateTime.Parse(since),
                                            Format = DateTimePickerFormat.Custom, CustomFormat = "yyyy-MM-dd" };
            var secret = new TextBox { Left = 23, Top = 139, Width = 370, UseSystemPasswordChar = true };
            var clear = new CheckBox { Text = "清除桌面版保存的凭据", Left = 23, Top = 172, AutoSize = true };
            var save = new Button { Text = "保存", Left = 292, Top = 220, Size = new Size(100, 35), DialogResult = DialogResult.OK };
            dialog.Controls.AddRange(new Control[] { channel, date, secret, clear, save,
                new Label { Text = "登录与采集浏览器", Left = 22, Top = 19, AutoSize = true },
                new Label { Text = "最早检查日期", Left = 22, Top = 61, AutoSize = true },
                new Label { Text = "GitHub 写入令牌（留空不变，仅本机当前用户可解密）", Left = 22, Top = 111, AutoSize = true } });
            dialog.ResumeLayout(true);
            if (test) {
                dialog.Opacity = 0;
                dialog.ShowInTaskbar = false;
                dialog.Show(this);
                try {
                    VerifyDpi(dialog);
                    foreach (Control control in dialog.Controls)
                        if (!dialog.ClientRectangle.Contains(control.Bounds))
                            throw new Exception("Clipped settings: " + control.GetType().Name);
                    if (secret.Bottom > clear.Top || clear.Bottom > save.Top)
                        throw new Exception("Overlapping settings");
                } finally { dialog.Close(); }
                return;
            }
            if (dialog.ShowDialog(this) != DialogResult.OK) return;
            try {
                var next = clear.Checked ? "" : secret.Text.Trim() == "" ? encrypted : Encode(secret.Text.Trim());
                var values = new[] { channel.SelectedIndex == 0 ? "chrome" : "msedge", date.Value.ToString("yyyy-MM-dd"), next };
                var temp = settings + ".tmp";
                File.WriteAllLines(temp, values);
                if (File.Exists(settings)) File.Replace(temp, settings, null); else File.Move(temp, settings);
                browser = values[0]; since = values[1]; encrypted = values[2];
                MessageBox.Show(this, "设置已保存，重启后生效。更换浏览器后请重新登录。", Text);
            } catch { MessageBox.Show(this, "无法保存设置，请检查用户目录权限。", Text); }
        }
    }

    async Task Start()
    {
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(home, "reader-webview"));
            await view.EnsureCoreWebView2Async(env);
            var web = view.CoreWebView2;
            web.Settings.AreDefaultContextMenusEnabled = false;
            web.Settings.AreDevToolsEnabled = false;
            web.NavigationStarting += (s,e) => { if (url == null || !e.Uri.StartsWith(url, StringComparison.Ordinal)) e.Cancel = true; };
            web.NewWindowRequested += (s,e) => {
                e.Handled = true;
                Uri target;
                if (!test && e.IsUserInitiated && Uri.TryCreate(e.Uri, UriKind.Absolute, out target)
                    && target.Scheme == "https" && target.Host == "weverse.io") {
                    try { Process.Start(target.AbsoluteUri); } catch { status.Text = "无法打开外部链接"; }
                }
            };
            var psi = new ProcessStartInfo(Path.Combine(Root, @"python\python.exe"),
                "-I -B -u src\\hearts2line_desktop.py" + (test ? " --self-test" : "")) {
                WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true };
            var vars = psi.EnvironmentVariables;
            vars["HEARTS2LINE_HOME"] = home;
            vars["HEARTS2LINE_BROWSER"] = browser;
            vars["HEARTS2LINE_CHECK_SINCE"] = test ? "2026-12-01" : since;
            vars["HEARTS2LINE_NODE"] = Path.Combine(Root, @"node\bin\node.exe");
            vars["HEARTS2LINE_PLAYWRIGHT"] = Path.Combine(Root, @"node\node_modules\playwright");
            vars["HEARTS2LINE_PROFILE"] = Path.Combine(home, browser == "chrome" ? "browser-profile" : "edge-profile");
            vars.Remove("NODE_OPTIONS");
            vars.Remove("NODE_PATH");
            if (!String.IsNullOrEmpty(inherited)) vars[Token] = inherited;
            else if (!String.IsNullOrEmpty(encrypted)) {
                try { vars[Token] = Decode(encrypted); }
                catch { MessageBox.Show(this, "本机无法解密写入凭据，请在设置中重新输入。", Text); }
            }
            service.StartInfo = psi;
            service.OutputDataReceived += (s,e) => {
                if (e.Data != null && !IsDisposed) BeginInvoke(new Action(() => Receive(e.Data)));
            };
            service.Start();
            started = true;
            service.BeginErrorReadLine();
            service.BeginOutputReadLine();
            await Task.Run(() => service.WaitForExit());
            finished = true;
            if (service.ExitCode != 0 && !closing)
                Fail(startupError ?? ("本地服务意外结束（退出码 " + service.ExitCode + "）。请检查程序文件是否完整。"));
            else Close();
        } catch (Exception ex) { Fail("启动失败，请检查 WebView2 运行时和安装文件。" + ex.GetType().Name); }
    }

    void Send(string command)
    {
        try { service.StandardInput.WriteLine(command); }
        catch (IOException) { status.Text = "服务已停止"; }
    }
    void Fail(string message)
    {
        Environment.ExitCode = 1;
        if (test) Console.Error.WriteLine(message); else MessageBox.Show(this, message, Text);
        if (started && !service.HasExited) service.StandardInput.Close();
        else { finished = true; Close(); }
    }
    void OnExit(object sender, FormClosingEventArgs e)
    {
        if (finished || !started) return;
        e.Cancel = true;
        if (!closing) { closing = true; Send("quit"); }
    }
    void Receive(string message)
    {
        if (message.StartsWith("ready ")) {
            url = message.Substring(6);
            view.Source = new Uri(url);
            bar.Enabled = true;
            status.Text = "Ian · " + (browser == "chrome" ? "Chrome" : "Edge");
            if (test) Verify();
        } else if (message == "https-error") {
            startupError = "无法初始化 HTTPS。请检查随附的 Python 证书文件是否完整，或重新解压最新版便携包。";
        } else if (message == "invalid-port") {
            startupError = "HEARTS2LINE_CLOUD_PORT 无效，请清除该环境变量或使用 0 到 65535 的整数。";
        } else if (message == "port-error") {
            startupError = "本地阅读端口无法使用。请先在旧版页面退出服务，或检查 HEARTS2LINE_CLOUD_PORT。";
        } else if (message.StartsWith("confirm ")) {
            closing = false;
            if (!test && MessageBox.Show(this, "尚有未上传内容。放弃本轮数据并退出？", Text,
                MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes) {
                closing = true; Send("discard " + message.Substring(8));
            }
        } else if (message == "login-ready") {
            if (!test) MessageBox.Show(this, "请在专用浏览器登录 Weverse。看到 Ian 动态后，保持窗口打开，回到这里点确定保存会话。", Text);
            Send("save");
        } else {
            bool rejected = message == "busy" && !closing;
            closing = false;
            if (message.StartsWith("login-") || rejected) {
                loginActive = false;
                login.Enabled = view.Enabled = true;
            }
            if (message == "login-saved") status.Text = "浏览器会话已保存";
            else if (message == "login-error") status.Text = "登录未完成，请检查浏览器安装和专用窗口";
            else status.Text = "任务仍在进行或状态有变化，请稍后再试";
            if (test && message != "login-saved") Fail(message);
        }
    }
    async Task WaitFor(string condition)
    {
        for (int i = 0; i < 200; i++) {
            if (await view.ExecuteScriptAsync("Boolean(" + condition + ")") == "true") return;
            await Task.Delay(100);
        }
        throw new TimeoutException(condition);
    }
    [DllImport("user32.dll")]
    static extern IntPtr GetWindowDpiAwarenessContext(IntPtr window);
    [DllImport("user32.dll")]
    static extern bool AreDpiAwarenessContextsEqual(IntPtr first, IntPtr second);
    [DllImport("user32.dll")]
    static extern uint GetDpiForWindow(IntPtr window);

    static void VerifyDpi(Control control)
    {
        var context = GetWindowDpiAwarenessContext(control.Handle);
        if (!AreDpiAwarenessContextsEqual(context, new IntPtr(-4)) ||
            GetDpiForWindow(control.Handle) != control.DeviceDpi)
            throw new Exception("Expected PerMonitorV2: " + control.GetType().Name);
    }

    async void Verify()
    {
        try {
            await WaitFor("document.querySelectorAll('input[name=list]:checked:not(:disabled)').length === 2");
            VerifyDpi(this);
            VerifyDpi(bar);
            VerifyDpi(view);
            // WebView2 handles monitor scaling. Applying it again as page zoom would double it.
            await WaitFor("Math.abs(devicePixelRatio * 96 - " + DeviceDpi + ") < 0.1 && " +
                          "Math.abs(innerWidth * devicePixelRatio - " + view.ClientSize.Width + ") <= 2");
            Console.WriteLine("PASS PerMonitorV2: {0} DPI, WebView2 DPR {1}", DeviceDpi,
                              await view.ExecuteScriptAsync("devicePixelRatio"));
            Configure();
            login.PerformClick();
            for (int i = 0; loginActive && i < 400; i++) await Task.Delay(100);
            if (loginActive || status.Text != "浏览器会话已保存") throw new Exception("login");
            await view.ExecuteScriptAsync("document.querySelector('form[action^=\"/sync\"] button').click()");
            await WaitFor("document.body.innerText.includes('Offline desktop fixture') && document.body.innerText.includes('已保存到 GitHub')");
            if (Decode(Encode("fixture")) != "fixture") throw new Exception("settings");
            tested = true;
            Console.WriteLine("PASS WebView2, local login persistence, simulated sync, settings");
            Close();
        } catch (Exception ex) { Fail(ex.Message); }
    }
}
