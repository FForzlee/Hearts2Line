using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

static class Setup
{
    [STAThread]
    static int Main(string[] args)
    {
        bool test = args.Length == 1 && args[0] == "--self-test";
        string home = test ? Path.Combine(Path.GetTempPath(), "S-" + Guid.NewGuid().ToString("N").Substring(0,12))
                           : Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string programs = test ? home : Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        string root = Path.Combine(home, @"Programs\Hearts2Line");
        using (var gate = new Mutex(false, test ? null : @"Local\Hearts2Line.Desktop")) {
            try {
                try {
                    if (!gate.WaitOne(0)) throw new IOException("请先关闭 Hearts2Line 桌面版。");
                } catch (AbandonedMutexException) {}
                if (!test && MessageBox.Show("安装或更新 Hearts2Line 到当前用户目录？\n\n" + root +
                    "\n\n将在开始菜单添加快捷方式。现有设置、会话和进度将保留。", "Hearts2Line 安装",
                    MessageBoxButtons.OKCancel) != DialogResult.OK) return 0;
                Install(root, programs);
                if (test) {
                    string check = Path.Combine(home, "Hearts2Line", "desktop.cfg");
                    Directory.CreateDirectory(Path.GetDirectoryName(check));
                    File.WriteAllText(check, "keep");
                    Install(root, programs);
                    if (File.ReadAllText(check) != "keep") throw new IOException("settings");
                    Console.WriteLine(home);
                } else MessageBox.Show("安装完成，请从开始菜单打开 Hearts2Line。", "Hearts2Line");
                return 0;
            } catch (Exception e) {
                if (test) Console.Error.WriteLine(e.Message);
                else MessageBox.Show("安装未完成。\n" + e.Message, "Hearts2Line");
                return 1;
            }
        }
    }

    static void Install(string root, string programs)
    {
        // Switch the shortcut only after the new version is fully extracted.
        Directory.CreateDirectory(root);
        var stage = Path.Combine(root, "v-" + Guid.NewGuid().ToString("N").Substring(0,12));
        if (Directory.Exists(stage)) throw new IOException("请重新启动安装程序。");
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Portable.zip"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read)) zip.ExtractToDirectory(stage);
        var path = Path.Combine(stage, "Hearts2Line", "Hearts2Line.exe");
        if (!File.Exists(path)) throw new InvalidDataException("安装文件不完整。");
        var link = Path.Combine(programs, "Hearts2Line.lnk");
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic shortcut = shell.CreateShortcut(link);
        if (File.Exists(link) && !((string)shortcut.TargetPath).StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase))
            throw new IOException("开始菜单已有同名的其他快捷方式。");
        shortcut.TargetPath = path;
        shortcut.WorkingDirectory = Path.GetDirectoryName(path);
        shortcut.IconLocation = path + ",0";
        shortcut.Save();
        if (!File.Exists(link)) throw new IOException("无法创建开始菜单快捷方式。");
    }
}
