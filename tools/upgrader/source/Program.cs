// SPDX-License-Identifier: LGPL-2.1-or-later
using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Windows.Forms;

namespace FreeWorksUpgrader
{
    static class Program
    {
        [System.Runtime.InteropServices.DllImport("kernel32.dll")]
        static extern bool AttachConsole(int pid);

        public static string LogPath = Path.Combine(Path.GetTempPath(), "FreeWorks-Upgrader.log");

        [STAThread]
        static int Main(string[] args)
        {
            // long paths (FreeWorks has deep folders; a .exe.config would carry these too, but the program ships alone)
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            Core.Log = s => { try { File.AppendAllText(LogPath, DateTime.Now.ToString("s") + " " + s + Environment.NewLine); } catch { } };
            string root = null;
            bool cli = false, yes = false, rollback = false, list = false, ignoreRunning = false;
            for (int i = 0; i < args.Length; i++)
            {
                switch (args[i])
                {
                    case "--cli": cli = true; break;
                    case "--yes": yes = true; break;
                    case "--list": list = true; break;
                    case "--rollback": rollback = true; break;
                    case "--root": root = args[++i]; break;
                    case "--api": Core.Api = args[++i].TrimEnd('/'); Core.TestServer = true; break;   // isolated tests
                    case "--ignore-running": ignoreRunning = true; break;                               // isolated tests
                    case "--log": LogPath = args[++i]; break;
                }
            }
            root = root ?? Core.DefaultRoot();
            Core.Log("start root=" + root + " api=" + Core.Api + " args=" + string.Join(" ", args));
            if (!cli)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new MainForm(root, ignoreRunning));
                return 0;
            }
            try { if (Environment.OSVersion.Platform == PlatformID.Win32NT) AttachConsole(-1); } catch { }
            return RunCli(root, yes, rollback, list, ignoreRunning);
        }

        static int RunCli(string root, bool yes, bool rollback, bool list, bool ignoreRunning)
        {
            try
            {
                var found = Core.Find(root);
                foreach (var f in found)
                    Console.WriteLine("FOUND " + f.Folder + " version=" + (f.Version == "" ? "?" : f.Version) + (f.Git ? " git" : ""));
                if (found.Count == 0) { Console.WriteLine("NONE no FreeWorks add-on found under " + root); return 3; }
                if (list) return 0;
                if (!ignoreRunning && Core.FreeCadRunning()) { Console.WriteLine("RUNNING close FreeCAD first"); return 4; }
                if (rollback)
                {
                    int bad = 0;
                    foreach (var f in found.Where(x => !x.Git))
                    {
                        if (Core.Backups(f.UserData).Count == 0) { Console.WriteLine("NO-BACKUP " + f.Folder); continue; }
                        try { Console.WriteLine("ROLLBACK " + f.Folder + " <- " + Core.RollBack(f)); }
                        catch (UpgradeError e) { bad++; Console.WriteLine("FAILED " + f.Folder + " " + e.Message); Core.Log("rollback " + f.Folder + ": " + e.Message); }
                    }
                    return bad > 0 ? 2 : 0;
                }
                var r = Core.Latest();
                Console.WriteLine("LATEST " + r.Version);
                var todo = found.Where(f => !f.Git && Core.Compare(f.Version, r.Version) < 0).ToList();
                foreach (var f in found.Where(x => x.Git)) Console.WriteLine("SKIP-GIT " + f.Folder);
                foreach (var f in found.Where(x => !x.Git && Core.Compare(x.Version, r.Version) >= 0)) Console.WriteLine("UP-TO-DATE " + f.Folder);
                if (todo.Count == 0) return 0;
                if (!yes) { Console.WriteLine("ASK run again with --yes to upgrade " + todo.Count); return 0; }
                var work = Path.Combine(Path.GetTempPath(), "FreeWorks-Upgrader-" + Core.Stamp());
                try
                {
                    var unpacked = Core.Fetch(r, work, s => Console.WriteLine("STATUS " + s), null, null);
                    int bad = 0;
                    foreach (var f in todo)
                    {
                        try
                        {
                            var b = Core.Apply(f, unpacked);
                            Console.WriteLine("UPGRADED " + f.Folder + " " + f.Version + " -> " + r.Version + " backup=" + b);
                        }
                        catch (Exception e)     // one install failing doesn't hide what was done for the others
                        {
                            bad++;
                            var m = e is UpgradeError ? e.Message : e.GetType().Name + ": " + e.Message;
                            Console.WriteLine("FAILED " + f.Folder + " " + m);
                            Core.Log("apply " + f.Folder + ": " + e);
                        }
                    }
                    return bad > 0 ? 2 : 0;
                }
                finally { try { if (Directory.Exists(work)) Directory.Delete(work, true); } catch { } }
            }
            catch (UpgradeError e) { Console.WriteLine("ERROR " + e.Message); Core.Log("error " + e.Message); return 2; }
            catch (Exception e) { Console.WriteLine("ERROR " + e); Core.Log("error " + e); return 1; }
        }
    }
}
