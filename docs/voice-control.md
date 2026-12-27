# Voice control

Hold the command key (Right Ctrl unless you chose another), say what you want, let go. Recognition runs on your computer with
the default settings, and the words never go to the model, with one exception: what you want to be shown after "show me how to".
Commands are in English.

| Say | What happens |
|---|---|
| "switch to Notepad", "go back", "open Calculator" | windows and apps |
| "snap left", "maximize", "move this window to the other screen" | the window you are in |
| "scroll down", "next tab", "again" | moving around |
| "show numbers", then "seven" | every button gets a number; say one to press it |
| "click Settings", "where is the search box" | press a control by its name, or only point at it |
| "find training loss", "select this sentence" | text |
| "replace loss with accuracy", "delete this line", "undo that" | changes text; "undo that" takes it back |
| "copy", "paste", "press control f" | keys from a short list |
| "new tab", "reload", "search for sea otters" | in a browser |
| "show me how to freeze the top row" | rings show you where to click, step by step |
| "help" | the list for the window you are in |

Join commands with "then": "switch to Chrome, then new tab". If a step fails, the rest is not done.

You can also type a command in the panel with a `>` in front: `> show numbers`.

**Ctrl+Alt+Backspace stops everything**, including an answer that is being written. Typing or using a shortcut stops a
command too. Voice control does not start when it cannot have its stop key.

## What it never does

- It never presses a button or link whose name says that it pays, sends, deletes, installs or signs in. Those are for your hand.
  The list of such words is English. In an app in another language those buttons ask first, like any other button,
  but links open.
- It never presses Enter or Delete, closes a window with Alt+F4, or uses the Windows key.
- It never presses keys in a terminal it recognises, and it neither reads nor acts inside the password managers it
  recognises. Moving or resizing their window works.
- Other buttons ask first: tap the command key within ten seconds to say yes. Links, tabs, lists and menus open at once. After the wake
  word, only tabs and text boxes do.
- After the wake word, without the key, only commands that change the view work. A video or another person can say those words
  too.

## "Show me how"

Your own model works out the steps, so it gets what you asked for and the name of the app. It does that better when it knows which buttons the window has, so a card lists their names
and the address they would go to. If you say no, it tries without them. It only points; you click.

## VS Code

Go to a line, find, rename, select a function, open a file by name and more need a small extension that comes with the app:

```powershell
.venv\Scripts\jarvis vscode            # install; then "Developer: Reload Window" in VS Code
.venv\Scripts\jarvis vscode --remove
```

It listens on a named pipe on this computer that only your Windows user can reach, and it knows a fixed list of actions. The
app checks that VS Code itself is at the other end.

## Turning it off

The tray menu has a switch. `enabled = false` under `[control]` removes it for good. Off means no command key, no stop key and
no other key noticed.
