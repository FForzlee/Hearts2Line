using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Windows.Forms;

// This launcher only manages the runtime cache. The desktop host owns all user state.
static class SingleFile
{
    static readonly Assembly Bundle = Assembly.GetExecutingAssembly();

    static string Digest(Stream input)
    {
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(input)).Replace("-", "").ToLowerInvariant();
    }

    static bool Complete(string folder)
    {
        if (!Directory.Exists(folder)) return false;
        using (var files = new StreamReader(Bundle.GetManifestResourceStream("Files.txt"))) {
            string entry;
            while ((entry = files.ReadLine()) != null) {
                string path = Path.Combine(folder, entry.Substring(65));
                if (!File.Exists(path)) return false;
                using (var input = File.OpenRead(path))
                    if (Digest(input) != entry.Substring(0, 64)) return false;
            }
        }
        return true;
    }

    static string Prepare(string root)
    {
        string key;
        using (var inventory = Bundle.GetManifestResourceStream("Files.txt"))
            key = Digest(inventory);
        string folder = Path.Combine(root, key.Substring(0, 24));
        using (var gate = new Mutex(false, @"Local\Hearts2Line.Cache." + key)) {
            try {
                if (!gate.WaitOne(TimeSpan.FromSeconds(90))) throw new TimeoutException();
            } catch (AbandonedMutexException) {}
            try {
                if (!Complete(folder)) {
                    string stage = Path.Combine(root, "tmp-" + Guid.NewGuid().ToString("N"));
                    Directory.CreateDirectory(stage);
                    try {
                        using (var stream = Bundle.GetManifestResourceStream("Portable.zip"))
                        using (var archive = new ZipArchive(stream, ZipArchiveMode.Read))
                            archive.ExtractToDirectory(stage);
                        if (!Complete(stage)) throw new InvalidDataException("内置文件校验失败。");
                        if (Directory.Exists(folder))
                            Directory.Move(folder, folder + ".old-" + Guid.NewGuid().ToString("N"));
                        Directory.Move(stage, folder);
                    } finally {
                        if (Directory.Exists(stage)) Directory.Delete(stage, true);
                    }
                }
                return Path.Combine(folder, "Hearts2Line");
            } finally { gate.ReleaseMutex(); }
        }
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool test = args.Length == 1 && args[0] == "--self-test";
        try {
            string local = test ? Path.GetTempPath() :
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string app = Prepare(Path.Combine(local, "Hearts2Line-Cache"));
            var start = new ProcessStartInfo(Path.Combine(app, "Hearts2Line.exe"), test ? "--self-test" : "") {
                WorkingDirectory = app, UseShellExecute = false
            };
            using (var desktop = Process.Start(start)) {
                if (!test) return 0;
                desktop.WaitForExit();
                return desktop.ExitCode;
            }
        } catch (Exception error) {
            if (test) Console.Error.WriteLine(error);
            else MessageBox.Show("无法启动单文件版，请检查本机缓存目录的权限和可用空间。\n" +
                                 error.Message, "Hearts2Line");
            return 1;
        }
    }
}
