"""Tabs in the user's own Chrome, for the code Lucy writes. AppleScript runs JavaScript in them.

It uses the logins Chrome has, and never reads cookies, tokens or passwords. This needs View > Developer > Allow
JavaScript from Apple Events in Chrome, see allow_scripts() in permissions.py.
"""
import fcntl
import json
import os
import re
import select
import subprocess
import tempfile
import threading
import time


class ChromeError(Exception):
    pass


class JsDisabled(ChromeError):
    pass


class TabGone(ChromeError):
    pass


# Chrome is addressed by process ID, not by name: tools that launch a second copy of Chrome would otherwise receive
# some of these calls. A tab is looked up by ID in every window, so it can be moved around.
SCRIPT = """
function run(argv) {
  const chrome = Application(Number(argv[0])), op = argv[1], arg = argv[2];
  // Chrome jumps in front when a script opens or closes a window, adds a tab or sets a tab's url.
  // quietly() gives the app that was there its place back, usually within 0.03 s.
  let rest = () => delay(0.01);
  const quietly = act => {
    ObjC.import('AppKit');
    const space = $.NSWorkspace.sharedWorkspace, was = space.frontmostApplication, pid = Number(argv[0]);
    if (was.processIdentifier === pid) {  // the user is in Chrome: keep their window on top
      const top = chrome.windows.length ? chrome.windows[0].id() : null, made = act();
      if (chrome.windows.id().indexOf(top) > 0) chrome.windows.byId(top).index = 1;
      return made;
    }
    const before = rest;
    let calm;
    rest = () => {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.01));
      if (space.frontmostApplication.processIdentifier !== pid) return;
      was.activateWithOptions(2);
      calm = Date.now();
    };
    const made = act(), end = Date.now() + 2000;
    for (calm = Date.now(); Date.now() - calm < 500 && Date.now() < end;) rest();  // it can come late, or twice
    rest = before;
    return made;
  };
  // A page that changes its own address stays where it is.
  const go = (t, url) => {
    let ok = '';
    if (/^(https?|about):/.test(url))
      try { ok = t.execute({javascript: 'location.href = ' + JSON.stringify(url) + '; "ok"'}); } catch (_) {}
    if (ok !== 'ok') quietly(() => { t.url = url; });
  };
  const add = w => {  // an empty tab
    const t = chrome.Tab({url: 'about:blank'});
    w.tabs.push(t);
    rest();
    return t.id();  // this tab's own ID, whatever else was opened meanwhile
  };
  if (op === 'open') {  // an empty tab, in a window for the tabs Lucy works in
    // If Lucy had to start Chrome (arg), it comes with a window that only has a New Tab page. She takes that one.
    for (const end = Date.now() + 3000; arg && !chrome.windows.length && Date.now() < end;) delay(0.1);
    const unused = arg && chrome.windows().find(w => w.tabs.length === 1 && w.tabs[0].url() === 'chrome://newtab/');
    return quietly(() => {  // without its New Tab page, which would take focus once more
      const w = unused || chrome.Window().make();
      rest();
      const first = w.activeTab.id(), id = add(w);
      w.tabs.byId(first).close();
      return id;
    });
  }
  // The windows Lucy can put a tab in, the one the user works in first.
  if (op === 'windows') return JSON.stringify(chrome.windows().filter(w => w.mode() === 'normal' && !w.minimized()).map(w => Number(w.id())));
  for (const w of chrome.windows()) {
    const i = w.tabs.id().indexOf(arg);
    if (i < 0) continue;
    if (op === 'info') {
      const t = w.tabs.byId(arg);
      return JSON.stringify({url: t.url(), title: t.title(), loading: t.loading()});
    }
    if (op === 'goto') { go(w.tabs.byId(arg), argv[3]); return ''; }
    if (op === 'beside') return quietly(() => add(w));  // another tab in the same window
    if (op === 'js') return w.tabs.byId(arg).execute({javascript: argv[3]});
    if (op === 'where') return JSON.stringify({title: w.name(), bounds: w.bounds()});
    if (op === 'done') {  // close the tab, but keep Lucy's window for the next one
      if (w.tabs.length > 1) w.tabs.byId(arg).close();
      else go(w.tabs.byId(arg), 'about:blank');
      return '';
    }
    if (op === 'close') {
      quietly(() => { w.tabs.byId(arg).close(); rest(); });
      return '';
    }
    // reveal: bring the tab to the front of its window. This does not activate Chrome or take key focus; 'front'
    // does, for when the user should look at it.
    if (w.minimized()) w.minimized = false;
    w.activeTabIndex = i + 1;
    w.index = 1;
    if (op === 'front') chrome.activate();
    return '';
  }
  throw new Error('TAB_GONE');
}
"""


def main_chrome():
    """PID of the normal Chrome: the oldest one not started by an automation tool."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    pids = [int(line.split(None, 1)[0]) for line in out.splitlines()
            if re.search(r"/Google Chrome\.app/Contents/MacOS/Google Chrome( |$)", line)
            and not re.search(r"--(type=|user-data-dir|headless|remote-debugging|enable-automation)", line)]
    return min(pids) if pids else None


def start_chrome():
    """PID of the normal Chrome, and "started" if it wasn't running and had to be opened, in the background."""
    pid, started = main_chrome(), ""
    if not pid:
        started = "started"
        subprocess.run(["open", "-g", "-a", "Google Chrome"])
        for _ in range(20):
            time.sleep(0.5)
            pid = main_chrome()
            if pid:
                time.sleep(1)
                break
        else:
            raise ChromeError("Could not start Google Chrome.")
    return pid, started


# SCRIPT as a process that stays open: a list of arguments comes in on each line, an answer goes out.
SERVER = SCRIPT.replace("function run(argv)", "function answer(argv)") + """
function run() {
  const input = $.NSFileHandle.fileHandleWithStandardInput, output = $.NSFileHandle.fileHandleWithStandardOutput;
  for (let text = '';;) {
    const piece = input.availableData;
    if (!Number(piece.length)) return;  // Lucy has closed
    text += $.NSString.alloc.initWithDataEncoding(piece, 4).js;
    for (let end; (end = text.indexOf('\\n')) >= 0;) {
      const argv = JSON.parse(text.slice(0, end));
      text = text.slice(end + 1);
      let r;
      try {
        const v = answer(argv);
        r = {out: v === undefined ? '' : typeof v === 'string' ? v : JSON.stringify(v)};
      } catch (e) {
        r = {err: e + ' (' + e.errorNumber + ')'};
      }
      output.writeData($(JSON.stringify(r) + '\\n').dataUsingEncoding(4));
    }
  }
}
"""


class Bridge(threading.local):
    """An osascript process that is kept open, one per thread. Starting one takes 0.17 s, asking it 0.002 s."""
    process, asked = None, 0

    def ask(self, args, timeout):
        """What SCRIPT returned and its error, or None if the process died."""
        if self.process is None or self.process.poll() is not None or self.asked > 5000:
            self.stop()
            self.process = subprocess.Popen(["osascript", "-l", "JavaScript", "-e", SERVER], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            self.asked = 0
        self.asked += 1
        got, end = b"", time.time() + timeout
        try:
            self.process.stdin.write(json.dumps(args).encode() + b"\n")
            self.process.stdin.flush()
            while not got.endswith(b"\n"):
                if not select.select([self.process.stdout], [], [], max(0, end - time.time()))[0]:
                    self.stop()  # it is stuck, so the next question needs a new one
                    raise subprocess.TimeoutExpired("osascript", timeout)
                piece = os.read(self.process.stdout.fileno(), 1 << 20)
                if not piece:
                    raise BrokenPipeError
                got += piece
        except BrokenPipeError:
            self.stop()
            return None
        except BaseException:  # Ctrl+C: the answer to this question must not be taken for the next one's
            self.stop()
            raise
        answer = json.loads(got)
        return answer.get("out", ""), answer.get("err", "")

    def stop(self):
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process.stdout.close()
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            self.process = None


BRIDGE = Bridge()


class Turn:
    """Held while a tab or window opens, closes or comes up. When two do that at once, neither knows any more which app
    was in front, and so has to get its place back. Lucy's scripts, which are programs of their own, wait here too."""

    def __enter__(self):
        self.file = open(os.path.join(tempfile.gettempdir(), "lucy-chrome.lock"), "w")
        fcntl.flock(self.file, fcntl.LOCK_EX)

    def __exit__(self, *_):
        self.file.close()


class ChromeTab:
    """One tab in the user's Chrome."""

    def __init__(self, pid, tab):
        self.pid, self.tab = pid, tab

    def run(self, op, *args, timeout=None):
        """Do one thing in Chrome. JavaScript that is sent just as the page changes never gets an
        answer, so calls that only read give a timeout: they return "" and can be repeated."""
        args, answer = [str(self.pid), op, *args], None
        try:
            if op in ("js", "info", "where", "windows"):  # the ones that come in great numbers
                answer = BRIDGE.ask(args, timeout or 30)
            if answer is None:
                with Turn():
                    p = subprocess.run(["osascript", "-l", "JavaScript", "-e", SCRIPT, *args], capture_output=True, text=True,
                                       timeout=timeout or 60)
                answer = p.stdout.rstrip("\n"), p.returncode and (p.stderr.strip() or "Chrome didn't respond.")
        except subprocess.TimeoutExpired:
            if timeout:
                return ""
            raise ChromeError("Chrome didn't answer.") from None
        out, err = answer
        if not err:
            return out
        if "AppleScript is turned off" in err or "Allow JavaScript from Apple Events" in err:
            raise JsDisabled("Chrome isn't accepting scripts. Tick View > Developer > Allow JavaScript from Apple Events.")
        if "-1743" in err:
            raise ChromeError("macOS blocked this app from controlling Chrome. Allow it in System Settings > "
                            "Privacy & Security > Automation, then run this again.")
        if "TAB_GONE" in err:
            raise TabGone("The Chrome tab was closed.")
        if "-600" in err or "-609" in err:
            raise TabGone("Chrome was closed.")
        # Leave out the wrapping: "0:9: execution error: Error: Error: ... (-2700)"
        raise ChromeError(re.sub(r"^(.*?execution error: )?(Error: )*|\s*\((-2700|undefined)\)$", "", err))

    def info(self):
        """The tab's url, title and loading state."""
        return json.loads(self.run("info", self.tab))

    def load(self, url):
        """Send a new, empty tab to url. Chrome can lose the request while it is still setting the tab up."""
        end = time.time() + 20
        while time.time() < end:
            self.run("goto", self.tab, url, timeout=2)
            asked = time.time()
            while time.time() - asked < 1:
                here = self.info()
                if here["url"] and here["url"] != "about:blank":
                    return
                if here["loading"] and time.time() < end:
                    asked = time.time()
                time.sleep(0.05)
        raise ChromeError(f"Chrome didn't open {url}")

    def reveal(self):
        self.run("reveal", self.tab)

    def front(self):
        self.run("front", self.tab)
