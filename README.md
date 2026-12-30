# Lucy

Lucy does tasks on your computer. You type what you want, DeepSeek writes a small
Python script for it, and Lucy runs that and sends the output back until the task is
done.

**[Website](https://lucy-agent.surge.sh)** ·
**[Download for macOS](https://github.com/raghavkkapoor/LUCY/releases/latest)** ·
**[Download for Windows](https://github.com/raghavkkapoor/LUCY/archive/refs/heads/windows.zip)**
(an early version, 0.1.0)

![Lucy's window: a task, and what came of it](website/lucy.png)

The rest of this page is about the macOS version. The Windows version is on the
[`windows` branch](https://github.com/raghavkkapoor/LUCY/tree/windows).

## Install

You need macOS 12 or later, a [DeepSeek API key](https://platform.deepseek.com/api_keys)
with some credit, and Google Chrome for tasks on websites.

1. Download the `.dmg` from the
   [latest release](https://github.com/raghavkkapoor/LUCY/releases/latest), open it and
   drag **Lucy Terminal** to Applications.
2. Open it from there. macOS stops it the first time, because the app isn't signed with a
   paid Apple Developer ID. Go to **System Settings ▸ Privacy & Security**, scroll down
   and click **Open Anyway**.
3. Paste your API key and click **Agree and set up**.

## What Lucy may do

macOS wants you to turn on each permission yourself. Lucy opens the lists one after
another and goes on by herself. **Lucy Terminal ▸ Set Up Permissions…** shows the page
again.

| | What it's for |
| --- | --- |
| Accessibility | Lets Lucy switch on **View ▸ Developer ▸ Allow JavaScript from Apple Events** in Chrome |
| Screen Recording | Screenshots, so DeepSeek can see its work |
| Full Disk Access | No separate question for each folder |
| Other apps | One question each for Chrome, Finder and System Events, and for any other app when a task first uses it |
| Chrome extension | Keeps Lucy's tabs in one group, see below |

**These are broad.** The scripts Lucy runs have them too, and Full Disk Access includes
Mail and Messages. While the Chrome setting is on, any app you have allowed to control
Chrome can run scripts in your open tabs. You can switch everything off again in System
Settings and in Chrome's Developer menu.

**Keep only one copy of Lucy on your Mac.** macOS gives its OK to one exact version, so an
older copy and a newer one lock each other out. A new version needs the permissions again
for the same reason.

## Lucy in Chrome

Lucy uses your everyday Chrome, so she can work on the sites you're signed in to. Her tabs
open in the window you're using, folded away in a pink **Lucy** group. The tab you're in
stays in front. Click the group to watch her work. Her tabs glow pink and say "Lucy is
using this tab".

Only an extension can make tab groups, so the setup asks you to add one: turn on
**Developer mode** on Chrome's extensions page, and drag the folder **Lucy for Chrome** onto
it. It can open and group tabs, and can't read your pages. Without it, Lucy's tabs get a
window of their own.

When a task ends with a web page, Lucy opens it if you're in her window. If you're busy in
another app, she only unfolds the group.

## Using Lucy

- **Manual or auto.** In manual, the default, Lucy shows each script and waits for **Run** or
  **Deny**. In auto, every script runs without asking, so only use it for tasks you trust
  her with.
- **Several chats at once.** The dot beside a chat fades in and out while Lucy works in it,
  and turns yellow when she needs you. Right-click a chat to rename, pin or delete it.
- **Type while she works.** Your message waits until the task is done. **Send now** sends it
  straight away, and the square button stops her.
- **Edit or resend** a message with the buttons below it. This replaces it and everything
  after it.
- **Attach** up to 50 files, folders or pictures: drop them on the window, paste them, or
  click the paperclip.
- **Your instructions** are what Lucy should know or do in every chat. Click your name at the
  top right. That's also where your credit, tokens and API key are.
- **No internet, or closed in the middle?** Lucy waits for the internet and carries on by
  herself. After a crash or a power cut, click **Continue** in the chat.

| Type | What it does |
| --- | --- |
| `/new` | Start a new chat |
| `/attach` | Choose files or folders to attach |
| `/think` | Turn DeepThink on or off |
| `/auto` | Switch between manual and auto |
| `/now` | Send the waiting message now |
| `/quit` | Close Lucy |
| Enter, Shift+Enter | Send, new line |

## Your data

- **DeepSeek gets** your messages, attachments, the output of the scripts, and any
  screenshots they take. The whole chat goes along with each message, so a new chat for a
  new subject uses fewer tokens.
- **Your Mac keeps** the chats, settings and token counts in
  `~/Library/Application Support/Lucy Terminal`. Your API key is there too, as plain text
  in `api-key.txt` that only your user account can open. Lucy's scripts run as you, so they
  could read it.

## Building it

You need Apple's command line tools (`xcode-select --install`) and Python 3.11 from
python.org.

```bash
python3.11 -m pip install textual requests beautifulsoup4
terminal/build.sh dmg
```

That makes the app and the `.dmg` in `dist/`. With a paid Apple Developer account, put
`SIGN="Developer ID Application: Your Name (TEAMID)"` in front to sign it.

| File | Role |
| --- | --- |
| `terminal/` | the app: its window, what's on screen, and the build script |
| `talks.py`, `helpers/talk.py` | the chats, and the loop of one: ask, run, send the output back |
| `deepseek.py` | DeepSeek's API |
| `engine.py` | runs the scripts DeepSeek writes |
| `helpers/lucy_tab.py`, `helpers/chrome.py` | the browser tool for those scripts |
| `helpers/extension/`, `helpers/tab_group.py`, `helpers/chrome_host.py` | the Chrome extension, and how Lucy talks to it |
| `helpers/screen.py` | screenshots, and showing results |
| `helpers/permissions.py` | the macOS permissions |
| `helpers/Constants.py` | the prompts and limits |
| `website/` | the landing page |
