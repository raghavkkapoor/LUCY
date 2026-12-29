"""DeepSeek through its web page, in tabs of the user's own Chrome.

AppleScript fills the message box, presses Send and reads the reply as it streams. It uses the login that Chrome has,
and never reads cookies, tokens or passwords. Lucy closes the tabs when she quits, however that happens.

This needs View > Developer > Allow JavaScript from Apple Events in Chrome.
"""
import contextlib
import fcntl
import json
import mimetypes
import os
import re
import select
import subprocess
import tempfile
import threading
import time

SITE = "https://chat.deepseek.com/"
POLL = 0.12          # seconds between reads; the page repaints about this often
# Text counts as finished once unchanged for this long. Chrome slows hidden tabs, so
# there the page updates in bursts and a block can grow after the next one has appeared.
SETTLE, SETTLE_HIDDEN = 0.4, 1.5
START_TIMEOUT = 60   # give up if no reply has started by then
# What DeepSeek says when it only needs a moment, such as "Server is busy" or "You're sending messages too frequently".
BUSY = re.compile(r"too (frequent|fast|many (requests|messages))|(server|service|deepseek)\b.{0,20}\b(busy|overloaded)|rate limit|"
                  r"wait.{0,40}(previous|current|other|before|moment)|at the same time|simultaneous|concurrent", re.I | re.S)

# --------------------------------------------------------------------------
# Page side. One stateless function; every call returns a JSON string.
# \u0001/\u0002 mark inline code on/off, \u0003/\u0004 mark bold on/off.
# --------------------------------------------------------------------------
# Chrome stops drawing a page while its tab is in the background or its window is covered, and
# DeepSeek waits for the next frame, or for word of an element's size, before it shows new text.
# This runs in the page before DeepSeek's own code, so that each call of PAGE_JS can hand out both.
DRAW_JS = r"""
(() => {
  const ask = requestAnimationFrame.bind(window), cancel = cancelAnimationFrame.bind(window), frames = new Map();
  window.requestAnimationFrame = f => {
    const id = ask(t => { frames.delete(id); f(t); });
    frames.set(id, f);
    return id;
  };
  window.cancelAnimationFrame = id => { frames.delete(id); cancel(id); };

  const watchers = new Set(), size = e => { const r = e.getBoundingClientRect(); return r.width + 'x' + r.height; };
  window.ResizeObserver = class extends ResizeObserver {
    constructor(f) {
      super((entries, me) => { entries.forEach(x => this.seen.set(x.target, size(x.target))); f.call(me, entries, me); });
      this.f = f;
      this.seen = new Map();
    }
    observe(e, how) { super.observe(e, how); this.seen.set(e, ''); watchers.add(this); }
    unobserve(e) { super.unobserve(e); this.seen.delete(e); }
    disconnect() { super.disconnect(); this.seen.clear(); watchers.delete(this); }
    look() {
      const changed = [];
      for (const [e, old] of this.seen) {
        if (size(e) === old) continue;
        this.seen.set(e, size(e));
        const r = e.getBoundingClientRect(), css = getComputedStyle(e), n = k => parseFloat(css[k]) || 0;
        const w = r.width - n('paddingLeft') - n('paddingRight') - n('borderLeftWidth') - n('borderRightWidth');
        const h = r.height - n('paddingTop') - n('paddingBottom') - n('borderTopWidth') - n('borderBottomWidth');
        changed.push({target: e, contentRect: new DOMRect(n('paddingLeft'), n('paddingTop'), w, h),
                      contentBoxSize: [{inlineSize: w, blockSize: h}], borderBoxSize: [{inlineSize: r.width, blockSize: r.height}]});
      }
      if (changed.length) this.f.call(this, changed, this);
    }
  };

  document.addEventListener('lucy-draw', () => {
    const now = [...frames];
    frames.clear();
    for (const [id, f] of now) { cancel(id); f(performance.now()); }
    [...watchers].forEach(w => w.look());
  }, true);
  document.documentElement.dataset.lucyDraw = '1';
})()
"""

PAGE_JS = r"""
(function (op, arg) {
  const $ = (s, r) => [...(r || document).querySelectorAll(s)];

  const draws = document.documentElement.dataset.lucyDraw === '1';
  if (draws && document.hidden) document.documentElement.dispatchEvent(new Event('lucy-draw'));

  const ITEM = '[data-virtual-list-item-key]', numbered = n => $(ITEM).find(i => i.getAttribute('data-virtual-list-item-key') === n);
  const ta = $('textarea').find(t => !t.closest(ITEM));  // the ones in the list are for changing a message
  let box = ta;
  while (box && !box.querySelector('input[type=file]')) box = box.parentElement;
  const btn = box ? $('[role=button]', box).pop() : null;
  const icon = btn ? (btn.querySelector('path')?.getAttribute('d') || '').slice(0, 24) : '';
  const off = !!btn && btn.classList.contains('ds-button--disabled');
  const key = m => m.closest('[data-virtual-list-item-key]')?.getAttribute('data-virtual-list-item-key') || '';
  const msgs = $('.ds-message');
  const last = msgs[msgs.length - 1];
  const isUser = m => !!m.querySelector('.ds-collapsible-text') && !m.querySelector('.ds-markdown');
  const bot = last && !isUser(last) ? last : null;
  const clean = s => s.replace(/[\u0001-\u0004]/g, '');

  const inl = n => {
    if (n.nodeType === 3) return clean(n.data);
    if (n.nodeType !== 1 || /^(svg|style|script|button)$/i.test(n.tagName)) return '';
    if (n.tagName === 'BR') return '\n';
    if (n.classList.contains('katex')) return clean(n.querySelector('annotation')?.textContent || n.textContent);
    const s = [...n.childNodes].map(inl).join('');
    if (n.tagName === 'CODE') return '\u0001' + s + '\u0002';
    if (/^(STRONG|B)$/.test(n.tagName)) return '\u0003' + s + '\u0004';
    if (n.tagName === 'P') return s + '\n';
    if (n.tagName === 'A') {
      const num = s.trim().match(/^\D{0,2}(\d+)\D{0,2}$/);
      if (num) return '[' + num[1] + ']';
      return /^https?:/.test(n.href) && n.href !== s ? s + ' (' + n.href + ')' : s;
    }
    return s;
  };
  const NEST = 'ul,ol,blockquote,pre,.md-code-block';
  const blocks = (kids, out, d) => {
    for (const c of kids) {
      if (c.matches('pre,.md-code-block')) {
        const pre = c.matches('pre') ? c : c.querySelector('pre');
        out.push({t: 'code', lang: (c.querySelector('.md-code-block-banner span')?.textContent || '').trim(),
                  x: clean(pre ? pre.textContent : '')});
      } else if (c.matches('ul,ol')) {
        let i = +c.getAttribute('start') || 1;
        for (const li of c.children) {
          const nested = [...li.children].filter(x => x.matches(NEST));
          const own = [...li.childNodes].filter(x => !nested.includes(x)).map(inl).join('').trim();
          out.push({t: 'li', d: d, m: c.matches('ol') ? (i++) + '.' : '\u2022', x: own});
          blocks(nested, out, d + 1);
        }
      } else if (c.matches('blockquote')) out.push({t: 'quote', x: inl(c).trim()});
      else if (c.matches('hr')) out.push({t: 'hr'});
      else if (/^H[1-6]$/.test(c.tagName)) out.push({t: 'h', x: inl(c).trim()});
      else if (c.matches('table') || c.querySelector('table')) {
        const t = c.matches('table') ? c : c.querySelector('table');
        out.push({t: 'table', rows: [...t.rows].map(r => [...r.cells].map(x => inl(x).trim()))});
      } else if (c.querySelector('p,' + NEST)) blocks(c.children, out, d);
      else if (c.textContent.trim()) out.push({t: 'p', x: inl(c).trim()});
    }
    return out;
  };
  const toggles = () => $('.ds-toggle-button').map(t => ({name: t.textContent.trim(), on: t.getAttribute('aria-pressed') === 'true'}));

  // The chats in DeepSeek's sidebar. They are in the page even while the sidebar is folded away.
  const CHAT = 'a[href^="/a/chat/s/"]', idOf = a => a.getAttribute('href').split('/').pop();
  const chat = id => $(CHAT).find(a => idOf(a) === id);
  // Its heading, such as Today, is before it in the list. Pinned chats have a list of their own, with the heading outside.
  const heading = a => {
    let h = a, box = a.parentElement;
    while (h && h.matches(CHAT)) h = h.previousElementSibling;
    const pinned = !h;
    while (!h && box) { h = box.previousElementSibling; box = box.parentElement; }
    return {group: h ? h.textContent.trim() : '', pinned};
  };
  // DeepSeek puts an error under the user's message, such as "Content is too long", and then there is no reply.
  const error = () => {
    const item = last && isUser(last) && last.closest('[data-virtual-list-item-key]');
    if (!item) return '';
    const bubble = last.querySelector('.ds-collapsible-text'), walk = document.createTreeWalker(item, NodeFilter.SHOW_TEXT);
    let found = '';
    for (let n = walk.nextNode(); n; n = walk.nextNode())
      if (!bubble.contains(n) && bubble.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) found += n.data;
    return /[^\d\s/]/.test(found) ? found.trim().slice(0, 300) : '';  // not "1 / 2", for an edited message
  };
  const redraw = () => draws && document.documentElement.dispatchEvent(new Event('lucy-draw'));
  const scroller = e => { while (e && !/auto|scroll/.test(getComputedStyle(e).overflowY)) e = e.parentElement; return e; };

  // Attached files waiting to be sent, each with the note DeepSeek puts under its name.
  const input = box && box.querySelector('input[type=file]');
  const chips = box ? $('.ds-animated-size-item', box.parentElement) : [];

  let r = {ok: true};
  if (op === 'state') {
    r = {ok: true, path: location.pathname, ready: !!btn, icon, off, draft: ta ? ta.value : '',
         key: bot ? key(bot) : '', last: last ? key(last) : '', count: msgs.length, toggles: toggles(), files: chips.length, draws};
  } else if (op === 'prepare') {  // load the page again with arg, a script, ahead of everything else
    fetch('/').then(answer => answer.text()).then(html => {
      document.open();
      document.write(html.replace(/<head[^>]*>/i, head => head + '<script>' + arg + '<' + '/script>'));
      document.close();
    });
  } else if (op === 'accept') {
    r = {ok: !!input, accept: input ? input.accept : ''};
  } else if (op === 'attach') {  // the contents were put in __lucyFiles by the 'push' step
    const all = new DataTransfer();
    arg.forEach((f, i) => all.items.add(new File(window.__lucyFiles[i], f.name, {type: f.type})));
    delete window.__lucyFiles;
    input.files = all.files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  } else if (op === 'uploads') {
    r = {ok: true, off, toast: document.querySelector('.ds-toast')?.innerText || '', files: chips.map(c => {
      const lines = c.innerText.trim().split('\n').filter(Boolean);
      return c.querySelector('img') ? {name: c.querySelector('img').alt, note: lines.join(' ')}
        : {name: lines[0] || '', note: lines.slice(1).join(' ').replace(/^[\w+]+ [\d.]+ ?[KMG]?B$/i, '')};
    })};
  } else if (op === 'drop') {
    chips.forEach(c => $('[tabindex]', c).filter(e => e.querySelector('svg[width="14"]')).pop()?.click());
  } else if (op === 'fill') {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(ta, arg);
    ta.dispatchEvent(new Event('input', {bubbles: true}));
  } else if (op === 'press') {
    r.ok = !!btn && !off;
    if (r.ok) btn.click();
  } else if (op === 'toggle') {
    const t = $('.ds-toggle-button')[arg];
    r.ok = !!t;
    if (t) t.click();
  } else if (op === 'chats') {
    r = {ok: true, id: (location.pathname.match(/\/chat\/s\/([\w-]+)/) || [])[1] || '',
         me: '', list: $(CHAT).map(a => ({id: idOf(a), title: a.textContent.trim(), ...heading(a)}))};
    for (const i of $('[tabindex] > div > img')) {
      const name = i.parentElement.nextElementSibling?.textContent.trim();
      if (name && !r.me) r.me = name;
    }
  } else if (op === 'more') {  // older chats load when the list is scrolled to its end
    const area = $(CHAT).pop()?.closest('.ds-scroll-area');
    if (area) { area.scrollTop = area.scrollHeight; area.dispatchEvent(new Event('scroll')); }
  } else if (op === 'open') {
    r.ok = !!chat(arg);
    if (r.ok) chat(arg).click();
    redraw();
  } else if (op === 'rename') {  // in steps: the chat's menu, its first entry, the box for the name, then Enter
    const name = document.querySelector('input.ds-input__input');
    const enter = () => ['keydown', 'keypress', 'keyup'].forEach(k => name.dispatchEvent(
      new KeyboardEvent(k, {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true})));
    if (arg.step === 'menu') {
      if (name) enter();  // a box that was left open
      r.ok = !name && !!chat(arg.id);
      if (r.ok) chat(arg.id).querySelector('[role=button]').click();
    } else if (arg.step === 'pick') {
      const first = document.querySelector('.ds-dropdown-menu-option');
      r.ok = !!first;
      if (first) first.click();
    } else if (arg.step === 'enter') {
      r.ok = !!chat(arg.id);
      if (!r.ok && name) enter();
    } else {
      r.ok = !!name && !chat(arg.id);  // the box has taken this chat's place in the list
      if (r.ok) {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(name, arg.title);
        name.dispatchEvent(new Event('input', {bubbles: true}));
      }
    }
    redraw();
  } else if (op === 'manage') {  // pin, unpin or delete chats with the page's own multi-select, in steps
    const rows = $('a[role=button][aria-pressed]'), dialogs = rows.length ? $('[role=dialog]') : [];
    let side = rows[0];
    while (side && $('button[type=button]', side).length < 3) side = side.parentElement;
    const [close, pin, erase] = side ? $('button[type=button]', side) : [];
    // While selecting, chats have no address. They are told apart by their place, which is only safe if the list is the same.
    const list = window.__lucyList || [], wanted = i => arg.ids.includes(list[i].id);
    const same = rows.length === list.length && rows.every((a, i) => a.textContent.trim() === list[i].title);
    const wrong = same ? rows.filter((a, i) => (a.getAttribute('aria-pressed') === 'true') !== wanted(i)) : [];
    const marked = same && !wrong.length;
    r = {ok: false, toast: document.querySelector('.ds-toast')?.innerText || ''};
    if (arg.step === 'tidy') {  // leave a selection that is still open
      r.ok = !rows.length;
      if (dialogs.length) $('[role=button]', dialogs[0])[0].click();
      else if (close) close.click();
    } else if (arg.step === 'menu') {
      r.ok = arg.ids.every(chat);
      if (r.ok) {
        window.__lucyList = $(CHAT).map(a => ({id: idOf(a), title: a.textContent.trim()}));
        chat(arg.ids[0]).querySelector('[role=button]').click();
      }
    } else if (arg.step === 'select') {  // its entry is the one above Delete, which is red
      const entries = $('.ds-dropdown-menu-option'), last = entries.pop();
      r.ok = !!last && last.matches('.ds-dropdown-menu-option--error') && entries.length > 1;
      if (r.ok) entries.pop().click();
    } else if (arg.step === 'mark') {
      r.ok = marked;
      wrong.forEach(a => a.click());
    } else if (arg.step === 'act') {
      const button = arg.action === 'delete' ? erase : pin;
      r.ok = marked && (dialogs.length === 1 || !!button && !button.disabled);
      if (r.ok && !dialogs.length) button.click();
    } else if (arg.step === 'confirm') {
      const button = dialogs.length === 1 ? $('[role=button]', dialogs[0]).pop() : null;
      r.ok = !!button && marked && dialogs[0].innerText.includes(arg.ids.length)
        && button.matches('.ds-button--error') === (arg.action === 'delete');
      if (r.ok) button.click();
      else r.ok = !rows.length;  // the click before this one went through, but its answer got lost
    } else {  // done. If DeepSeek refused, the question is gone but the selection stays
      r.ok = !rows.length;
      r.refused = !r.ok && !dialogs.length;
    }
    redraw();
  } else if (op === 'messages') {  // the ones near what is in view, then scroll: 'up', 'end' or not at all
    const items = $(ITEM).map(i => [i.getBoundingClientRect().top, i]).sort((a, b) => a[0] - b[0]).map(x => x[1]);
    const area = scroller(items[0] || document.querySelector('.ds-virtual-list'));
    r = {ok: true, at: area ? area.scrollTop : 0, list: items.map(i => {
      const m = i.querySelector('.ds-message');
      if (!m) return null;
      const n = Math.abs(+i.getAttribute('data-virtual-list-item-key')), id = key(m);
      if (isUser(m)) {
        const text = m.querySelector('.ds-collapsible-text');
        const files = [...m.children].filter(c => !c.contains(text)).map(c => c.innerText.trim().split('\n')[0] || 'picture');
        return {n, id, who: 'user', text: text.innerText, files};
      }
      const th = m.querySelector('.ds-think-content .ds-markdown');
      const md = $('.ds-markdown', m).find(e => !e.closest('.ds-think-content'));
      return {n, id, who: 'bot', think: th ? blocks(th.children, [], 0) : [], answer: md ? blocks(md.children, [], 0) : []};
    }).filter(Boolean)};
    if (area && (arg || !items.length)) {  // a chat that has just loaded stays empty until its list is scrolled
      if (arg) area.scrollTop = arg === 'end' ? area.scrollHeight : Math.max(0, area.scrollTop - area.clientHeight * 0.7);
      area.dispatchEvent(new Event('scroll'));  // a page that isn't in view doesn't get this by itself
      redraw();
    }
  } else if (op === 'edit') {  // put arg.text in place of the user's message arg.id, with DeepSeek's own edit button, in steps
    const item = numbered(arg.id), open = item && item.querySelector('textarea');
    const buttons = item ? $('[role=button]', item).filter(b => !b.closest('.ds-message')) : [];
    r = {ok: false, gone: !item, seen: $(ITEM).map(i => i.getAttribute('data-virtual-list-item-key'))};
    // Only what is near the view is in the page. A long message gets much shorter as a box, so its top has to be in view.
    const area = scroller(item), down = area ? item.getBoundingClientRect().top - area.getBoundingClientRect().top : 0;
    if (area && arg.step === 'open' && (down < 0 || down > area.clientHeight - 60)) {
      area.scrollTop += down - 60;
      area.dispatchEvent(new Event('scroll'));
    } else if (arg.step === 'open') {  // under the message are Copy and Edit, which have no text, and "1 / 2" if it was changed before
      const change = buttons.filter(b => !b.parentElement.textContent.trim())[1];
      r.ok = !!open;
      r.refused = !open && !!change && change.getAttribute('aria-disabled') === 'true';
      if (!open && change && !r.refused) change.click();
    } else if (arg.step === 'fill') {
      r.ok = !!open;
      if (open) {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(open, arg.text);
        open.dispatchEvent(new Event('input', {bubbles: true}));
      }
    } else if (arg.step === 'send') {  // the last button is Send, the one before it Cancel
      const send = buttons.pop();
      r.ok = !!open && open.value.split(/\s+/).join() === arg.text.split(/\s+/).join() && !!send && !send.classList.contains('ds-button--disabled');
      if (r.ok) send.click();
    } else if (arg.step === 'cancel') {
      if (open && buttons.length > 1) buttons[buttons.length - 2].click();
    } else {  // sent. The box is gone then
      r.ok = !$(ITEM + ' textarea').length;
    }
    redraw();
  } else if (op === 'home') {
    location.href = '/';
  } else if (op === 'read') {
    const th = bot && bot.querySelector('.ds-think-content .ds-markdown');
    const md = bot && $('.ds-markdown', bot).find(e => !e.closest('.ds-think-content'));
    r = {ok: true, key: bot ? key(bot) : '', count: msgs.length, icon, off, hidden: document.hidden && !draws,
         think: th ? blocks(th.children, [], 0) : [], answer: md ? blocks(md.children, [], 0) : [],
         raw: bot && !md ? bot.innerText.trim().slice(0, 600) : '', last: last ? key(last) : '', error: error(),
         toast: document.querySelector('.ds-toast')?.innerText || ''};
  }
  return JSON.stringify(r);
})
"""


class ChatError(Exception):
    pass


class JsDisabled(ChatError):
    pass


class TabGone(ChatError):
    pass


class CantEdit(ChatError):
    """DeepSeek didn't let a message be changed. Nothing was sent."""


# --------------------------------------------------------------------------
# Transport: run PAGE_JS inside one Chrome tab via osascript (JavaScript flavour).
# Chrome is addressed by process ID, not by name: tools that launch a second copy of
# Chrome would otherwise receive some of these calls. The tab is looked up by ID in
# every window, so it can be moved around.
# --------------------------------------------------------------------------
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
  const add = (w, behind) => {  // an empty tab
    const t = chrome.Tab({url: 'about:blank'}), current = w.activeTabIndex();
    w.tabs.push(t);
    rest();
    if (behind) w.activeTabIndex = current;  // keep showing the tab the user has there
    return t.id();  // this tab's own ID, whatever else was opened meanwhile
  };
  if (op === 'open') {  // an empty tab for DeepSeek or, without an address, in a window for the tabs Lucy works in
    // If Lucy had to start Chrome (argv[3]), it comes with a window that only has a New Tab page. She takes that one.
    for (const end = Date.now() + 3000; argv[3] && !chrome.windows.length && Date.now() < end;) delay(0.1);
    const unused = argv[3] && chrome.windows().find(w => w.tabs.length === 1 && w.tabs[0].url() === 'chrome://newtab/');
    const fresh = () => {  // without its New Tab page, which would take focus once more
      const w = unused || chrome.Window().make();
      rest();
      const first = w.activeTab.id(), id = add(w);
      w.tabs.byId(first).close();
      return id;
    };
    if (!arg) return quietly(fresh);  // only a window for Lucy
    // Prefer the window that already has DeepSeek open: same profile, same login.
    const home = chrome.windows().find(w => w.tabs.url().some(u => u && u.startsWith(arg)));
    return quietly(() => home ? add(home, true) : fresh());
  }
  if (op === 'close') {  // pairs: a tab, and how its address must start for it to be closed
    const close = (id, start) => {
      for (const w of chrome.windows()) {
        const i = w.tabs.id().indexOf(id);
        if (i < 0) continue;
        if (!w.tabs.url()[i].startsWith(start)) return 'kept';  // it now shows another site
        w.tabs.byId(id).close();
        rest();
        return 'closed';
      }
      return '';
    };
    return quietly(() => {
      let said = '';
      for (let k = 2; k < argv.length; k += 2) {
        const now = close(argv[k], argv[k + 1]);
        if (argv[k] === arg && now) said = now;
      }
      return said;
    });
  }
  if (op === 'like') {  // the tabs of a site, as {id: address}
    const found = {};
    for (const w of chrome.windows()) {
      const ids = w.tabs.id();
      w.tabs.url().forEach((u, i) => { if (u && u.startsWith(arg)) found[ids[i]] = u; });
    }
    return JSON.stringify(found);
  }
  for (const w of chrome.windows()) {
    const i = w.tabs.id().indexOf(arg);
    if (i < 0) continue;
    if (op === 'info') {
      const t = w.tabs.byId(arg);
      return JSON.stringify({url: t.url(), title: t.title(), loading: t.loading()});
    }
    if (op === 'goto') { go(w.tabs.byId(arg), argv[3]); return ''; }
    if (op === 'beside') {  // a new tab in the same window, so the same profile and logins
      return quietly(() => add(w, argv[3]));
    }
    if (op === 'js') return w.tabs.byId(arg).execute({javascript: argv[3]});
    if (op === 'push') {  // copy files into the page, a piece at a time
      const t = w.tabs.byId(arg);
      JSON.parse(argv[3]).forEach((path, n) => {
        const file = $.NSFileHandle.fileHandleForReadingAtPath(path);
        if (!file.readDataOfLength) throw new Error("Lucy can't read " + path);
        t.execute({javascript: (n ? '' : 'window.__lucyFiles = [];') + 'window.__lucyFiles.push([]); ""'});
        for (;;) {
          const piece = file.readDataOfLength(3000000);
          if (!Number(piece.length)) break;
          t.execute({javascript: 'window.__lucyFiles[' + n + '].push(Uint8Array.from(atob("' +
            piece.base64EncodedStringWithOptions(0).js + '"), c => c.charCodeAt(0))); ""'});
        }
      });
      return '';
    }
    if (op === 'where') return JSON.stringify({title: w.name(), bounds: w.bounds()});
    if (op === 'done') {  // close the tab, but keep Lucy's window for the next one
      if (w.tabs.length > 1) w.tabs.byId(arg).close();
      else go(w.tabs.byId(arg), 'about:blank');
      return '';
    }
    // reveal: bring the tab to the front of its window, in case DRAW_JS couldn't be loaded and
    // DeepSeek only draws in view. This does not activate Chrome or take key focus; 'front'
    // does, for when the user has to do something there.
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
            raise ChatError("Could not start Google Chrome.")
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
            if op in ("js", "info", "where", "like"):  # the ones that come in great numbers
                answer = BRIDGE.ask(args, timeout or 30)
            if answer is None:
                with contextlib.nullcontext() if op == "push" else Turn():
                    p = subprocess.run(["osascript", "-l", "JavaScript", "-e", SCRIPT, *args], capture_output=True, text=True,
                                       timeout=timeout or 60)
                answer = p.stdout.rstrip("\n"), p.returncode and (p.stderr.strip() or "Chrome didn't respond.")
        except subprocess.TimeoutExpired:
            if timeout:
                return ""
            raise ChatError("Chrome didn't answer.") from None
        out, err = answer
        if not err:
            return out
        if "AppleScript is turned off" in err or "Allow JavaScript from Apple Events" in err:
            raise JsDisabled("Chrome isn't accepting scripts. Tick View > Developer > Allow JavaScript from Apple Events.")
        if "-1743" in err:
            raise ChatError("macOS blocked this app from controlling Chrome. Allow it in System Settings > "
                            "Privacy & Security > Automation, then run this again.")
        if "TAB_GONE" in err:
            raise TabGone("The Chrome tab was closed.")
        if "-600" in err or "-609" in err:
            raise TabGone("Chrome was closed.")
        # Leave out the wrapping: "0:9: execution error: Error: Error: ... (-2700)"
        raise ChatError(re.sub(r"^(.*?execution error: )?(Error: )*|\s*\((-2700|undefined)\)$", "", err))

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
        raise ChatError(f"Chrome didn't open {url}")

    def signed_in_tabs(self):
        """The other tabs that show DeepSeek and not its sign-in page, as {id: address}."""
        tabs = json.loads(self.run("like", SITE))
        return {i: url for i, url in tabs.items() if i != self.tab and "/sign_" not in url}

    def reveal(self):
        self.run("reveal", self.tab)

    def front(self):
        self.run("front", self.tab)


class ChromePage(ChromeTab):
    """A DeepSeek tab. It is closed again when this program ends."""

    def __init__(self):
        pid, started = start_chrome()
        super().__init__(pid, "")
        self.tab = self.run("open", SITE, started)
        # A helper that closes the tab when this program ends for any reason, even a force quit:
        # it waits on a pipe that only this process holds open.
        self.closer = subprocess.Popen(
            ["/bin/sh", "-c", 'read _; exec osascript -l JavaScript -e "$@"', "sh",
             SCRIPT, str(self.pid), "close", self.tab, SITE, self.tab, "about:blank"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, start_new_session=True)
        self.load(SITE)

    def close(self):
        """Close the tab now. True if it is gone, False if it was left open."""
        try:
            return self.closer.communicate(timeout=10)[0].strip() != "kept"
        except subprocess.TimeoutExpired:
            return False

    @staticmethod
    def close_all(pages):
        """Close several tabs in one go."""
        for pid in {page.pid for page in pages}:
            tabs = [page.tab for page in pages if page.pid == pid]
            try:
                ChromeTab(pid, "").run("close", *[x for tab in tabs for x in (tab, SITE, tab, "about:blank")], timeout=8)
            except ChatError:
                pass  # Chrome was closed
        for page in pages:
            page.closer.kill()

    def call(self, op, arg=None):
        out = self.run("js", self.tab, f"{PAGE_JS}({json.dumps(op)},{json.dumps(arg)})",
                       timeout=3 if op in ("state", "read", "home", "chats", "messages", "more") else None)
        try:
            answer = json.loads(out)
        except ValueError:
            answer = None
        # While the page is changing, Chrome answers with nothing at all, or with null.
        return answer if isinstance(answer, dict) else {"ok": False, "lost": True}


# --------------------------------------------------------------------------
# The chat in a tab
# --------------------------------------------------------------------------
class Chat:
    def __init__(self, page):
        self.page = page
        self.idle_icon = ""
        self.toggles = []
        self.want = [False, True]  # DeepThink, Smart Search
        self.sent = False          # whether the latest message reached DeepSeek
        self.sidebar = threading.RLock()  # held while something is done in the page's list of chats

    def wait_ready(self, timeout=30):
        end, prepared, seen = time.time() + timeout, 0, time.time()
        while time.time() < end:
            s = self.page.call("state")
            if s.get("ready"):
                seen = time.time()
            # Something else than the chat for this long is a check the user has to pass, or another sign-in page.
            if s.get("path", "").startswith("/sign_") or time.time() - seen > 12:
                self.signed_out()
                end, seen = time.time() + timeout, time.time()
            elif s.get("ready") and s.get("path") == "/" and not s.get("draws", True) and prepared < 2:
                prepared += 1  # if this fails twice, the chat still works while its tab is in view
                self.page.call("prepare", DRAW_JS)
                time.sleep(0.4)
            elif s.get("ready") and s.get("files"):
                self.page.call("drop")  # left over from a message that wasn't sent
            elif s.get("ready") and s.get("off"):
                self.idle_icon = s["icon"]
                return s
            elif s.get("ready") and s.get("draft"):
                self.page.call("fill", "")  # DeepSeek restored an unsent draft
            time.sleep(0.3)
        raise ChatError("The DeepSeek page never became ready. Look at the Chrome tab: it may need attention.")

    def signed_out(self):
        """Called while DeepSeek wants the user to sign in. Returns when that may be done."""
        raise ChatError("DeepSeek needs you to sign in, in its Chrome tab.")

    def new_chat(self):
        with self.sidebar:
            self.page.call("home")
        end = time.time() + 20
        while time.time() < end:  # until the old conversation is really gone
            state = self.page.call("state")
            if state.get("path") == "/" and state.get("ready") and state.get("count") == 0:
                break
            time.sleep(0.1)
        self.wait_ready()
        self.apply_switches()

    def chats(self):
        """{"id": the open chat's, "me": the account's name, "list": [{"id", "title", "group", "pinned"}]}, or None."""
        found = self.page.call("chats")
        return found if "list" in found else None

    def open_chat(self, chat):
        """Switch this tab to another chat."""
        with self.sidebar:
            self.click_chat(chat)

    def click_chat(self, chat):
        before = self.page.call("messages").get("list")
        if before and self.page.call("state").get("path", "").endswith(chat):
            self.wait_ready()
            return
        if not self.page.call("open", chat).get("ok"):
            before = None
            if not self.find_chat(chat):
                raise ChatError("That chat isn't in DeepSeek's list any more.")
        started = time.time()
        while time.time() - started < 15:
            time.sleep(0.05)
            if self.page.call("state").get("path", "").endswith(chat):
                now = self.page.call("messages").get("list")
                if now and (now != before or time.time() - started > 2):
                    self.wait_ready()
                    return
        raise ChatError("DeepSeek didn't open that chat.")

    def find_chat(self, chat):
        """Open a chat this tab's list doesn't have: one that another tab began, or an old one. Whether that worked."""
        self.new_chat()  # this loads the list again
        end = time.time() + 10
        while time.time() < end:
            if self.page.call("open", chat).get("ok"):
                return True
            self.page.call("more")
            time.sleep(0.3)
        return False

    def where(self):
        """The path of the page, such as "/" for an empty chat."""
        end = time.time() + 8
        while time.time() < end:
            at = self.page.call("state").get("path")
            if at:
                return at
            time.sleep(0.1)
        raise ChatError("DeepSeek's page stopped answering.")

    def go_to(self, chat, begun):
        """Make sure the tab shows this chat, or an empty one if it hasn't begun. It may show another one, from another
        task or because the user clicked there."""
        at = self.where()
        if chat and not at.endswith(chat):
            self.open_chat(chat)
        elif not chat and not begun and at != "/":
            self.new_chat()

    def history(self, seconds=10):
        """The open chat's messages, oldest first, and whether that is all of them. DeepSeek only keeps
        the ones near what is in view in the page, so this scrolls from the end to the start."""
        seen, tops, end = {}, 0, time.time() + seconds
        for _ in range(2):
            self.page.call("messages", "end")
        while time.time() < end and tops < 3:
            part = self.page.call("messages", "up")
            seen.update(((m["n"], m["who"] == "bot"), m) for m in part.get("list", []))
            tops += part.get("at", 1) <= 0
            time.sleep(0.03)
        self.page.call("messages", "end")
        return [seen[k] for k in sorted(seen)], tops == 3

    def manage(self, chats, action):
        """Do action, "pin", "unpin" or "delete", to chats, a list of ids. Deleting can't be undone."""
        with self.sidebar:
            try:
                for step in ("tidy", "menu", "select", "mark", "act", "confirm", "done"):
                    self.manage_step(step, chats, action, 15 if step == "done" else 4)
            except ChatError:
                try:
                    self.manage_step("tidy", chats, action, 3)
                except ChatError:
                    pass  # the first problem says more
                raise
            end = time.time() + 5
            while time.time() < end:
                now = {c["id"]: c["pinned"] for c in (self.chats() or {}).get("list", [])}
                if now or action == "delete":
                    if not any(c in now if action == "delete" else now.get(c) != (action == "pin") for c in chats):
                        return
                time.sleep(0.2)
        raise ChatError(f"DeepSeek didn't {action} " + ("every chat." if len(chats) > 1 else "the chat."))

    def manage_step(self, step, chats, action, seconds):
        end, toast, listed = time.time() + seconds, "", 0
        while time.time() < end:
            answer = self.page.call("manage", {"step": step, "ids": chats, "action": action})
            if answer.get("ok"):
                return
            toast = answer.get("toast") or toast
            if answer.get("refused"):
                end = min(end, time.time() + 1)
            if step == "menu":
                self.page.call("more")  # it may be an older chat, which the page hasn't loaded yet
                now = len((self.chats() or {}).get("list", []))
                if now > listed:  # go on for as long as there are more
                    listed, end = now, time.time() + seconds
            time.sleep(0.1)
        raise ChatError(f"DeepSeek didn't {action} " + ("the chats" if len(chats) > 1 else "the chat") + (f": {toast}" if toast else "."))

    def rename(self, chat, title):
        with self.sidebar:
            self.type_name(chat, title)

    def type_name(self, chat, title):
        for step in ("menu", "pick", "name", "enter"):
            end = time.time() + 4
            while not self.page.call("rename", {"id": chat, "step": step, "title": title}).get("ok"):
                if time.time() > end:
                    raise ChatError("DeepSeek didn't rename the chat.")
                time.sleep(0.25)
            time.sleep(0.25)
        for _ in range(15):
            if any(c["id"] == chat and c["title"] == title for c in (self.chats() or {}).get("list", [])):
                return
            time.sleep(0.2)
        raise ChatError("DeepSeek kept the chat's old name.")

    def arrived(self, text):
        """Whether text is the last message in the chat, for when sending it seemed to go wrong."""
        sent = [m["text"] for m in self.page.call("messages", "end").get("list", []) if m["who"] == "user"]
        return bool(sent) and sent[-1].split() == text.split()

    def accepts(self):
        """File extensions DeepSeek takes, such as {".png", ".pdf"}."""
        return set(self.page.call("accept").get("accept", "").lower().split(","))

    def upload(self, files, waiting, cancelled):
        """Attach files to the message being written. files: list of paths, at most 20 of 100 MB."""
        paths = [os.path.abspath(f) for f in files]
        about = [{"name": os.path.basename(p), "type": mimetypes.guess_type(p)[0] or ""} for p in paths]
        for _ in range(3):
            self.page.run("push", self.page.tab, json.dumps(paths))
            taken = self.page.call("attach", about).get("ok")
            for _ in range(8):  # they can take a moment to show; attaching again too early would double them
                taken = taken or self.page.call("uploads").get("files")
                if not taken:
                    time.sleep(0.2)
            if taken:
                break
        else:
            raise ChatError("DeepSeek's page didn't take the files.")
        size = sum(os.path.getsize(p) for p in paths)
        start, s = time.time(), {"files": []}
        while time.time() - start < 60 + size / 1e6 and not cancelled():
            time.sleep(0.15)
            s = self.page.call("uploads")
            got = s.get("files", [])
            if got and not s["off"] and (len(got) >= len(paths) or time.time() - start > 5):
                break  # Send lights up once everything has been read
            if not got and time.time() - start > 5:
                break
        for f in s.get("files", []):
            if f["note"]:
                waiting(f"DeepSeek couldn't read {f['name']}: {f['note']}")
        if len(s.get("files", [])) < len(paths):
            waiting(f"DeepSeek took {len(s.get('files', []))} of {len(paths)} files. {s.get('toast', '')}".strip())

    def send(self, text, files=(), waiting=lambda hint: None, cancelled=lambda: False):
        self.sent = False
        before = self.wait_ready()
        if files:
            self.upload(files, waiting, cancelled)
            if cancelled():
                self.page.call("drop")
                return None
        if self.page.call("fill", text).get("lost"):
            self.page.call("fill", text)
        end = time.time() + (25 if files else 5)
        while time.time() < end:
            time.sleep(0.05)
            answer = self.page.call("press")
            if answer.get("ok") or answer.get("lost") and self.was_sent(before):
                self.sent = True
                return before
        raise ChatError("DeepSeek's Send button stayed disabled.")

    def find_message(self, texts, seconds=15):
        """Scroll up to the message of the user that says texts[0]. The others are messages of theirs that come after it,
        so that it is told apart from one with the same words. Returns its id and the ids of all messages on the way."""
        wanted, seen, end = [text.split() for text in texts], set(), time.time() + seconds
        tops = 0
        for _ in range(2):
            self.page.call("messages", "end")
        while time.time() < end and tops < 3:
            part = self.page.call("messages")
            for m in reversed(part.get("list", [])):
                if m["id"] in seen:
                    continue
                seen.add(m["id"])
                if m["who"] == "user" and m["text"].split() == wanted[-1]:
                    wanted.pop()
                    if not wanted:
                        return m["id"], seen
            tops += part.get("at", 1) <= 0
            self.page.call("messages", "up")
            time.sleep(0.03)
        raise CantEdit("Lucy didn't find that message on DeepSeek's page.")

    def send_instead(self, text, texts, cancelled=lambda: False):
        """Put text in place of the message texts[0], see find_message(). DeepSeek then goes on from there, and keeps its files."""
        self.sent = False
        before = self.wait_ready()
        message, seen = self.find_message(texts)
        lost = 0
        for step in ("open", "fill", "send"):
            end = time.time() + 5
            while True:
                if cancelled():
                    self.page.call("edit", {"step": "cancel", "id": message})
                    return None
                answer = self.page.call("edit", {"step": step, "id": message, "text": text})
                seen.update(answer.get("seen", []))
                if answer.get("ok") or step == "send" and answer.get("lost") and self.page.call("edit", {"step": "sent", "id": message}).get("ok"):
                    break
                if answer.get("refused"):
                    raise CantEdit("DeepSeek doesn't let that message be changed any more.")
                if step == "open" and answer.get("gone") and lost < 3:  # the page moved on, so look for it again
                    lost += 1
                    seen |= self.find_message(texts)[1]
                if time.time() > end:
                    self.page.call("edit", {"step": "cancel", "id": message})
                    raise CantEdit("DeepSeek didn't let that message be changed.")
                time.sleep(0.1)
        self.sent = True
        return {**before, "seen": seen}

    def was_sent(self, before):
        """Whether a press that got no answer went through all the same, so nothing is sent twice."""
        end = time.time() + 2
        while time.time() < end:
            s = self.page.call("state")
            if s.get("ready"):
                if s["count"] > before["count"] or s["icon"] != self.idle_icon:
                    return True
                if s["draft"]:
                    return False
            time.sleep(0.1)
        raise ChatError("DeepSeek's page stopped answering.")

    def follow(self, text, show, waiting, cancelled=lambda: False, files=(), instead=()):
        """Send text, with files attached, and call show(snapshot, final, settle) as the reply grows, and
        waiting(hint) until it starts. Returns the final snapshot, or None if cancelled() turned true
        before the reply began. With instead, text takes the place of an earlier message, see find_message()."""
        before = self.send_instead(text, instead, cancelled) if instead else self.send(text, files, waiting, cancelled)
        if before is None:
            return None
        seen = before.get("seen")
        started = time.time()
        last, changed, live, stopped = None, started, False, False
        revealed, checked, hinted, scrolled = 0, False, False, started
        while True:
            if cancelled() and not stopped:
                stopped = True
                self.stop_reply()
            s = self.page.call("read")
            if not s.get("ok"):
                time.sleep(POLL)
                continue
            busy = s["icon"] != self.idle_icon
            # After a change, the messages that came later are gone, and older ones may be in view for a moment.
            new = s["key"] not in seen if seen else s["key"] != before["key"] or s["count"] > before["count"]
            if s["key"] and new:
                # raw without think or answer is an error message instead of a reply
                live = live or bool(s["think"] or s["answer"] or (s["raw"] and not busy))
                snap = (s["think"], s["answer"], s["raw"])
                if busy or snap != last:
                    changed = time.time()
                last = snap
                settle = SETTLE_HIDDEN if s["hidden"] else SETTLE
                if not s["answer"]:
                    settle = 8  # a note such as "Analyzing image" isn't the reply yet
                final = live and time.time() - changed >= settle
                if final and s["hidden"] and not checked:
                    self.page.reveal()  # look once with the tab visible before calling it done
                    changed, checked, final = time.time(), True, False
                if live:
                    show(s, final, settle)
                if final:
                    return s
            if not live:
                if stopped and not busy:
                    return None
                if s.get("error") and not busy and (s["last"] not in seen if seen else s["last"] != before.get("last")):
                    raise ChatError(s["error"])
                if not busy and BUSY.search(s.get("toast", "")):
                    raise ChatError(s["toast"])
                if time.time() - scrolled > 5:
                    scrolled = time.time()
                    self.page.call("messages", "end")  # the reply may be below what is in view
                hint = ""
                if s["hidden"] and time.time() - revealed > 2:
                    if revealed and not hinted:
                        hinted = True
                        hint = "Chrome is fully covered or minimised. Leave part of its window showing."
                    self.page.reveal()
                    revealed = time.time()
                waiting(hint)
                if not busy and time.time() - started > START_TIMEOUT:
                    raise ChatError("No reply started. Look at the Chrome tab: it may be showing a check or an error.")
            time.sleep(POLL)

    def stop_reply(self):
        if self.page.call("state").get("icon") != self.idle_icon:
            self.page.call("press")  # while streaming, the Send button is Stop

    def apply_switches(self):
        """Set DeepThink and Smart Search on the page to what was chosen here."""
        for attempt in range(20):
            self.toggles = self.page.call("state").get("toggles", self.toggles)
            wrong = [i for i, t in enumerate(self.toggles) if i < len(self.want) and t["on"] != self.want[i]]
            if self.toggles and (not wrong or wrong == [1] and attempt >= 4):
                return  # DeepSeek may turn Smart Search off by itself; that is no reason to stop working
            for i in wrong:
                self.page.call("toggle", i)
            time.sleep(0.3)
        raise ChatError("DeepThink didn't switch. Look at the Chrome tab.")
