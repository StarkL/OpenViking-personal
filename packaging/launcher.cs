// OpenViking 个人版启动器
// 编译：csc /target:winexe /out:OpenViking.exe launcher.cs
// 作用：找到同目录 runtime\python\pythonw.exe，以 app\desktop.py 启动桌面壳（不弹终端窗口）
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace OpenVikingPersonal
{
    static class Launcher
    {
        [STAThread]
        static int Main(string[] args)
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            string pythonw = Path.Combine(exeDir, "runtime\\python\\pythonw.exe");
            if (!File.Exists(pythonw))
            {
                MessageBox.Show("未找到运行时：\n" + pythonw + "\n\n请重新安装 OpenViking 个人版。", "OpenViking 个人版",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            string desktop = Path.Combine(exeDir, "app\\desktop.py");
            if (!File.Exists(desktop))
            {
                MessageBox.Show("未找到应用文件：\n" + desktop + "\n\n请重新安装 OpenViking 个人版。", "OpenViking 个人版",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            string runtimeDir = Path.Combine(exeDir, "runtime");
            string pythonDir = Path.Combine(runtimeDir, "python");
            string nodeDir = Path.Combine(runtimeDir, "node");
            string binDir = Path.Combine(runtimeDir, "bin");

            var psi = new ProcessStartInfo();
            psi.FileName = pythonw;
            psi.Arguments = "\"" + desktop + "\"";
            psi.WorkingDirectory = exeDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            string oldPath = Environment.GetEnvironmentVariable("PATH") ?? "";
            psi.EnvironmentVariables["PATH"] = binDir + ";" + pythonDir + ";" + nodeDir + ";" + oldPath;
            psi.EnvironmentVariables["OV_PERSONAL_RUNTIME"] = runtimeDir;
            psi.EnvironmentVariables["PYTHONPATH"] = Path.Combine(exeDir, "app") + ";" + Path.Combine(pythonDir, "Lib\\site-packages");
            psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
            // 不读取用户级 site-packages，避免机器上已有的包掩盖或污染便携运行时
            psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            psi.EnvironmentVariables["LITELLM_LOCAL_MODEL_COST_MAP"] = "True";

            // 本机回环不走代理
            string noProxy = Environment.GetEnvironmentVariable("NO_PROXY") ?? "";
            if (noProxy.IndexOf("127.0.0.1", StringComparison.Ordinal) < 0)
                noProxy = noProxy.Length > 0 ? noProxy + ",127.0.0.1,localhost" : "127.0.0.1,localhost";
            psi.EnvironmentVariables["NO_PROXY"] = noProxy;
            psi.EnvironmentVariables["no_proxy"] = noProxy;

            try
            {
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show("启动失败：" + ex.Message, "OpenViking 个人版",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
