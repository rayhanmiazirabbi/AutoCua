// A disposable window for tests of real clicks and keys: action_app.exe LOG COMMANDS [full] [quiet]
// It writes what really happened, and when, to LOG: one JSON object a line, "ns" on the clock of Python's perf_counter_ns.
// "done" is the moment an action's whole effect was there. Lines added to COMMANDS change it from outside.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;
using System.Windows.Threading;

class ActionApp {
    static string log, commands; static int read; static Window win; static WrapPanel bar; static TextBlock status;
    static Canvas film; static Rectangle ball; static ProgressBar busy; static ListBox list; static StackPanel all;

    static void Say(string what, string name) {
        long ns = (long)(Stopwatch.GetTimestamp() * (1e9 / Stopwatch.Frequency));
        File.AppendAllText(log, "{\"ns\": " + ns + ", \"event\": \"" + what + "\", \"name\": \"" + name.Replace("\\", "\\\\").Replace("\"", "'").Replace("\r", "").Replace("\n", " ") + "\"}\n");
    }
    // "done" once the change has been drawn.
    static void Done(string name) {
        win.Dispatcher.BeginInvoke(new Action(() => Say("done", name)), DispatcherPriority.Loaded);
    }
    static void Later(int ms, Action act) {
        var t = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(ms) };
        t.Tick += (s, e) => { t.Stop(); act(); }; t.Start();
    }
    static Button Add(string name, Action press) {
        var b = new Button { Content = name, Margin = new Thickness(6), Padding = new Thickness(14, 8, 14, 8) };
        b.Click += (s, e) => { Say("press", name); press(); };
        bar.Children.Add(b); return b;
    }
    static void Modal(string title, string text) {
        var d = new Window { Title = title, Width = 420, Height = 200, Owner = win, WindowStartupLocation = WindowStartupLocation.CenterOwner, Topmost = win.Topmost };
        var p = new StackPanel { Margin = new Thickness(20) };
        p.Children.Add(new TextBlock { Text = text });
        var ok = new Button { Content = "Close it", Margin = new Thickness(0, 20, 0, 0), Width = 100 };
        ok.Click += (s, e) => { Say("press", "Close it"); d.Close(); Done("Close it"); };
        p.Children.Add(ok); d.Content = p;
        d.ContentRendered += (s, e) => Say("done", title);
        d.ShowDialog();
    }
    static void Film(bool on) {
        ball.BeginAnimation(Canvas.LeftProperty, on ? new DoubleAnimation(0, 260, TimeSpan.FromSeconds(1)) { RepeatBehavior = RepeatBehavior.Forever, AutoReverse = true } : null);
    }
    static Button Find(string name) {
        foreach (var c in bar.Children) { var b = c as Button; if (b != null && (string)b.Content == name) return b; }
        return null;
    }
    static void Command(string line) {
        var p = line.Split(new[] { ' ' }, 2); var rest = p.Length > 1 ? p[1] : "";
        if (p[0] == "move") { var n = rest.Split(' '); win.WindowState = WindowState.Normal; win.Left = int.Parse(n[0]); win.Top = int.Parse(n[1]); }
        if (p[0] == "remove") bar.Children.Remove(Find(rest));
        if (p[0] == "disable") Find(rest).IsEnabled = false;
        if (p[0] == "rename") { var n = rest.Split('|'); Find(n[0]).Content = n[1]; }
        if (p[0] == "film") Film(rest == "on");
        if (p[0] == "modal") win.Dispatcher.BeginInvoke(new Action(() => Modal(rest, "This was not asked for.")));
        if (p[0] == "close") win.Close();
        Say("did", line);
    }

    [STAThread] static void Main(string[] args) {
        log = args[0]; commands = args[1];
        bool full = Array.IndexOf(args, "full") >= 0, quiet = Array.IndexOf(args, "quiet") >= 0;
        win = new Window { Title = "autocua actions", Width = 1100, Height = 760, Left = 200, Top = 120, Topmost = true, FontSize = 15 };
        if (full) { win.WindowStyle = WindowStyle.None; win.WindowState = WindowState.Maximized; }
        all = new StackPanel { Margin = new Thickness(12) };
        var menu = new Menu { FontSize = 15 }; var file = new MenuItem { Header = "File" };
        file.SubmenuOpened += (s, e) => { Say("press", "File"); Done("File"); };
        foreach (var each in new[] { "New item", "Export" }) { var name = each; var m = new MenuItem { Header = name };
            m.Click += (s, e) => { Say("press", name); status.Text = name + " chosen"; Done(name); }; file.Items.Add(m); }
        menu.Items.Add(file); all.Children.Add(menu);
        status = new TextBlock { Text = "Ready", Margin = new Thickness(6), FontSize = 20 };
        AutomationProperties.SetLiveSetting(status, AutomationLiveSetting.Polite);
        bar = new WrapPanel(); all.Children.Add(bar); all.Children.Add(status);
        busy = new ProgressBar { Height = 14, Width = 300, IsIndeterminate = true, Visibility = Visibility.Collapsed, HorizontalAlignment = HorizontalAlignment.Left };
        AutomationProperties.SetName(busy, "Working"); all.Children.Add(busy);

        int n = 0;
        Add("Apply", () => { status.Text = "Applied (change " + (++n) + ")"; Done("Apply"); });
        Add("Slow save", () => Later(450, () => { status.Text = "Saved (change " + (++n) + ")"; Done("Slow save"); }));
        Add("Very slow", () => { busy.Visibility = Visibility.Visible; Later(2200, () => { busy.Visibility = Visibility.Collapsed; status.Text = "Finished (change " + (++n) + ")"; Done("Very slow"); }); });
        Add("Freeze", () => { System.Threading.Thread.Sleep(1600); status.Text = "Thawed (change " + (++n) + ")"; Done("Freeze"); });
        Add("Nothing", () => { });
        Add("Details", () => Modal("Details", "The details."));
        Add("Save file", () => Modal("Disk error", "The file could not be saved."));
        Button toggle = null; toggle = Add("Play", () => { toggle.Content = (string)toggle.Content == "Play" ? "Pause" : "Play"; Done("Play"); });
        Add("Send", () => { status.Text = "Sent (change " + (++n) + ")"; Done("Send"); });

        var row = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(6) }; all.Children.Add(row);
        var agree = new CheckBox { Content = "Agree", Margin = new Thickness(6), VerticalAlignment = VerticalAlignment.Center };
        agree.Click += (s, e) => { Say("press", "Agree"); Done("Agree"); }; row.Children.Add(agree);
        var trap = new CheckBox { Content = "Trap", Margin = new Thickness(6), VerticalAlignment = VerticalAlignment.Center };
        trap.PreviewMouseLeftButtonUp += (s, e) => { e.Handled = true; trap.ReleaseMouseCapture(); Say("press", "Trap"); win.Dispatcher.BeginInvoke(new Action(() => Modal("Not allowed", "You may not tick this."))); };
        row.Children.Add(trap);
        foreach (var each in new[] { "Small", "Large" }) { var r = new RadioButton { Content = each, Margin = new Thickness(6), VerticalAlignment = VerticalAlignment.Center }; var name = each;
            r.Click += (s, e) => { Say("press", name); Done(name); }; row.Children.Add(r); }
        var field = new TextBox { Width = 320, Margin = new Thickness(6), Padding = new Thickness(4) }; AutomationProperties.SetName(field, "Name field");
        field.TextChanged += (s, e) => { Say("text", field.Text); Done("Name field"); };
        field.GotKeyboardFocus += (s, e) => { Say("focus", "Name field"); Done("focus"); };
        row.Children.Add(field);
        var second = new TextBox { Width = 160, Margin = new Thickness(6), Padding = new Thickness(4) }; AutomationProperties.SetName(second, "Second field");
        second.TextChanged += (s, e) => Say("text2", second.Text); second.GotKeyboardFocus += (s, e) => { Say("focus", "Second field"); Done("focus"); };
        row.Children.Add(second);
        var colour = new ComboBox { Width = 140, Margin = new Thickness(6) }; AutomationProperties.SetName(colour, "Colour");
        foreach (var c in new[] { "Red", "Green", "Blue" }) colour.Items.Add(c);
        colour.DropDownOpened += (s, e) => { Say("press", "Colour"); Done("Colour"); };
        colour.SelectionChanged += (s, e) => { Say("press", "colour chosen"); Done("colour chosen"); };
        row.Children.Add(colour);

        list = new ListBox { Height = 240, Margin = new Thickness(6), Width = 500, HorizontalAlignment = HorizontalAlignment.Left }; AutomationProperties.SetName(list, "Rows");
        for (int i = 0; i < 200; i++) list.Items.Add("Row " + i);
        var context = new ContextMenu { FontSize = 15 }; context.Items.Add(new MenuItem { Header = "Copy row" }); context.Items.Add(new MenuItem { Header = "Delete row" });
        context.Opened += (s, e) => { Say("press", "context"); Done("context"); }; list.ContextMenu = context;
        list.AddHandler(ScrollViewer.ScrollChangedEvent, new ScrollChangedEventHandler((s, e) => { if (e.VerticalChange != 0) { Say("scrolled", e.VerticalOffset.ToString()); Done("scroll"); } }));
        list.MouseDoubleClick += (s, e) => { Say("press", "double"); Modal("Opened row", "" + list.SelectedItem); };
        all.Children.Add(list);
        var slider = new Slider { Width = 400, Maximum = 100, Margin = new Thickness(6), HorizontalAlignment = HorizontalAlignment.Left }; AutomationProperties.SetName(slider, "Level");
        slider.ValueChanged += (s, e) => { Say("level", ((int)e.NewValue).ToString()); Done("level"); }; all.Children.Add(slider);
        film = new Canvas { Height = 40, Width = 300, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(6) };
        ball = new Rectangle { Width = 40, Height = 30, Fill = Brushes.OrangeRed }; film.Children.Add(ball); all.Children.Add(film);
        win.Content = all;
        win.KeyDown += (s, e) => { if (e.Key == Key.F9) { Say("press", "F9"); status.Text = "F9 seen (change " + (++n) + ")"; Done("F9"); } };
        win.ContentRendered += (s, e) => { if (!quiet) Film(true); win.Activate(); Say("ready", new System.Windows.Interop.WindowInteropHelper(win).Handle.ToString()); };
        win.Closed += (s, e) => Say("closed", "main");
        var poll = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(25) };
        poll.Tick += (s, e) => { string[] lines; try { lines = File.ReadAllLines(commands); } catch (IOException) { return; }
            while (read < lines.Length) Command(lines[read++]); };
        poll.Start();
        new DispatcherTimer(TimeSpan.FromMinutes(12), DispatcherPriority.Normal, (s, e) => Environment.Exit(0), win.Dispatcher);
        new Application().Run(win);
    }
}
