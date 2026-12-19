// SPDX-License-Identifier: LGPL-2.1-or-later
// FreeWorks Upgrader: one-time upgrade of a FreeWorks add-on (0.5.3 and older can't update themselves) to the
// latest release on GitHub (PlasticBuild/FreeWorks). Nothing but the add-on folder is touched: the old folder is
// moved to <FreeCAD user data>\FreeWorks-backups first, FreeCAD's settings and the user's documents are never read.
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace FreeWorksUpgrader
{
    public class UpgradeError : Exception { public UpgradeError(string m) : base(m) { } }

    public class Install
    {
        public string UserData;     // FreeCAD user data folder (%APPDATA%\FreeCAD\v26-3, ...)
        public string Folder;       // its Mod\FreeWorks
        public string Version;      // from package.xml, "" when unreadable
        public bool Git;            // installed with the Addon Manager using git
        public string Label { get { return UserData; } }
    }

    public class Release
    {
        public string Tag, Version, ZipUrl, ShaUrl, Digest, Page;
        public long Size;
    }

    public static class Core
    {
        public const string Repo = "PlasticBuild/FreeWorks";
        public static string Api = "https://api.github.com";        // --api for isolated tests only
        public static bool TestServer = false;
        public static Action<string> Log = s => { };
        static readonly string[] Hosts = { "api.github.com", "github.com", "codeload.github.com" };
        const long MaxBytes = 1L << 30;

        // ---------------------------------------------------------------- versions
        public static int Compare(string a, string b)
        {
            var pa = Parse(a); var pb = Parse(b);
            for (int i = 0; i < 3; i++) if (pa.Item1[i] != pb.Item1[i]) return pa.Item1[i].CompareTo(pb.Item1[i]);
            // a pre-release (0.5.2-rc3) is older than the release (0.5.2)
            if (pa.Item2 == "" && pb.Item2 != "") return 1;
            if (pa.Item2 != "" && pb.Item2 == "") return -1;
            return string.CompareOrdinal(pa.Item2, pb.Item2);
        }

        static Tuple<int[], string> Parse(string v)
        {
            v = (v ?? "").Trim().TrimStart('v', 'V');
            var m = Regex.Match(v, @"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$");
            var n = new int[3];
            if (!m.Success) return Tuple.Create(n, v);
            for (int i = 0; i < 3; i++) int.TryParse(m.Groups[i + 1].Value, out n[i]);
            return Tuple.Create(n, m.Groups[4].Value.Trim().TrimStart('-', '.', '+'));
        }

        public static string PackageVersion(string folder, out string name)
        {
            name = "";
            var px = Path.Combine(folder, "package.xml");
            if (!File.Exists(px)) return "";
            var t = File.ReadAllText(px);
            var nm = Regex.Match(t, @"<name>\s*([^<]+?)\s*</name>");
            if (nm.Success) name = nm.Groups[1].Value;
            var vm = Regex.Match(t, @"<version>\s*([^<]+?)\s*</version>");
            return vm.Success ? vm.Groups[1].Value : "";
        }

        // ---------------------------------------------------------------- finding installs
        /// FreeCAD keeps one user data folder per version on Windows (%APPDATA%\FreeCAD\v1-1, v26-3, ...), and
        /// FreeCAD 1.0 and older used %APPDATA%\FreeCAD itself. Every one holding Mod\FreeWorks is listed.
        public static List<Install> Find(string root)
        {
            var found = new List<Install>();
            if (string.IsNullOrEmpty(root) || !Directory.Exists(root)) return found;
            var candidates = new List<string> { root };
            try { candidates.AddRange(Directory.GetDirectories(root).OrderBy(d => d, StringComparer.OrdinalIgnoreCase)); }
            catch (Exception e) { Log("list " + root + ": " + e.Message); }
            foreach (var ud in candidates)
            {
                var f = Path.Combine(ud, "Mod", "FreeWorks");
                if (!Directory.Exists(f)) continue;
                string name;
                var v = PackageVersion(f, out name);
                found.Add(new Install { UserData = ud, Folder = f, Version = v, Git = Directory.Exists(Path.Combine(f, ".git")) || File.Exists(Path.Combine(f, ".git"))  /* .git is a file in a worktree or submodule */ });
            }
            return found;
        }

        public static string DefaultRoot()
        {
            var env = Environment.GetEnvironmentVariable("FREEWORKS_UPGRADER_ROOT");    // isolated tests only
            if (!string.IsNullOrEmpty(env)) return env;
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "FreeCAD");
        }

        // ---------------------------------------------------------------- network
        static void CheckHost(string url)
        {
            var u = new Uri(url);
            if (TestServer && (u.Host == "127.0.0.1" || u.Host == "localhost")) return;
            if (u.Scheme != "https" || !(Hosts.Contains(u.Host) || u.Host.EndsWith(".githubusercontent.com")))
                throw new UpgradeError("Refused a download from " + u.Host + " (only GitHub is used).");
        }

        static HttpWebRequest Request(string url, string accept)
        {
            CheckHost(url);
            var r = (HttpWebRequest)WebRequest.Create(url);
            r.UserAgent = "FreeWorks-Upgrader/1.0";
            r.Accept = accept;
            r.Timeout = 30000;
            r.ReadWriteTimeout = 60000;
            r.AllowAutoRedirect = false;            // each redirect is checked against the GitHub hosts
            return r;
        }

        static HttpWebResponse Get(string url, string accept)
        {
            for (int hop = 0; hop < 6; hop++)
            {
                var r = Request(url, accept);
                HttpWebResponse resp;
                try { resp = (HttpWebResponse)r.GetResponse(); }
                catch (WebException e)
                {
                    var er = e.Response as HttpWebResponse;
                    if (er == null) throw new UpgradeError("No connection to GitHub (" + e.Message + "). Check the internet connection and try again.");
                    if ((int)er.StatusCode == 403 || (int)er.StatusCode == 429)
                        throw new UpgradeError("GitHub refused the request for now (rate limit). Try again in an hour.");
                    throw new UpgradeError("GitHub answered " + (int)er.StatusCode + " " + er.StatusDescription + " for " + url);
                }
                int code = (int)resp.StatusCode;
                if (code >= 300 && code < 400)
                {
                    var loc = resp.Headers["Location"];
                    resp.Close();
                    if (string.IsNullOrEmpty(loc)) throw new UpgradeError("GitHub sent a redirect with no address.");
                    url = new Uri(new Uri(url), loc).ToString();
                    continue;
                }
                return resp;
            }
            throw new UpgradeError("Too many redirects.");
        }

        public static string GetText(string url)
        {
            using (var resp = Get(url, "application/vnd.github+json"))
            using (var s = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                return s.ReadToEnd();
        }

        public static Release Latest()
        {
            var js = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
            var rel = js.Deserialize<Dictionary<string, object>>(GetText(Api + "/repos/" + Repo + "/releases/latest"));
            var r = new Release();
            r.Tag = (rel["tag_name"] ?? "").ToString();
            r.Version = r.Tag.TrimStart('v', 'V');
            r.Page = rel.ContainsKey("html_url") ? (rel["html_url"] ?? "").ToString() : "";
            var assets = rel.ContainsKey("assets") ? (System.Collections.ArrayList)rel["assets"] : new System.Collections.ArrayList();
            string zipName = "FreeWorks-" + r.Version + ".zip";
            foreach (Dictionary<string, object> a in assets)
            {
                var name = (a["name"] ?? "").ToString();
                var url = (a["browser_download_url"] ?? "").ToString();
                if (name.Equals(zipName, StringComparison.OrdinalIgnoreCase))
                {
                    r.ZipUrl = url;
                    r.Size = Convert.ToInt64(a.ContainsKey("size") ? a["size"] : 0);
                    var d = a.ContainsKey("digest") && a["digest"] != null ? a["digest"].ToString() : "";
                    if (d.StartsWith("sha256:")) r.Digest = d.Substring(7).ToLowerInvariant();
                }
                else if (name.Equals(zipName + ".sha256", StringComparison.OrdinalIgnoreCase)) r.ShaUrl = url;
            }
            if (string.IsNullOrEmpty(r.ZipUrl))
                throw new UpgradeError("The latest release (" + r.Tag + ") has no " + zipName + " to download.");
            if (string.IsNullOrEmpty(r.ShaUrl) && string.IsNullOrEmpty(r.Digest))
                throw new UpgradeError("The latest release has no checksum, so it can't be checked. Nothing was changed.");
            return r;
        }

        public static void Download(string url, string path, long expected, Action<long, long> progress, Func<bool> cancelled)
        {
            using (var resp = Get(url, "application/octet-stream"))
            using (var src = resp.GetResponseStream())
            using (var dst = File.Create(path))
            {
                long total = resp.ContentLength > 0 ? resp.ContentLength : expected, done = 0;
                var buf = new byte[1 << 16];
                int n;
                while ((n = src.Read(buf, 0, buf.Length)) > 0)
                {
                    dst.Write(buf, 0, n);
                    done += n;
                    if (done > MaxBytes) throw new UpgradeError("The download is larger than expected. Nothing was changed.");
                    progress?.Invoke(done, total);
                    if (cancelled != null && cancelled()) throw new UpgradeError("Cancelled. Nothing was changed.");
                }
                if (total > 0 && done < total) throw new UpgradeError("The download stopped early. Nothing was changed; please try again.");
            }
        }

        public static string Sha256(string path)
        {
            using (var f = File.OpenRead(path))
            using (var h = SHA256.Create())
                return string.Concat(h.ComputeHash(f).Select(b => b.ToString("x2")));
        }

        // ---------------------------------------------------------------- the upgrade
        public static string Stamp() { return DateTime.Now.ToString("yyyyMMdd-HHmmss"); }

        /// Downloads and checks the release once; returns the folder holding the unpacked FreeWorks folder.
        public static string Fetch(Release r, string work, Action<string> status, Action<long, long> progress, Func<bool> cancelled)
        {
            Directory.CreateDirectory(work);
            var zip = Path.Combine(work, "FreeWorks-" + r.Version + ".zip");
            status("Downloading FreeWorks " + r.Version + "...");
            Download(r.ZipUrl, zip, r.Size, progress, cancelled);
            status("Checking the download...");
            var got = Sha256(zip);
            if (!string.IsNullOrEmpty(r.ShaUrl))
            {
                var side = Path.Combine(work, "sum.sha256");
                Download(r.ShaUrl, side, 0, null, null);
                var want = Regex.Match(File.ReadAllText(side), "[0-9a-fA-F]{64}").Value.ToLowerInvariant();
                if (want != got) throw new UpgradeError("The download does not match its checksum file. Nothing was changed.");
            }
            if (!string.IsNullOrEmpty(r.Digest) && r.Digest != got)
                throw new UpgradeError("The download does not match the checksum GitHub lists. Nothing was changed.");
            Log("sha256 " + got + " ok");
            status("Unpacking...");
            var unpack = Path.Combine(work, "u");
            if (Directory.Exists(unpack)) Directory.Delete(unpack, true);
            SafeExtract(zip, unpack);
            File.Delete(zip);
            var top = FindAddonRoot(unpack);
            if (top == null) throw new UpgradeError("The download holds no complete FreeWorks add-on. Nothing was changed.");
            string name;
            var v = PackageVersion(top, out name);
            if (name != "FreeWorks" || Compare(v, r.Version) != 0)
                throw new UpgradeError("The download is not FreeWorks " + r.Version + " (it says " + name + " " + v + "). Nothing was changed.");
            return top;
        }

        static void SafeExtract(string zip, string dest)
        {
            var full = Path.GetFullPath(dest) + Path.DirectorySeparatorChar;
            using (var z = ZipFile.OpenRead(zip))
            {
                foreach (var e in z.Entries)
                {
                    var target = Path.GetFullPath(Path.Combine(dest, e.FullName.Replace('/', Path.DirectorySeparatorChar)));
                    if (!target.StartsWith(full, StringComparison.OrdinalIgnoreCase))
                        throw new UpgradeError("The download holds a file outside its folder. Nothing was changed.");
                    if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(target); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    e.ExtractToFile(target, true);
                }
            }
        }

        static string FindAddonRoot(string dir)
        {
            string name;
            if (File.Exists(Path.Combine(dir, "package.xml")) && PackageVersion(dir, out name) != "" && Directory.Exists(Path.Combine(dir, "swstyle")))
                return dir;
            foreach (var d in Directory.GetDirectories(dir))
                if (File.Exists(Path.Combine(d, "package.xml")) && Directory.Exists(Path.Combine(d, "swstyle"))) return d;
            return null;
        }

        static void CopyTree(string src, string dst)
        {
            Directory.CreateDirectory(dst);
            foreach (var f in Directory.GetFiles(src)) File.Copy(f, Path.Combine(dst, Path.GetFileName(f)), true);
            foreach (var d in Directory.GetDirectories(src)) CopyTree(d, Path.Combine(dst, Path.GetFileName(d)));
        }

        /// Puts the unpacked add-on in place of inst.Folder. The old folder goes to FreeWorks-backups (moved, not
        /// copied); if anything fails the old folder is put back. Returns the backup folder.
        public static string Apply(Install inst, string unpacked)
        {
            var backups = Path.Combine(inst.UserData, "FreeWorks-backups");
            Directory.CreateDirectory(backups);
            var backup = Path.Combine(backups, "FreeWorks-" + (inst.Version == "" ? "unknown" : inst.Version) + "-" + Stamp());
            // stage the copy beside the Mod folder (same drive), so the switch is two quick moves
            var stage = Path.Combine(inst.UserData, "fwup-" + Stamp());
            CopyTree(unpacked, stage);
            try
            {
                try { Directory.Move(inst.Folder, backup); }
                catch (Exception e)
                {
                    throw new UpgradeError("The old FreeWorks folder can't be moved (" + e.Message + "). Is FreeCAD still open, or a file from that folder open in another program? Nothing was changed.");
                }
                try { Directory.Move(stage, inst.Folder); }
                catch (Exception e)
                {
                    try { Directory.Move(backup, inst.Folder); }
                    catch (Exception e2)
                    {
                        Log("put back failed: " + e2.Message);
                        throw new UpgradeError("The new version could not be put in place (" + e.Message + "), and the old version could not be moved back either (" + e2.Message + "). Your old version is safe in " + backup + ": move it back to " + inst.Folder + " by hand.");
                    }
                    throw new UpgradeError("The new version could not be put in place (" + e.Message + "). The old version was put back.");
                }
            }
            finally
            {
                if (Directory.Exists(stage)) { try { Directory.Delete(stage, true); } catch (Exception e) { Log("stage left: " + e.Message); } }
            }
            SetAsideOldUpdate(inst.UserData);
            Log("installed into " + inst.Folder + ", backup " + backup);
            return backup;
        }

        /// An update staged by the old 0.5.x updater (FreeWorks-updates\pending.json) would be applied over the new
        /// version at the next start: set it aside.
        static void SetAsideOldUpdate(string userData)
        {
            var d = Path.Combine(userData, "FreeWorks-updates");
            var p = Path.Combine(d, "pending.json");
            if (!File.Exists(p)) return;
            var aside = Path.Combine(d, "pending.json.set-aside-" + Stamp());
            File.Move(p, aside);
            Log("old staged update set aside: " + aside);
        }

        public static List<string> Backups(string userData)
        {
            var b = Path.Combine(userData, "FreeWorks-backups");
            if (!Directory.Exists(b)) return new List<string>();
            // newest first by the time in the name: a moved folder keeps its old dates
            return Directory.GetDirectories(b, "FreeWorks-*").OrderByDescending(d => NameStamp(d), StringComparer.Ordinal).ThenByDescending(d => d, StringComparer.Ordinal).ToList();
        }

        static string NameStamp(string d)
        {
            var m = System.Text.RegularExpressions.Regex.Match(Path.GetFileName(d), @"(\d{8}-\d{6})$");
            return m.Success ? m.Groups[1].Value : "";
        }

        /// Go back: the current folder goes to the backups too, the newest backup comes back.
        public static string RollBack(Install inst)
        {
            var list = Backups(inst.UserData);
            if (list.Count == 0) throw new UpgradeError("There is no earlier version in FreeWorks-backups.");
            var restore = list[0];
            var aside = Path.Combine(inst.UserData, "FreeWorks-backups", "FreeWorks-" + (inst.Version == "" ? "unknown" : inst.Version) + "-" + Stamp());
            if (Directory.Exists(inst.Folder))
            {
                try { Directory.Move(inst.Folder, aside); }
                catch (Exception e) { throw new UpgradeError("The FreeWorks folder can't be moved (" + e.Message + "). Is FreeCAD still open? Nothing was changed."); }
            }
            try { Directory.Move(restore, inst.Folder); }
            catch (Exception e)
            {
                if (Directory.Exists(aside))
                {
                    try { Directory.Move(aside, inst.Folder); }
                    catch (Exception e2)
                    {
                        throw new UpgradeError("The earlier version could not be put back (" + e.Message + "), and the current one could not be moved back either (" + e2.Message + "). It is safe in " + aside + ": move it back to " + inst.Folder + " by hand.");
                    }
                }
                throw new UpgradeError("The earlier version could not be put back (" + e.Message + "). Nothing was changed.");
            }
            Log("rolled back " + inst.Folder + " from " + restore);
            return restore;
        }

        public static bool FreeCadRunning()
        {
            try
            {
                return System.Diagnostics.Process.GetProcesses().Any(p =>
                {
                    try { return p.ProcessName.Equals("FreeCAD", StringComparison.OrdinalIgnoreCase) || p.ProcessName.Equals("FreeCADCmd", StringComparison.OrdinalIgnoreCase); }
                    catch { return false; }
                });
            }
            catch { return false; }
        }
    }
}
