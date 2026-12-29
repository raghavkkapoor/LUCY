# Lucy for macOS

Lucy runs tasks on this Mac. You type a task, DeepSeek writes a short Python
script for the next step, Lucy runs it and sends the output back, and that
repeats until the task is done. Lucy is a normal Mac app. This folder is
self-contained; nothing in it imports from the Windows code.

## Running it

Open `dist/Lucy.app`. To install it, drag it to Applications. It has everything
in it except Google Chrome, which you need too.

Closing the window doesn't stop Lucy; a click on her Dock icon brings it back.
Cmd+Q quits, and closes her DeepSeek tab.

## Building it

```bash
app/build.sh
```

That makes `dist/Lucy.app` for Apple silicon and Intel, macOS 12 or later. It
needs Apple's command line tools (`xcode-select --install`), and Python 3.11 from
python.org with `requests` and `beautifulsoup4`. `app/build.sh dmg` also makes
`dist/Lucy.dmg`.

**Giving it to other people.** Without a Developer ID, macOS stops the app on
other Macs, and people have to allow it in System Settings ▸ Privacy & Security.
To avoid that you need a paid Apple Developer account. Sign it with your ID, have
Apple check it, and attach the result:

```bash
SIGN="Developer ID Application: Your Name (TEAMID)" app/build.sh dmg
```

```bash
xcrun notarytool submit dist/Lucy.dmg --keychain-profile YOUR_PROFILE --wait
```

```bash
xcrun stapler staple dist/Lucy.dmg
```

Without an ID, macOS also takes each new build for another app, so you have to
give the permissions again after building.

## One-time setup

The first time, Lucy shows the permissions she needs. macOS only accepts these
from you: click **Allow** next to each, and switch Lucy on in the list that
opens. You can start without them. **Lucy ▸ Permissions…** or `/permissions`
shows them again.

| Permission | What it's for |
| --- | --- |
| Accessibility | Lets Lucy switch on **View ▸ Developer ▸ Allow JavaScript from Apple Events** in Chrome. Without it, Lucy asks you to tick that |
| Screen Recording | Screenshots |
| Full Disk Access | No separate question for each folder |
| Other apps | One question for each of ten common apps, such as Finder, Notes and Mail, asked one after the other. They are opened hidden for it and closed again |

These are broad: the scripts Lucy runs have them too, and Full Disk Access
includes Mail and Messages. While the Chrome setting
is on, any app you have allowed to control Chrome can run scripts in your open
tabs. You can switch everything off again in System Settings ▸ Privacy &
Security, and in Chrome's Developer menu.

macOS still asks once the first time Lucy controls an app outside those ten, and
it may ask again about screen recording from time to time.

## Modes

| Mode | Status |
| --- | --- |
| Browser (limited time only) | Talks to DeepSeek through a tab in your own Chrome |
| API (standard) | Not available yet, coming soon |

If you are not signed in to DeepSeek, or it wants to check that you're human,
Lucy brings Chrome forward. Take your time: once you're through, in that tab or
another one, Lucy comes back to the front and carries on.

Whether you're logged in, and as whom, shows at the top right of Lucy's window.

Smart Search is always on. DeepThink starts off, for faster replies: the switch
at the bottom right turns it on, and so does `/think`.

## Chats

The sidebar on the left lists the chats of your DeepSeek account. Click one to
open it: Lucy shows its earlier tasks, and your next task goes on in that chat.
**+ New chat** or `/new` starts an empty one. While a task runs you can't open
another chat: the browser version works in one tab, so it can't do several tasks
at once.

The open chat's title is above the history. DeepSeek makes it up after the first
message. Click it, or type `/rename`, to change it: Enter saves it on DeepSeek
too, Esc cancels.

Point at a chat in the sidebar and click the **⋯** at its end to rename, pin or
delete it. To pin or delete several at once, click **Select** at the top, tick
the chats, and click **Pin** or **Delete** at the bottom; Esc stops selecting.
Deleting asks first, because it removes the chats from your DeepSeek account for
good. All of this also happens on DeepSeek's site. Sharing and searching chats
is only possible there.

The button left of the title hides and shows the sidebar. In a narrow window it
starts hidden.

## While Lucy works

Each task has one pink status line in the history: what Lucy is doing, for how
long, and the latest output of a running command. Click it to show or hide what
DeepSeek thought and the commands behind it, and click a command for its code
and output.

**You can type at any time.** A message sent during a task waits above the task
box. **Send now** below it, or `/now`, stops what is going on and sends it
straight away, in the same chat: DeepSeek is told what was stopped and what the
code had printed so far. Otherwise it starts after the current task.

**Commands have no time limit.** Only after 6 hours on one task does Lucy stop
the work and ask DeepSeek for a different approach. Change `TASK_HOURS` in
`helpers/Constants.py` for more or less.

**One chat, one tab.** Every task goes to the same DeepSeek chat until you open
another one. Lucy only moves to a new one if DeepSeek says the chat is full or keeps
failing; it then takes along what happened so far. If its tab was closed, it
opens the same chat in a new one.

**Nothing is sent or run twice.** If a reply gets lost, Lucy asks for it again
instead of repeating your message, and a command that DeepSeek writes twice in
one reply runs once.

## Manual and auto

The Manual/Auto switch at the bottom right decides what happens when Lucy wants to run a
command. Click it, or use `/auto`.

- **Manual** (the default): Lucy shows the code and waits. Click **Run** or
  **Deny**, type `y` or `n`, or type what to do instead. After a denial,
  DeepSeek is told and tries something else.
- **Auto**: every command runs without asking. Switching to auto also runs a
  command that is waiting.

Lucy always starts in manual.

## Attachments and screenshots

Attach files and folders to a task: drop them on the window, click the paperclip in the task box,
type `/attach`, or press Cmd+V to paste a copied file, folder or picture. Each
one shows as a small preview. Click it to open it, or ✕ to remove it.

DeepSeek gets up to 20 files of 100 MB each per message. From a folder, that is
the first 20 it can read, nearest the top, without hidden files, `node_modules`
and the like. It also gets the folder's location and the names of the first 40
files, and Lucy's scripts can use everything in it.

**Huge files are cut to fit.** DeepSeek refuses a message with too much text in
it. Lucy sends short files whole, and only the start and end of ones that are too
long, with a note where the whole file is so that scripts can read the rest. If
DeepSeek still finds it too much, Lucy sends less in a new chat. The limits are
`ROOM` and `FOLDER_ROOM` in `helpers/files.py`.

Files DeepSeek doesn't read, such as zip and mp4, aren't uploaded; Lucy's
scripts get their location instead.

DeepSeek can also look at its own work. In the scripts it writes:

| Call | What DeepSeek sees |
| --- | --- |
| `screenshot()` | the whole screen, every display |
| `screenshot("Safari")` | one window, by app or title |
| `page.screenshot()` | the web page Lucy is working on |
| `attach(path)` | any file |

A script that has checked its own work can call `done("result")`. That ends the
task straight away, without waiting for another reply from DeepSeek.

These pictures are uploaded to DeepSeek, and show as previews in the step that
took them. In auto mode that happens without asking, so close anything on
screen you don't want uploaded, or use manual mode.

## Commands and keys

Type `/` to open the command menu.

| Type | What it does |
| --- | --- |
| `/new` | Start a new chat |
| `/attach` or Cmd+V | Choose files or folders to attach, or paste a copied one |
| `/rename` | Rename the open chat |
| `/think` | Turn DeepThink on or off |
| `/now` | Send the waiting message now, stopping the current task |
| `/auto` | Switch between manual and auto |
| `/quit`, `quit` or `exit` | Close Lucy and its DeepSeek tab |
| `/permissions` | See what macOS lets Lucy do |
| Esc, or the ■ in the task box | Stop the current task. Esc first closes an open menu, or cancels renaming |
| Page Up, Page Down | Scroll the session history |
| Enter, or the ↑ in the task box | Send |
| Shift+Enter | New line |
| Cmd or Ctrl with C, V, X, A, Z | Copy, paste, cut, select all, undo |

## Good to know

**Lucy uses your everyday Chrome.** The scripts it runs can use the sites you
are signed in to. Lucy's own browser tool only touches tabs it opened, and each
glows pink around the edges while a task is running, with a "Lucy is using this
tab" label at the top. Those tabs stay open afterwards so you can see the result.

**Lucy works in the background.** DeepSeek's tab and the tabs Lucy works in are
in separate windows, and Chrome can be covered the whole time. macOS brings
Chrome forward when a script opens or closes a window, adds a tab, or opens a
local file; Lucy puts the app you were using back in front straight away. That
happens as Lucy starts and quits, and rarely in between.

**Pictures of a covered page are copies.** Chrome doesn't draw a page you can't
see, so Lucy has a second, invisible Chrome draw a copy. Embedded frames, and
pictures that need a sign-in, may be missing from it.

**It depends on DeepSeek's current page.** A redesign can break the selectors
in `PAGE_JS` in `deepseek_chat.py`.

**If something goes wrong,** `~/Library/Application Support/Lucy/engine.log` says
more.

## The terminal version

`./Lucy.command` starts the older version that runs in a terminal. It works the
same way, but has a profile picture and a simpler text box, and macOS keeps its
permissions for the terminal.

## Files

| File | Role |
| --- | --- |
| `app/Lucy.swift` | the app: window, menus, files, starting and quitting |
| `app/ui/` | what is in the window |
| `app/build.sh` | puts it all in `dist/Lucy.app` |
| `engine.py` | the agent loop. The app starts it and shows what it says |
| `deepseek_chat.py` | connection to Chrome and DeepSeek; also runs on its own as a plain DeepSeek chat |
| `helpers/lucy_tab.py` | `lucy_tab()`, the browser tool for generated scripts, and the process that runs them |
| `helpers/screen.py` | `screenshot()` and `attach()` for generated scripts |
| `helpers/files.py` | attachments: checking and shortening files |
| `helpers/permissions.py` | the one-time setup, and Chrome's setting |
| `helpers/history.py` | reads an earlier chat back as tasks |
| `helpers/Constants.py` | prompts and limits |

Only for the terminal version: `Lucy.command`, `main.py`, `requirements.txt`,
`helpers/widgets.py`, `helpers/pointer.py` and `helpers/keyboard.py`.
`helpers/CheckForIntrepreter.py` isn't used at the moment.
