# Security model

An assistant that reads web pages and can act on your computer has one central problem: text written by a stranger ends up in
front of the model, and models can be talked into things. So nothing here relies on the model behaving. The rules are in code,
in [`core/gate.py`](../src/jarvis/core/gate.py) and [`skills/browse.py`](../src/jarvis/skills/browse.py).

## What is enforced

| Rule | Why |
|---|---|
| Arguments must match the tool's schema; unknown arguments are refused | a smuggled extra argument changes the target |
| Tools that send or cannot be undone wait for your approval of the exact arguments | the model cannot approve itself |
| After your screen, clipboard, open windows or an MCP result entered the conversation, tools that reach an address the model picks (`open_url`, `browse`, every MCP tool) ask first, until you start a new conversation | a page cannot make it carry your data out in a link |
| A card shows hidden and direction-changing characters as codes; what is too long to show cannot be approved | the card cannot read differently from what runs |
| A card longer than 300 characters cannot be approved by voice | you only heard part of it |
| No answer in time, a new message or Stop means no | silence is not consent |
| Browsing never submits forms, types outside search boxes, signs in or opens private network addresses | it runs in a fresh session without your cookies, and a form post is also blocked at the network |
| Terminals and installers cannot be opened | opening a shell is not a harmless "open app" |
| The keyboard watcher passes on only Ctrl, Alt, Shift, the keys of your own shortcuts and, with voice control, the command key, Esc and Enter. For any other key it says "some key", never which one; nothing is stored | watching for a shortcut must not mean reading what you type |
| Words spoken with the command key never reach the model, except what follows "show me how to"; the audit file gets the kind of command, not the words | a command that was misheard must not become a request |
| "Show me how" shows you the names of the buttons it would send, and to which address, before it sends them | they are names from your screen |
| Password managers are not read; likely keys and passwords are masked | the screen often holds more than you meant |
| Text from tools is fenced and marked as data; the fence cannot be closed from inside | helps the model; not relied on |

Every call, refused ones too, is a line in `audit.jsonl`.

## What it does not protect against

- **Your model provider sees the conversation**, including screen text you asked about. Use a local model if that matters.
- **Search words leave without asking.** `web_search` and `play_youtube` send the query to the search engine or YouTube, even
  after private text was read. The page's author cannot see those queries, but the search provider can. Add them to `always_ask`
  if that is too much.
- **Wrong answers.** A page can mislead the model about facts.
- **MCP servers you install** are programs running with your rights. The gate controls when the model calls them, not what they
  do.
- **Masking is pattern matching.** It catches common key shapes, not every secret.
- **DNS rebinding** while browsing: hosts are checked once per task, and Chrome resolves them again itself.
- **A voice can approve a short card.** "Approve" after the wake word or the talk key counts, and the app does not know who
  speaks. A video that says the wake word and then "approve" while a card is open could do it. Longer cards need a click.
- **Someone at your unlocked computer**, or in the room, can talk to it. Without the command key they can only change the view:
  scroll, switch windows, open an app, show numbers. `hands_free = false` turns those local commands off. The wake word still
  reaches the assistant, with its usual tools and cards; `wake_word = false` ends that too.
- The audit file and logs are plain text in your user folder.

## Reporting a problem

Please use GitHub's private reporting (Security > Report a vulnerability) rather than a public issue.
