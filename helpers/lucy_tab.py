"""Browser tabs for the code Lucy writes, and the process that runs that code.

Generated code calls lucy_tab() and gets a tab in the user's own Chrome, where AppleScript runs
JavaScript in the page. Every tab it uses glows pink around the edges, with a "Lucy is using this
tab" sign at the top.
"""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from threading import Thread

from helpers import tab_group
from helpers.chrome import ChromeError, ChromeTab, JsDisabled, TabGone, main_chrome, start_chrome
from helpers.screen import attach, capture, done, new_picture, screenshot, show, windows

# Each script is its own process, so the tabs in use are remembered in this file:
# {"pid": Chrome's process, "tabs": {name: tab id}}
TABS_FILE = "LUCY_TABS_FILE"

CHROME_HELP = ("Lucy needs one Chrome setting. In the menu bar, with Chrome in front, tick View > Developer > "
               "Allow JavaScript from Apple Events. While it's on, any app you've allowed to control Chrome can run scripts in your tabs.")

# Runs before every call. The label and its glow lie over the page but let clicks through. They live outside
# <body>, in a shadow root, so they never show up in the text Lucy reads. They go away by themselves after
# 3 minutes in case Lucy is killed.
PAGE_LIB = r"""
const label = on => {
  let box = document.getElementById('lucy-label');
  clearTimeout(window.__lucyLabel);
  if (!on) { if (box) box.remove(); return; }
  if (!box) {
    const part = (parent, css, text) => {
      const e = document.createElement('div');
      e.style.cssText = css;
      if (text) e.textContent = text;
      return parent.appendChild(e);
    };
    const pulse = (e, frames) => {
      if (!matchMedia('(prefers-reduced-motion: reduce)').matches) e.animate(frames, {duration: 1100, iterations: Infinity, direction: 'alternate', easing: 'ease-in-out'});
    };
    box = document.createElement('div');
    box.id = 'lucy-label';
    box.style.cssText = 'all:initial;position:fixed;z-index:2147483647;top:0;right:0;bottom:0;left:0;pointer-events:none;background:rgba(214,167,179,.07)';
    const inside = box.attachShadow({mode: 'closed'}), all = 'position:absolute;top:0;right:0;bottom:0;left:0;';
    const glow = part(inside, all + 'box-shadow:inset 0 0 45px 14px rgba(214,167,179,.95),inset 0 0 150px 40px rgba(214,167,179,.55)');
    part(inside, all + 'box-shadow:inset 0 0 0 7px #d6a7b3');
    const sign = part(inside, 'position:absolute;top:30px;left:50%;transform:translateX(-50%);box-sizing:border-box;max-width:calc(100% - 40px);'
      + 'display:flex;align-items:center;gap:18px;padding:18px 34px 18px 28px;border-radius:22px;background:#222;border:3px solid #d6a7b3;'
      + 'box-shadow:0 14px 50px rgba(0,0,0,.5),0 0 40px rgba(214,167,179,.6);font-family:-apple-system,BlinkMacSystemFont,sans-serif;text-align:left');
    const dot = part(sign, 'flex:none;width:18px;height:18px;border-radius:50%;background:#d6a7b3;box-shadow:0 0 16px 4px rgba(214,167,179,.8)');
    const words = part(sign, 'min-width:0');
    part(words, 'font-size:26px;line-height:32px;font-weight:700;color:#fff', 'Lucy is using this tab');
    part(words, 'font-size:15px;line-height:21px;font-weight:500;color:#d6a7b3;margin-top:2px', 'You can go on in your other tabs');
    document.documentElement.appendChild(box);
    pulse(glow, [{opacity: 1}, {opacity: .45}]);
    pulse(dot, [{transform: 'scale(1)', opacity: 1}, {transform: 'scale(.65)', opacity: .5}]);
  }
  window.__lucyLabel = setTimeout(() => box.remove(), 180000);
};
const shown = e => e.getClientRects().length > 0;
const nameOf = e => (e.innerText || (/^(button|submit|reset)$/.test(e.type) && e.value) || e.getAttribute('aria-label')
  || e.placeholder || e.labels?.[0]?.innerText || e.title || e.name || '').trim().replace(/\s+/g, ' ');
const CLICKABLE = 'a,button,input,select,label,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=checkbox],[onclick]';
const FIELDS = 'input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select,[contenteditable=""],[contenteditable=true]';
const find = (q, kinds) => {
  try { const e = document.querySelector(q); if (e) return e; } catch (_) {}
  const want = q.replace(/^text=/, '').replace(/^["']|["']$/g, '').trim().toLowerCase();
  const all = [...document.querySelectorAll(kinds)].filter(shown);
  return all.find(e => nameOf(e).toLowerCase() === want) || all.find(e => nameOf(e).toLowerCase().includes(want)) || null;
};
const missing = (q, kinds) => {
  const names = [...new Set([...document.querySelectorAll(kinds)].filter(shown).map(e => nameOf(e).slice(0, 40)).filter(Boolean))];
  throw 'Nothing matches ' + JSON.stringify(q) + (names.length ? '. On the page: ' + names.slice(0, 25).join(' | ')
    : '. The page starts: ' + document.body.innerText.trim().replace(/\s+/g, ' ').slice(0, 300));
};
"""


class PageError(Exception):
    pass


# Cut a picture down to its bottom left width x height pixels.
CROP = """
ObjC.import('AppKit');
function run([path, width, height]) {
  const all = $.NSBitmapImageRep.imageRepWithContentsOfFile(path), w = Math.min(width, all.pixelsWide), h = Math.min(height, all.pixelsHigh);
  const part = $.CGImageCreateWithImageInRect(all.CGImage, $.CGRectMake(0, all.pixelsHigh - h, w, h));
  const png = $.NSBitmapImageRep.alloc.initWithCGImage(part).representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $());
  return png.writeToFileAtomically(path, true) ? 'cropped' : '';
}
"""


# The page as it looks now, as HTML that needs none of its scripts.
COPY = r"""
(() => {
  const doc = document.implementation.createHTMLDocument(''), page = doc.importNode(document.documentElement, true);
  const css = sheet => { try { return [...sheet.cssRules].map(r => r.cssText).join('\n'); } catch (_) { return ''; } };
  const to = [...page.querySelectorAll('*')];
  [...document.documentElement.querySelectorAll('*')].forEach((e, i) => {
    const c = to[i], kind = e.localName;
    if (e.scrollTop) c.setAttribute('data-lucy-scroll', e.scrollTop);
    if (kind === 'input' && !/^(password|file)$/.test(e.type)) { c.setAttribute('value', e.value); c.toggleAttribute('checked', e.checked); }
    else if (kind === 'textarea') c.textContent = e.value;
    else if (kind === 'option') c.toggleAttribute('selected', e.selected);
    else if (kind === 'style' && e.sheet && css(e.sheet)) c.textContent = css(e.sheet);
    else if (kind === 'img') { c.removeAttribute('srcset'); c.removeAttribute('loading'); if (e.currentSrc || e.src) c.setAttribute('src', e.currentSrc || e.src); }
    else if (kind === 'canvas') {
      try {
        const img = doc.createElement('img'), r = e.getBoundingClientRect();
        for (const a of c.attributes) if (!/^(width|height)$/.test(a.name)) img.setAttribute(a.name, a.value);
        img.setAttribute('src', e.toDataURL());
        img.style.width = r.width + 'px';
        img.style.height = r.height + 'px';
        c.replaceWith(img);
      } catch (_) {}
    }
  });
  page.querySelectorAll('script, noscript, base, meta[http-equiv], picture > source, link[rel=preload], link[rel=modulepreload]').forEach(e => e.remove());
  const put = (tag, attributes, text) => {
    const e = doc.createElement(tag);
    for (const k in attributes) e.setAttribute(k, attributes[k]);
    e.textContent = text || '';
    return e;
  };
  const head = page.querySelector('head') || page.insertBefore(doc.createElement('head'), page.firstChild);
  head.prepend(put('meta', {charset: 'utf-8'}),
               put('meta', {'http-equiv': 'Content-Security-Policy', content: "script-src 'nonce-lucy'; frame-src 'none'; object-src 'none'"}),
               put('base', {href: document.baseURI}));
  head.append(put('style', {}, [...document.adoptedStyleSheets].map(css).join('\n')));
  page.append(put('script', {nonce: 'lucy'}, `const go = () => { scrollTo(${scrollX}, ${scrollY});
    document.querySelectorAll('[data-lucy-scroll]').forEach(e => { e.scrollTop = e.dataset.lucyScroll; }); }; go(); onload = go;`));
  return (document.compatMode === 'CSS1Compat' ? '<!doctype html>' : '') + page.outerHTML;
})()
"""


class Page(ChromeTab):
    """goto, text, js, click, fill, wait, close, .url and .title for one Chrome tab."""

    def _run(self, expression, label=True, timeout=None):
        out = self.run("js", self.tab, """(() => { %s
          const pack = v => JSON.stringify({v: v === undefined ? null : v});
          try {
            label(%s);
            const v = (%s);
            if (v && typeof v.then === 'function') {
              window.__lucyWait = null;
              v.then(x => { window.__lucyWait = pack(x); }, e => { window.__lucyWait = JSON.stringify({e: String(e)}); });
              return '{"later": true}';
            }
            return pack(v);
          } catch (e) { return JSON.stringify({e: String(e)}); }
        })()""" % (PAGE_LIB, "true" if label else "false", expression), timeout=timeout)
        try:
            result = json.loads(out)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise PageError("The JavaScript didn't run. It has a syntax error, or the page was still loading.")
        if result.get("later"):
            return self._later()
        if "e" in result:
            raise PageError(result["e"])
        return result["v"]

    def _later(self):
        """Wait for a promise the page is still working on."""
        end = time.time() + 60
        while time.time() < end:
            time.sleep(0.05)
            out = self.run("js", self.tab, "window.__lucyWait || ''")
            if out and out != "null":
                result = json.loads(out)
                if "e" in result:
                    raise PageError(result["e"])
                return result["v"]
        raise PageError("The page's promise didn't finish in 60 s.")

    url = property(lambda self: self.info()["url"])
    title = property(lambda self: self.info()["title"])

    def _loaded(self, timeout=30, grace=1):
        """Wait until the new document is there and its text has stopped growing. If Chrome has been
        idle on the old one for grace seconds, there is no new one: it was a jump in the page or a download."""
        start, size, still = time.time(), -1, 0
        while time.time() - start < timeout:
            time.sleep(0.1)
            try:
                old, state, now = self._run("[!!window.__lucyOld, document.readyState, document.body ? document.body.innerText.length : 0]", timeout=3)
            except PageError:
                continue  # between two documents
            if old and (self.info()["loading"] or time.time() - start < grace):
                continue
            if state == "loading":
                continue
            still = still + 1 if now == size else 0
            size = now
            if (now and still >= 3) or still >= 30 or state == "complete" and time.time() - start > 6:
                return
        raise PageError(f"The page didn't finish loading in {timeout} s.")

    def _mark(self):
        try:
            self._run("window.__lucyOld = true")
        except (PageError, ChromeError):
            pass  # Chrome's own pages don't accept scripts

    def goto(self, url, **_):
        if "://" not in url and not url.startswith("about:"):
            url = "https://" + url
        self._mark()
        same_page = "#" in url and url.split("#")[0] == self.info()["url"].split("#")[0]
        if self.info()["url"] == "about:blank" != url:
            self.load(url)
        else:
            self.run("goto", self.tab, url, timeout=3)
        self._loaded(grace=1 if same_page else 5)
        return self

    def js(self, code):
        """Run JavaScript and return its value. Takes an expression, a function, or statements with return."""
        code = code.strip().rstrip(";")
        body = "(%s() => { %s\n})()" % ("async " if "await " in code else "", code)
        if re.match(r"(async\s+)?(function\b|\(|\w+\s*=>)", code):  # a function, or one that is already called
            code = f"(f => typeof f === 'function' ? f() : f)({code}\n)"
        if re.search(r"(^|[;{}\n])\s*(return|const|let|var)\b", code) and not code.startswith("("):
            return self._run(body)
        try:
            return self._run(code + "\n")  # it may end in a comment
        except PageError as exc:  # not an expression, so nothing ran: try it as statements
            if "didn't run" in str(exc) and ";" in code:
                return self._run(body)
            raise

    def text(self, css="body", limit=3000):
        q = json.dumps(css)
        found = self._run(f"(e => e ? e.innerText : missing({q}, 'main,article,section,table,form,h1,h2'))(document.querySelector({q}))")
        found = re.sub(r"\s*\n\s*", "\n", found or "").strip()
        if len(found) > limit:
            found = found[:limit] + f"\n[{len(found) - limit} more characters; use text(css, limit)]"
        return found

    def click(self, target):
        q = json.dumps(target)
        self._mark()
        # Links that would open a new tab are kept in this one, where Lucy can follow.
        self._run(f"""(e => {{ if (!e) missing({q}, CLICKABLE);
          e.closest('a[target]')?.removeAttribute('target'); e.scrollIntoView({{block: 'center'}}); e.click(); }})(find({q}, CLICKABLE))""")
        time.sleep(0.4)
        if self.info()["loading"]:
            self._loaded()

    def fill(self, target, value, enter=False):
        q, v = json.dumps(target), json.dumps(str(value))
        self._mark()
        self._run(f"""(e => {{ if (e && e.control) e = e.control; if (!e) missing({q}, FIELDS);
          e.focus();
          if (e.isContentEditable) {{ document.execCommand('selectAll'); document.execCommand('insertText', false, {v}); }}
          else if (e.tagName === 'SELECT') {{
            const o = [...e.options].find(o => o.value === {v} || o.text.trim() === {v});
            if (!o) throw 'Options are: ' + [...e.options].map(o => o.text.trim()).join(' | ');
            e.value = o.value;
          }} else Object.getOwnPropertyDescriptor(e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value').set.call(e, {v});
          e.dispatchEvent(new Event('input', {{bubbles: true}})); e.dispatchEvent(new Event('change', {{bubbles: true}}));
          if ({json.dumps(bool(enter))}) {{
            const key = t => e.dispatchEvent(new KeyboardEvent(t, {{key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true}}));
            const go = key('keydown') && key('keypress'); key('keyup');
            if (go && e.form) e.form.requestSubmit ? e.form.requestSubmit() : e.form.submit();
          }} }})(find({q}, FIELDS + ',label'))""")
        if enter:
            time.sleep(0.4)
            if self.info()["loading"]:
                self._loaded()

    def wait(self, target, timeout=10):
        """Wait until a CSS selector or some text is on the page."""
        q, end = json.dumps(target), time.time() + timeout
        while time.time() < end:
            try:
                if self._run(f"!!(() => {{ try {{ if (document.querySelector({q})) return true; }} catch (_) {{}} "
                             f"return document.body.innerText.toLowerCase().includes({q}.toLowerCase()); }})()"):
                    return
            except PageError:
                pass
            time.sleep(0.1)
        raise PageError(f"{target!r} didn't appear in {timeout} s.")

    def screenshot(self):
        """Show DeepSeek the visible part of the page. Returns the picture's path."""
        hidden, width, height, scale = self._run("[document.hidden, innerWidth, innerHeight, devicePixelRatio]", label=False)
        window = None if hidden else self._window()
        if window is None:
            path = self._copy(width, height, scale)
        else:
            time.sleep(0.3)  # for the page to be drawn without the label
            path = capture("page", "-l", str(window))
            # Keep only the page: the tab strip above it may show the user's other tabs.
            size = [str(round(width * scale)), str(round(height * scale))]
            done = subprocess.run(["osascript", "-l", "JavaScript", "-e", CROP, path, *size], capture_output=True, text=True)
            if done.stdout.strip() != "cropped":
                os.remove(path)
                raise PageError("Couldn't crop the picture to the page.")
        self._run("null")  # put the label back
        attach(path)
        return path

    def _window(self):
        """The number macOS gives this tab's window, or None if that isn't certain."""
        here = json.loads(self.run("where", self.tab))
        bounds = [here["bounds"][k] for k in ("x", "y", "width", "height")]
        same = [w["id"] for w in windows() if w["pid"] == self.pid and w["bounds"] == bounds and w["title"].startswith(here["title"])]
        return same[0] if len(same) == 1 else None

    def _copy(self, width, height, scale):
        """A picture of a page Chrome isn't drawing, because its window is covered or on another desktop.

        Bringing it into view would take the user's focus. Instead a second Chrome, which has no
        windows and none of the user's data, draws a copy of the page as it is now."""
        dark = self._run("matchMedia('(prefers-color-scheme: dark)').matches", label=False)
        page = self._run(COPY, label=False)
        chrome = subprocess.run(["ps", "-o", "comm=", "-p", str(self.pid)], capture_output=True, text=True).stdout.strip()
        path = new_picture("page")
        with tempfile.TemporaryDirectory(dir=os.path.dirname(path), ignore_cleanup_errors=True) as folder:
            with open(os.path.join(folder, "page.html"), "w", encoding="utf-8") as f:
                f.write(page)
            with open(os.path.join(folder, "frame.html"), "w", encoding="utf-8") as f:  # only a frame keeps its scroll position
                f.write('<body style="margin:0"><iframe src="page.html" style="border:0;display:block;width:100vw;height:100vh"></iframe>')
            try:
                subprocess.run([chrome, "--headless=new", f"--user-data-dir={folder}/user", "--no-first-run", "--use-mock-keychain",
                                "--hide-scrollbars", f"--force-device-scale-factor={scale}", f"--window-size={width},{height}",
                                f"--blink-settings=preferredColorScheme={0 if dark else 1}", "--timeout=5000",
                                f"--screenshot={path}", f"file://{folder}/frame.html"], capture_output=True, timeout=25)
            except subprocess.TimeoutExpired:
                pass
        if not os.path.exists(path):
            raise PageError("Couldn't draw the page. Use text() or js() to check it.")
        print(f"{os.path.basename(path)} is a copy of the page: embedded frames, and pictures that need a sign-in, may be missing.")
        return path

    def close(self):
        self.run("done", self.tab)

    def __getattr__(self, name):
        raise AttributeError(f"lucy_tab() has no {name}. It has goto, text, js, click, fill, wait, screenshot, close, .url and .title.")


def _load(file=None):
    with open(file or os.environ[TABS_FILE], encoding="utf-8") as f:
        return json.load(f)


def _save(known):
    with open(os.environ[TABS_FILE], "w", encoding="utf-8") as f:
        json.dump(known, f)


def _new_tab(known):
    """An empty tab in the Lucy group of the window the user works in, without leaving the tab they are in. If they haven't
    added Lucy to Chrome, it is beside her others, or in a window of her own."""
    pid, started = start_chrome()
    mine = [*known["tabs"].values()] if known["pid"] == pid else []
    page, wait = Page(pid, ""), time.time() + (5 if started else 0)
    page.tab = tab_group.open_tab(pid, json.loads(page.run("windows")), mine)
    while not page.tab and time.time() < wait and tab_group.added():  # Chrome has just been opened
        time.sleep(0.3)
        page.tab = tab_group.open_tab(pid, json.loads(page.run("windows")), mine)
    if page.tab:
        if known["pid"] != pid:
            known["pid"], known["tabs"] = pid, {}
        try:
            return _with_scripts(page)
        except TabGone:
            pass  # the user closed it at once

    for tab in mine:
        try:
            page.tab = page.run("beside", tab)
            return page
        except ChromeError:
            pass  # it was closed
    page.tab = page.run("open", started)
    known["pid"], known["tabs"] = pid, {}
    return _with_scripts(page, own_window=True)


def _with_scripts(page, own_window=False):
    """The page, once Chrome lets Lucy run scripts in it."""
    try:
        page.run("js", page.tab, "''")
    except JsDisabled:
        from helpers.permissions import allow_scripts  # only needed once
        if own_window:
            page.reveal()  # the setting belongs to the profile of the window on top
        if not allow_scripts(page.pid):
            page.run("close", page.tab)
            raise JsDisabled(CHROME_HELP) from None
        time.sleep(0.5)
    return page


def lucy_tab(name="main"):
    """The Chrome tab with this name, in Lucy's own window. Opening one never takes the user's focus."""
    known = _load()
    if name in known["tabs"]:
        page = Page(known["pid"], known["tabs"][name])
        try:
            page.info()
            return page
        except TabGone:
            pass
        except ChromeError:
            if main_chrome() == known["pid"]:
                raise  # not because Chrome was quit
    page = _new_tab(known)
    known["tabs"][name] = page.tab
    _save(known)
    return page


def remove_labels(file=None):
    """Take the label off every tab Lucy used. file is the TABS_FILE, if not this process's."""
    known = _load(file)
    for tab in known["tabs"].values():
        try:
            Page(known["pid"], tab)._run("null", label=False)
        except (ChromeError, PageError):
            pass


class DefaultPage:
    """page, in a script that uses it without calling lucy_tab() first."""

    def __getattr__(self, name):
        return getattr(lucy_tab(), name)


def _no_input(*_):
    raise RuntimeError("input() isn't available: nobody can answer.")


def limit_sockets(seconds=15):
    """Give up on a server that has gone quiet. Without a timeout, requests would wait for ever."""
    set_timeout = socket.socket.settimeout
    socket.setdefaulttimeout(seconds)
    socket.socket.settimeout = lambda s, value: set_timeout(s, seconds if value is None else value)


def end_with(parent):
    """End this script and what it started once Lucy is gone. She stops them herself, unless she was killed."""
    while os.getppid() == parent:
        time.sleep(1)
    os.killpg(0, signal.SIGTERM)


def run_worker():
    """Run the code on stdin. Errors are kept short, because they go back to the model."""
    Thread(target=end_with, args=(os.getppid(),), daemon=True).start()
    limit_sockets()
    code = sys.stdin.read()
    sys.argv = ["lucy"]
    try:
        import webbrowser
        webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = lambda url, *_, **__: bool(lucy_tab().goto(url))
        exec(compile(code, "<lucy>", "exec"),
             {"__name__": "__main__", "lucy_tab": lucy_tab, "page": DefaultPage(), "screenshot": screenshot, "attach": attach, "show": show,
              "done": done, "input": _no_input})
        return 0
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code)
        return exc.code if isinstance(exc.code, int) else int(exc.code is not None)
    except BaseException as exc:
        lines, number, step = code.splitlines(), None, exc.__traceback__
        while step:
            if step.tb_frame.f_code.co_filename == "<lucy>":
                number = step.tb_lineno
            step = step.tb_next
        if isinstance(exc, SyntaxError) and exc.filename == "<lucy>":
            number = exc.lineno
        sys.stdout.flush()
        if number and number <= len(lines):
            print(f"Line {number}: {lines[number - 1].strip()}")
        print(f"{type(exc).__name__}: {exc}")
        return 1
