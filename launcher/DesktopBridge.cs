// Windows .NET Framework CLI entry point, limited to this Desktop launch.
// Preserve the app's original stdio streams, environment and working directory.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

class DesktopBridge {
    // Desktop can register this CLI for helper processes which do not inherit
    // the launcher's private environment. Resolve the current user's installed
    // package without using PATH, editing config.toml, or starting Desktop.
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int GetPackagesByPackageFamily(string family, ref uint count,
        [Out] IntPtr[] names, ref uint length, IntPtr buffer);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int GetPackagePathByFullName(string name, ref uint length, StringBuilder path);
    static string InstalledCli() {
        const string family = "OpenAI.Codex_2p2nqsd0c76g0";
        const int more = 122;
        uint count = 0, length = 0;
        if (GetPackagesByPackageFamily(family, ref count, null, ref length, IntPtr.Zero) != more ||
            count == 0 || count > 128 || length > 65536) return null;
        var names = new IntPtr[count];
        var buffer = Marshal.AllocHGlobal(checked((int)length * 2));
        try {
            if (GetPackagesByPackageFamily(family, ref count, names, ref length, buffer) != 0) return null;
            string matched = null;
            for (int i = 0; i < count; i++) {
                var name = Marshal.PtrToStringUni(names[i]);
                if (!name.StartsWith("OpenAI.Codex_", StringComparison.OrdinalIgnoreCase) ||
                    !name.EndsWith("__2p2nqsd0c76g0", StringComparison.OrdinalIgnoreCase)) continue;
                uint n = 0;
                if (GetPackagePathByFullName(name, ref n, null) != more || n > 32768) continue;
                var path = new StringBuilder((int)n);
                if (GetPackagePathByFullName(name, ref n, path) != 0) continue;
                var candidate = Path.Combine(path.ToString(), "app", "resources", "codex.exe");
                if (!File.Exists(candidate)) continue;
                if (matched != null) return null;
                matched = candidate;
            }
            return matched;
        } finally { Marshal.FreeHGlobal(buffer); }
    }

    static Thread Pump(Stream src, Stream dst, bool close) {
        var thread = new Thread(delegate() {
            try {
                var buffer = new byte[32768];
                int n;
                while ((n = src.Read(buffer, 0, buffer.Length)) > 0) {
                    dst.Write(buffer, 0, n);
                    dst.Flush();
                }
            } catch(IOException) {} catch(ObjectDisposedException) {}
            finally { if (close) try { dst.Close(); } catch(IOException) {} }
        });
        thread.IsBackground = true;
        thread.Start();
        return thread;
    }
    static string Quote(string value) {
        var b = new StringBuilder("\"");
        int slashes = 0;
        foreach (var ch in value) {
            if (ch == '\\') { slashes++; continue; }
            if (ch == '"') b.Append('\\', slashes + 1);
            b.Append('\\', slashes).Append(ch);
            slashes = 0;
        }
        return b.Append('\\', 2 * slashes).Append('"').ToString();
    }
    static int Main(string[] args) {
        try {
            var exe = Environment.GetEnvironmentVariable("MOBILE_CLI_EXE");
            var python = Environment.GetEnvironmentVariable("MOBILE_PYTHON");
            var s = new ProcessStartInfo();
            s.UseShellExecute = false;
            s.RedirectStandardInput = s.RedirectStandardOutput = s.RedirectStandardError = true;
            s.CreateNoWindow = true;
            s.WorkingDirectory = Environment.CurrentDirectory;
            int index = Array.IndexOf(args, "app-server");
            bool host = index >= 0 && Array.IndexOf(args, "--analytics-default-enabled") >= 0;
            foreach (var flag in new [] {"--print-startup-config","--startup-oauth","--startup-sign-out",
                                         "--listen","--help","--version","--stdio"})
                if (Array.IndexOf(args,flag) >= 0) host = false;
            if (host) {
                if (!File.Exists(exe) || !File.Exists(python)) return 71;
            } else if (!File.Exists(exe)) {
                exe = InstalledCli();
                if (!File.Exists(exe)) return 71;
            }
            string original = String.Join(" ", Array.ConvertAll(args, Quote));
            string script = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "desktop_host.py");
            s.FileName = host ? python : exe;
            s.Arguments = host ? "-E -s -B -X utf8 " + Quote(script) + " " + original : original;
            s.EnvironmentVariables["CODEX_CLI_PATH"] = exe;
            s.EnvironmentVariables["CODEX_APP_RUNTIME_CLI_PATH"] = exe;
            using (var process = Process.Start(s)) {
                Pump(Console.OpenStandardInput(),process.StandardInput.BaseStream,true);
                var output = Pump(process.StandardOutput.BaseStream,Console.OpenStandardOutput(),false);
                var errors = Pump(process.StandardError.BaseStream,Console.OpenStandardError(),false);
                process.WaitForExit();
                output.Join(3000);
                errors.Join(3000);
                return process.ExitCode;
            }
        } catch { return 72; }
    }
}
