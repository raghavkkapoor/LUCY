"""Lucy's own window, among those of the other apps."""
import os
import subprocess


def lucy_app():
    """The app whose window Lucy runs in (Terminal, iTerm2, ...), or None."""
    pid = os.getppid()
    while pid > 1:
        fields = subprocess.run(
            ["/bin/ps", "-o", "ppid=,comm=", "-p", str(pid)],
            capture_output=True, text=True,
        ).stdout.strip().split(None, 1)
        if len(fields) < 2:
            break
        if ".app/Contents/" in fields[1]:
            return fields[1].split(".app/", 1)[0] + ".app"
        pid = int(fields[0])
    return None


# Put the app at a path in front, and keep it there until the page that was just loading has settled.
TO_FRONT = """
ObjC.import('AppKit');
function run(argv) {
  const space = $.NSWorkspace.sharedWorkspace, apps = space.runningApplications;
  let lucy = null;
  for (let i = 0; i < Number(apps.count) && !lucy; i++) {
    const app = apps.objectAtIndex(i);
    if (!app.bundleURL.isNil() && app.bundleURL.path.js === argv[0]) lucy = app;
  }
  if (!lucy) return;
  for (let end = Date.now() + 3000, since = 0; Date.now() < end;) {
    if (space.frontmostApplication.processIdentifier === lucy.processIdentifier) {
      since = since || Date.now();
      if (Date.now() - since > 600) return 'front';
    } else {
      since = 0;
      lucy.unhide;
      lucy.activateWithOptions(3);
    }
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
  }
}
"""


def bring_lucy_to_front():
    """Put Lucy's window in front of the others. Returns whether it got there."""
    app = lucy_app()
    if not app:
        bundle = os.environ.get("__CFBundleIdentifier")
        return bool(bundle) and not subprocess.run(["/usr/bin/open", "-b", bundle], capture_output=True).returncode
    subprocess.run(["/usr/bin/open", "-a", app], capture_output=True)
    done = subprocess.run(["osascript", "-l", "JavaScript", "-e", TO_FRONT, app], capture_output=True, text=True)
    return done.stdout.strip() == "front"
