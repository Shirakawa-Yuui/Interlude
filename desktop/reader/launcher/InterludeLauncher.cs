using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace Interlude
{
    internal static class Program
    {
        [STAThread]
        private static int Main()
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory;
            string coreExe = Path.Combine(exeDir, "InterludeCore.exe");
            if (!File.Exists(coreExe))
            {
                MessageBox.Show(
                    "找不到 InterludeCore.exe。\n请重新解压完整安装包。",
                    "幕间", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }

            string runtime = Path.Combine(exeDir, "InterludeData");
            string tmp = Path.Combine(runtime, "tmp");
            try
            {
                Directory.CreateDirectory(Path.Combine(runtime, "electron"));
                Directory.CreateDirectory(tmp);
            }
            catch
            {
                // Electron 仍有系统临时目录等回退路径；这里不因目录创建失败而中止。
            }

            // 清掉从宿主继承的 ELECTRON_RUN_AS_NODE，避免 Electron 被当作 Node 启动而没有窗口。
            Environment.SetEnvironmentVariable("ELECTRON_RUN_AS_NODE", null);
            Environment.SetEnvironmentVariable("MUJIAN_USER_DATA_DIR", Path.Combine(runtime, "electron"));
            Environment.SetEnvironmentVariable("MUJIAN_READER_LOG", Path.Combine(runtime, "launch.log"));
            Environment.SetEnvironmentVariable("TMP", tmp);
            Environment.SetEnvironmentVariable("TEMP", tmp);
            Environment.SetEnvironmentVariable("TMPDIR", tmp);

            try
            {
                var start = new ProcessStartInfo
                {
                    FileName = coreExe,
                    Arguments = "--no-sandbox",
                    WorkingDirectory = exeDir,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };
                Process.Start(start);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "幕间启动失败。\n" + ex.Message,
                    "幕间", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
