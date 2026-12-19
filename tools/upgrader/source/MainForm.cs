// SPDX-License-Identifier: LGPL-2.1-or-later
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows.Forms;

namespace FreeWorksUpgrader
{
    public class MainForm : Form
    {
        readonly string root;
        readonly bool ignoreRunning;
        readonly Label info = new Label { AutoSize = false, Dock = DockStyle.Top, Height = 64, Padding = new Padding(10, 10, 10, 0) };
        readonly CheckedListBox list = new CheckedListBox { Dock = DockStyle.Fill, CheckOnClick = true, IntegralHeight = false };
        readonly Label status = new Label { AutoSize = false, Dock = DockStyle.Bottom, Height = 44, Padding = new Padding(10, 4, 10, 0) };
        readonly ProgressBar bar = new ProgressBar { Dock = DockStyle.Bottom, Height = 14, Visible = false };
        readonly Button upgrade = new Button { Text = "Upgrade", Width = 110, Enabled = false };
        readonly Button back = new Button { Text = "Go Back...", Width = 110 };
        readonly Button close = new Button { Text = "Close", Width = 90 };
        List<Install> found = new List<Install>();
        Release latest;
        volatile bool cancel, busy;

        public MainForm(string root, bool ignoreRunning)
        {
            this.root = root; this.ignoreRunning = ignoreRunning;
            Text = "FreeWorks Upgrader";
            ClientSize = new Size(620, 340);
            MinimumSize = new Size(520, 300);
            StartPosition = FormStartPosition.CenterScreen;
            Font = SystemFonts.MessageBoxFont;
            var buttons = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 44, FlowDirection = FlowDirection.RightToLeft, Padding = new Padding(8) };
            buttons.Controls.AddRange(new Control[] { close, upgrade, back });
            var mid = new Panel { Dock = DockStyle.Fill, Padding = new Padding(10, 4, 10, 4) };
            mid.Controls.Add(list);
            Controls.Add(mid); Controls.Add(info); Controls.Add(bar); Controls.Add(status); Controls.Add(buttons);
            info.Text = "Updates the FreeWorks add-on for FreeCAD to the latest release from GitHub (PlasticBuild/FreeWorks).\n" +
                        "Your documents and FreeCAD settings are not touched. The old add-on folder is kept in FreeWorks-backups.";
            upgrade.Click += (s, e) => StartUpgrade();
            back.Click += (s, e) => GoBack();
            close.Click += (s, e) => { if (busy) cancel = true; else Close(); };
            FormClosing += (s, e) => { if (busy) { cancel = true; e.Cancel = true; } };
            Shown += (s, e) => Refresh(true);
        }

        void Say(string text) { if (InvokeRequired) BeginInvoke((Action)(() => status.Text = text)); else status.Text = text; }

        void Refresh(bool lookOnline)
        {
            found = Core.Find(root);
            list.Items.Clear();
            if (found.Count == 0)
            {
                Say("No FreeWorks add-on was found under " + root + ". Nothing to upgrade.");
                upgrade.Enabled = false; back.Enabled = false;
                return;
            }
            foreach (var f in found) list.Items.Add(Describe(f), false);
            back.Enabled = found.Any(f => !f.Git && Core.Backups(f.UserData).Count > 0);
            if (!lookOnline && latest != null) { Mark(); return; }
            Say("Looking for the latest release on GitHub...");
            busy = true;
            new Thread(() =>
            {
                string err = null; Release r = null;
                try { r = Core.Latest(); } catch (UpgradeError e) { err = e.Message; } catch (Exception e) { err = e.Message; }
                BeginInvoke((Action)(() =>
                {
                    busy = false;
                    if (err != null) { Say(err); Core.Log("latest: " + err); return; }
                    latest = r; Mark();
                }));
            }) { IsBackground = true }.Start();
        }

        string Describe(Install f)
        {
            var s = "FreeWorks " + (f.Version == "" ? "(version unknown)" : f.Version) + "   in " + f.UserData;
            if (f.Git) s += "   (installed with the Addon Manager: update it there)";
            return s;
        }

        void Mark()
        {
            int n = 0;
            for (int i = 0; i < found.Count; i++)
            {
                var f = found[i];
                bool older = !f.Git && Core.Compare(f.Version, latest.Version) < 0;
                list.Items[i] = Describe(f) + (f.Git ? "" : older ? "   -> " + latest.Version : "   (up to date)");
                list.SetItemChecked(i, older);
                if (older) n++;
            }
            upgrade.Enabled = n > 0;
            Say(n > 0 ? "FreeWorks " + latest.Version + " is available. Close FreeCAD, then click Upgrade."
                      : "Every FreeWorks copy found is up to date (" + latest.Version + ").");
        }

        bool FreeCadClosed()
        {
            while (!ignoreRunning && Core.FreeCadRunning())
            {
                var a = MessageBox.Show(this, "FreeCAD is open. Save your work and close FreeCAD, then click Retry.\n(This upgrader never closes FreeCAD for you.)",
                    Text, MessageBoxButtons.RetryCancel, MessageBoxIcon.Information);
                if (a != DialogResult.Retry) return false;
            }
            return true;
        }

        void StartUpgrade()
        {
            var todo = new List<Install>();
            for (int i = 0; i < found.Count; i++) if (list.GetItemChecked(i) && !found[i].Git) todo.Add(found[i]);
            if (todo.Count == 0 || latest == null) return;
            if (!FreeCadClosed()) return;
            busy = true; cancel = false;
            upgrade.Enabled = back.Enabled = list.Enabled = false; close.Text = "Cancel";
            bar.Visible = true; bar.Value = 0;
            var r = latest;
            new Thread(() =>
            {
                string msg; bool ok = false;
                var work = Path.Combine(Path.GetTempPath(), "FreeWorks-Upgrader-" + Core.Stamp());
                try
                {
                    var unpacked = Core.Fetch(r, work, Say, (done, total) =>
                    {
                        if (total <= 0) return;
                        int p = (int)(done * 100 / total);
                        BeginInvoke((Action)(() => bar.Value = Math.Max(0, Math.Min(100, p))));
                    }, () => cancel);
                    var lines = new List<string>(); var failed = new List<string>();
                    foreach (var f in todo)
                    {
                        Say("Installing into " + f.UserData + "...");
                        try
                        {
                            var b = Core.Apply(f, unpacked);
                            lines.Add(f.UserData + ": " + f.Version + " -> " + r.Version + "\n    old copy kept in " + b);
                        }
                        catch (Exception e)     // say what was done for the others too
                        {
                            failed.Add(f.UserData + ": NOT upgraded, still " + f.Version + "\n    " + (e is UpgradeError ? e.Message : e.Message + " (details: " + Program.LogPath + ")"));
                            Core.Log("apply " + f.Folder + ": " + e);
                        }
                    }
                    ok = failed.Count == 0;
                    msg = (lines.Count == 0 ? "FreeWorks was not upgraded.\n\n" : "FreeWorks " + r.Version + " is installed" + (ok ? "." : " for some FreeCAD versions only.") + "\n\n") +
                          string.Join("\n", lines.Concat(failed)) +
                          "\n\nFiles you added yourself inside the FreeWorks folder are not carried over: they stay in that old copy. Copy them back if you need them." +
                          "\n\nStart FreeCAD. From now on, FreeCAD offers new FreeWorks versions by itself (Help > Check for Updates)." +
                          "\nTo go back, run this program again and click Go Back.";
                }
                catch (UpgradeError e) { msg = e.Message; Core.Log("upgrade: " + msg); }
                catch (Exception e) { msg = "Something went wrong: " + e.Message + "\nDetails: " + Program.LogPath; Core.Log("upgrade: " + e); }
                finally { try { if (Directory.Exists(work)) Directory.Delete(work, true); } catch { } }
                BeginInvoke((Action)(() =>
                {
                    busy = false; bar.Visible = false; close.Text = "Close"; list.Enabled = true;
                    MessageBox.Show(this, msg, Text, MessageBoxButtons.OK, ok ? MessageBoxIcon.Information : MessageBoxIcon.Warning);
                    Refresh(false);
                }));
            }) { IsBackground = true }.Start();
        }

        void GoBack()
        {
            var cand = found.Where(f => !f.Git && Core.Backups(f.UserData).Count > 0).ToList();
            if (cand.Count == 0) return;
            var f0 = cand[0];
            if (cand.Count > 1)
            {
                int i = list.SelectedIndex;
                if (i >= 0 && cand.Contains(found[i])) f0 = found[i];
            }
            var prev = Path.GetFileName(Core.Backups(f0.UserData)[0]);
            if (MessageBox.Show(this, "Put back " + prev + " in " + f0.UserData + "?\nThe current copy (" + f0.Version + ") is kept in FreeWorks-backups.",
                    Text, MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
            if (!FreeCadClosed()) return;
            try { Core.RollBack(f0); MessageBox.Show(this, "Done. Start FreeCAD.", Text); }
            catch (UpgradeError e) { MessageBox.Show(this, e.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning); }
            Refresh(false);
        }
    }
}
