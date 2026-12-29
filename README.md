# Lucy for macOS

Lucy runs tasks on your Mac. You type a task, DeepSeek writes a Python script for
it, Lucy runs the script and sends the output back, and that repeats until the
task is done. She has her own window, works in several chats at once, and talks to
DeepSeek through a tab in your own Chrome, so there is no API key to set up.

## Install

You need macOS 12 or later (Apple silicon or Intel), Google Chrome and a DeepSeek
account. Everything else is in the app.

1. Download the `.dmg` from the
   [latest release](https://github.com/raghavkkapoor/LUCY/releases/latest).
2. Open it and drag **Lucy Terminal** to Applications.
3. Open Lucy Terminal. macOS stops it the first time, because the app isn't signed
   with a paid Apple Developer ID. Go to **System Settings ▸ Privacy & Security**,
   scroll down and click **Open Anyway**. You only do this once per version.

## First start

Lucy asks for a mode, then for the permissions she needs.

| Mode | Status |
| --- | --- |
| Browser (limited time only) | Chats through a DeepSeek tab in your Chrome |
| API (standard) | Not available yet, coming soon |

macOS only accepts permissions from you. Lucy opens the right page in System
Settings for each one and goes on by herself once you've switched it on. You can
skip any of them. **Lucy Terminal ▸ Set Up Permissions…** in the menu bar shows
them again.

| Permission | What it's for |
| --- | --- |
| Accessibility | Lets Lucy switch on **View ▸ Developer ▸ Allow JavaScript from Apple Events** in Chrome. Without it, she asks you to tick that |
| Screen Recording | Screenshots, so DeepSeek can see its work |
| Full Disk Access | No separate question for each folder |
| Other apps | One question for each of ten common apps, such as Finder, Notes and Mail |

**These are broad.** The scripts Lucy runs have them too, and Full Disk Access
includes Mail and Messages. While the Chrome setting is on, any app you have
allowed to control Chrome can run scripts in your open tabs. You can switch
everything off again in System Settings ▸ Privacy & Security, and in Chrome's
Developer menu.

If you aren't signed in to DeepSeek, or it wants to check that you're human, Lucy
brings Chrome forward and comes back once you're through. The top right of her
window shows whether you're logged in, and as whom.

## Manual and auto

The switch at the bottom right decides what happens when Lucy wants to run a
script. `/auto` changes it too.

- **Manual** (the default): Lucy shows the code and waits. Click **Run** or
  **Deny**, type `y` or `n`, or type what to do instead.
- **Auto**: every script runs without asking.

Lucy always starts in manual. In auto mode, scripts and the pictures they take go
through without you seeing them first, so only use it for tasks you trust her with.

## Chats

The sidebar lists the chats of your DeepSeek account. Click one to go on in it, or
**+ New chat** for an empty one.

- **Several at once.** Lucy works in up to five chats at the same time, each in its
  own DeepSeek tab. The dot beside a chat fades in and out while she works in it.
- **Rename, pin or delete.** Click the **…** beside a chat, or right-click the chat.
  You can also click the title above the history to rename the open chat.
- **Many at once.** Click **Select**, tick chats or use **Select all**, then
  **Pin** or **Delete**. Esc stops selecting.

This all happens on DeepSeek's site too. Deleting asks first, because it removes
the chats from your account for good.

## While Lucy works

Each task has one status line with what she's doing, for how long, and the latest
output. Click it for the thinking and the scripts behind it, and click a script for
its code and output.

- **You can type at any time.** Your message waits until the task is done.
  **Send now** or `/now` stops the task and sends it straight away in the same chat.
- **Scripts have no time limit.** After 6 hours on one task, Lucy stops and asks
  DeepSeek for a different approach.
- **She works in the background.** Chrome can stay covered. When a task is done,
  Lucy opens the result for you, unless you asked her to keep it in the background.
- **DeepThink** starts off, for faster replies. The switch at the bottom right or
  `/think` turns it on. Web search is always on.

## Attachments and screenshots

Drop files or folders on the window, click the paperclip, type `/attach`, or paste
a copied file or picture with Cmd+V.

DeepSeek gets up to 20 files of 100 MB each per message. From a folder, that is the
first 20 it can read, without hidden files, `node_modules` and the like. Files that
are too long are cut to their start and end, and types DeepSeek doesn't read, such
as zip, aren't uploaded. Lucy's scripts can still use all of them on your Mac.

DeepSeek can also take a screenshot of your screen, of one window or of a web page
to check its work. **Those pictures are uploaded to DeepSeek,** and you can see them
in the step that took them.

## Commands and keys

Type `/` to open the command menu.

| Type | What it does |
| --- | --- |
| `/new` | Start a new chat |
| `/attach` | Choose files or folders to attach |
| `/think` | Turn DeepThink on or off |
| `/auto` | Switch between manual and auto |
| `/now` | Send the waiting message now, stopping the current task |
| `/quit` | Close Lucy and her DeepSeek tabs |
| Enter, Shift+Enter | Send, new line |
| Esc | Stop the current task |
| Page Up, Page Down | Scroll the chat |
| Cmd with +, -, 0 | Bigger, smaller or normal text |

Closing the window quits Lucy. She asks first if she's still working.

## Good to know

**Lucy uses your everyday Chrome,** so her scripts can use the sites you're signed
in to. Her browser tool only touches tabs it opened. They glow pink with a "Lucy is
using this tab" label while a task runs, and stay open afterwards.

**It depends on DeepSeek's current page.** If DeepSeek redesigns it, Lucy may stop
working until the selectors in `deepseek_chat.py` are updated.

**A new version needs the permissions again,** because macOS takes it for another
app.

**What Lucy keeps** is in `~/Library/Application Support/Lucy Terminal`. Your chats
are in your DeepSeek account.

## Building it

```bash
terminal/build.sh
```

That makes `dist/Lucy Terminal.app` for Apple silicon and Intel.
`terminal/build.sh dmg` also makes `dist/Lucy Terminal.dmg`. It needs Apple's
command line tools (`xcode-select --install`), Python 3.11 from python.org, and:

```bash
python3.11 -m pip install textual requests beautifulsoup4
```

With those packages, `python3.11 terminal/main.py` runs Lucy in your own terminal
instead.

With a paid Apple Developer account you can sign the app, so that macOS doesn't
stop it on other Macs. Have Apple check it afterwards with `xcrun notarytool submit`
and attach the result with `xcrun stapler staple`:

```bash
SIGN="Developer ID Application: Your Name (TEAMID)" terminal/build.sh dmg
```

## Files

| File | Role |
| --- | --- |
| `terminal/app/` | the Mac app: a window that draws the text screen |
| `terminal/main.py`, `terminal/window/` | what's in that window, made with [Textual](https://github.com/Textualize/textual) |
| `terminal/build.sh`, `terminal/python.sh` | put it all in one app |
| `browser_version.py` | the chats and their DeepSeek tabs |
| `deepseek_chat.py` | reads and controls DeepSeek's page |
| `engine.py` | runs the scripts DeepSeek writes |
| `helpers/talk.py` | the loop of one chat: ask, run, send the output back |
| `helpers/lucy_tab.py` | `lucy_tab()`, the browser tool for those scripts |
| `helpers/screen.py` | `screenshot()`, `attach()` and `show()` for those scripts |
| `helpers/files.py` | attachments |
| `helpers/permissions.py` | the macOS permissions, and Chrome's setting |
| `helpers/Constants.py` | the prompts and limits |

The earlier Windows version is on the
[`windows` branch](https://github.com/raghavkkapoor/LUCY/tree/windows).
