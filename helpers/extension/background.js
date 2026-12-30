// Opens tabs for Lucy in a group of their own, without leaving the tab the user is in. It doesn't see what is on any page.
// Lucy's app can't be called from here directly: Chrome starts helpers/chrome_host.py, which passes the messages on.
const GROUP = {title: 'Lucy', color: 'pink'};
let port = null, last = Promise.resolve();

const does = {
  async windows() {
    const all = await chrome.windows.getAll({windowTypes: ['normal']});
    return {windows: all.filter(w => !w.incognito).map(w => w.id)};
  },

  // A new tab in the Lucy group of this window, or of the one that has the first of these tabs that is still open.
  async open({window, beside}) {
    let windowId = window;
    for (const id of beside) {
      const tab = await chrome.tabs.get(id).catch(() => null);
      if (tab) {
        windowId = tab.windowId;
        break;
      }
    }
    const [known] = await chrome.tabGroups.query({windowId, title: GROUP.title});
    const tab = await chrome.tabs.create({windowId, active: false, url: 'about:blank'});
    if (known) {
      await chrome.tabs.group({groupId: known.id, tabIds: [tab.id]});
    } else {
      const id = await chrome.tabs.group({tabIds: [tab.id], createProperties: {windowId}});
      await chrome.tabGroups.update(id, {...GROUP, collapsed: true});
    }
    return {tab: tab.id};
  },

  // Unfold the group of this tab, so the user sees what is in it.
  async unfold({tab}) {
    const {groupId} = await chrome.tabs.get(tab);
    if (groupId >= 0) await chrome.tabGroups.update(groupId, {collapsed: false});
    return {done: groupId >= 0};
  },
};

function connect() {
  if (port) return;
  const mine = port = chrome.runtime.connectNative('app.lucy.terminal');
  mine.onMessage.addListener(({id, op, ...rest}) => {
    last = last.then(async () => {  // one at a time, or two scripts could make a group each
      let answer;
      try {
        answer = await does[op](rest);
      } catch (e) {
        answer = {error: String(e.message || e)};
      }
      try { mine.postMessage({id, ...answer}); } catch (_) {}
    });
  });
  mine.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;  // Lucy isn't on this Mac any more, or was moved
    if (port === mine) port = null;
  });
}

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.windows.onFocusChanged.addListener(connect);
chrome.alarms.onAlarm.addListener(connect);
chrome.alarms.create('connect', {periodInMinutes: 0.5});
connect();
