"""Does a scan that reads only what changed find what a full one finds? `incremental_child.py web|wpf`

A window of its own changes in ways that are hard to follow: menus held elsewhere in the tree than where they are
drawn, things that go, are renamed, disabled, scrolled. After each step the kept scan is compared with full ones, and
elements of the step before are put to the check that comes before a click. Nothing is clicked or typed. One JSON
object per step."""
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench_incremental as bench  # noqa: E402

import psutil  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402

from AutoCua.windows.engine.target import what_changed  # noqa: E402

tree = bench.tree
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
TITLE = "autocua kept tree"
PAGE = r"""<!doctype html><meta charset=utf-8><title>autocua kept tree</title>
<style>body{margin:8px;font:14px Segoe UI}button{margin:2px}#list{height:180px;overflow:auto;border:1px solid}
#side{position:absolute;left:640px;top:8px}#menu,#tiny{position:absolute;background:#ffc;border:2px solid #000}</style>
<div id=root><div id=bar><button id=save>Save</button><button id=del>Delete</button><button id=off>Send</button>
<label><input type=checkbox id=box> Agree</label><input id=field aria-label=Field value=one>
<a href=# id=link><span>Inbox</span> <b id=count>none</b></a></div><div id=many></div><div id=list></div>
<div id=side><button id=mover>Mover</button></div></div>
<script>
const $=i=>document.getElementById(i);
for(let i=0;i<120;i++)$('many').insertAdjacentHTML('beforeend',`<button>Item ${i}</button>`);
for(let i=0;i<60;i++)$('list').insertAdjacentHTML('beforeend',`<div><button>Row ${i}</button></div>`);
const menu=(id,x,y,html)=>{const m=document.createElement('div');m.id=id;m.style.left=x+'px';m.style.top=y+'px';m.innerHTML=html;document.body.append(m)};
const steps=[()=>{},
()=>menu('menu',60,90,'<button>Copy it</button><br><button>Paste it</button>'),
()=>$('menu').remove(),
()=>$('save').textContent='Saved',
()=>$('many').children[30].insertAdjacentHTML('afterend','<button>Newcomer</button>'),
()=>$('del').remove(),
()=>$('off').disabled=true,
()=>$('box').checked=true,
()=>$('field').value='two',
()=>$('list').scrollTop=400,
()=>$('count').textContent='seven',
()=>$('mover').style.marginTop='90px',
()=>menu('tiny',300,150,'<button style="margin:0;padding:0;width:16px;height:14px" aria-label=Tiny></button>'),
()=>$('tiny').remove(),
()=>{$('many').innerHTML='';for(let i=0;i<90;i++)$('many').insertAdjacentHTML('beforeend',`<button>Other ${i}</button>`)},
()=>{}];
let at=0;setInterval(async()=>{const n=+await(await fetch('/step')).text();while(at<n){at++;steps[at]();requestAnimationFrame(()=>setTimeout(()=>fetch('/done'+at)))}},50);
</script>"""
WEB = ["start", "menu elsewhere in the tree", "menu gone", "renamed", "inserted", "removed", "disabled", "ticked",
       "field changed", "scrolled", "link's inner text", "moved", "tiny button on top", "tiny gone", "most replaced", "nothing"]
WPF_CODE = r"""
Add-Type -AssemblyName PresentationFramework
$x=[xml]@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
 Title="autocua kept tree" Width="900" Height="640" Left="300" Top="160" WindowStartupLocation="Manual" ShowActivated="False" Topmost="True">
<Grid><StackPanel><WrapPanel x:Name="bar"><Button x:Name="save">Save</Button><Button x:Name="del">Delete</Button><Button x:Name="off">Send</Button>
<CheckBox x:Name="box">Agree</CheckBox><TextBox x:Name="field" Width="120">one</TextBox></WrapPanel><WrapPanel x:Name="many"/>
<ListBox x:Name="list" Height="160"/></StackPanel><Canvas x:Name="over"/></Grid></Window>
'@
$w=[Windows.Markup.XamlReader]::Load((New-Object System.Xml.XmlNodeReader $x))
function g($n){$w.FindName($n)}
function b($t){$b=New-Object Windows.Controls.Button;$b.Content=$t;$b.Margin=2;$b}
0..79|%{[void](g many).Children.Add((b "Item $_"))}; 0..59|%{[void](g list).Items.Add("Row $_")}
$steps=@({},{$b=b 'Copy it';$b.Width=120;$b.Height=60;[Windows.Controls.Canvas]::SetLeft($b,60);[Windows.Controls.Canvas]::SetTop($b,60);[void](g over).Children.Add($b)},
{(g over).Children.Clear()},{(g save).Content='Saved'},{(g many).Children.Insert(30,(b 'Newcomer'))},{(g bar).Children.Remove((g del))},
{(g off).IsEnabled=$false},{(g box).IsChecked=$true},{(g field).Text='two'},{(g list).ScrollIntoView('Row 40')},{})
$script:at=0
$t=New-Object Windows.Threading.DispatcherTimer;$t.Interval=[TimeSpan]::FromMilliseconds(50)
$t.Add_Tick({$n=[int](Get-Content -Raw $env:AUTOCUA_STEP);while($script:at -lt $n){$script:at++;& $steps[$script:at]};try{Set-Content "$env:AUTOCUA_STEP.done" $script:at -ErrorAction Stop}catch{}})
$t.Start();[void]$w.ShowDialog()
"""
WPF = ["start", "button on top", "button gone", "renamed", "inserted", "removed", "disabled", "ticked",
       "field changed", "scrolled", "nothing"]
# What the check before a click must say of an element of the step before, by its name there.
GONE = {"menu gone": "Copy it", "button gone": "Copy it", "renamed": "Save", "removed": "Delete", "scrolled": "Row 1",
        "tiny gone": "Tiny"}
STAYS = ("Item 5", "Agree", "Field", "Item 60")


def main(kind):
    import os

    step, done, folder = [0], [0], tempfile.mkdtemp(prefix="autocua-kept-")
    if kind == "web":
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/done"):
                    done[0] = int(self.path[5:])
                body = (str(step[0]) if self.path == "/step" else PAGE).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        app = subprocess.Popen([EDGE, f"--app=http://127.0.0.1:{server.server_port}/", f"--user-data-dir={folder}",
                                "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
                                "--window-size=900,640", "--window-position=300,160"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        names, go, reached = WEB, step.__setitem__, lambda n: done[0] >= n
    else:
        code, at = Path(folder, "app.ps1"), Path(folder, "step.txt")
        code.write_text(WPF_CODE, encoding="utf-8")
        at.write_text("0")
        app = subprocess.Popen(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(code)],
                               env={**os.environ, "AUTOCUA_STEP": str(at)}, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        names, go = WPF, lambda _, n: at.write_text(str(n))
        told = Path(str(at) + ".done")

        def reached(n):
            try:
                return told.read_text().strip() == str(n)
            except OSError:                 # not there yet, or being written
                return False
    try:
        run(names, go, reached)
    finally:
        for process in psutil.Process(app.pid).children(recursive=True) + [app]:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass


def titled(title, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        hwnd = win32gui.FindWindow(None, title)
        if hwnd and win32gui.IsWindowVisible(hwnd):
            return hwnd
        time.sleep(0.02)
    raise TimeoutError(title)


def run(names, go, reached):
    hwnd = titled(TITLE, 20)
    win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 300, 160, 900, 640, win32con.SWP_NOACTIVATE)
    tree.get_topmost_app = lambda: (hwnd, win32gui.GetWindowText(hwnd), win32gui.GetClassName(hwnd))
    tree.detect_popup = tree.detect_system_tray_overflow = tree.detect_windows_overlay = lambda: None
    time.sleep(2.0)
    kept = tree.UIElementScanner(tree.ELEMENT_CONFIG)
    for _ in range(3):
        kept.scan_elements()
        time.sleep(0.4)
    for number, name in enumerate(names):
        before = {e["name"]: e for e in kept.elements_mapping.values()}
        if number:
            go(0, number)
            end = time.monotonic() + 5
            while not reached(number):
                assert time.monotonic() < end, name
                time.sleep(0.01)
            time.sleep(0.15)                # painted
        first = bench.compare(kept)
        time.sleep(0.2)
        second = bench.compare(kept)
        out = {"step": name, "first": first, "second": second}
        for scan in (first, second):
            scan["_"] = [str(k) for k in scan["_"]][:6] if scan["steady"] else []
        old = before.get(GONE.get(name))
        if old:
            began = time.perf_counter()
            out["stale"] = what_changed(old)
            out["check_ms"] = round((time.perf_counter() - began) * 1000, 1)
        if name != "most replaced":
            out["wrongly_stale"] = [n for n in STAYS if n in before and what_changed(before[n])]
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
