# Adding a tool

Write a function that takes the arguments and returns a dict or a string. Describe it in the list in
[`skills/registry.py`](../src/desk_assistant/skills/registry.py). That is all: the model sees it at the next start, and the gate
checks the arguments, asks when needed and writes the audit line.

```python
def coin(args: dict) -> dict:
    import secrets
    return {"ok": True, "side": secrets.choice(["heads", "tails"])}

Tool("flip_coin", "Flip a coin. Use it when the user asks for heads or tails.", obj(), coin),
```

With arguments and an effect outside this computer:

```python
Tool("post_note", "Add a note to the team board.",
     obj(("text",), text={"type": "string", "maxLength": 500}),
     post_note, effect="send"),
```

## The flags

| Flag | Set it when | What happens |
|---|---|---|
| `effect="read"` | it changes nothing (default) | runs |
| `effect="act"` | local and easy to undo | runs |
| `effect="send"` | it leaves this computer or cannot be undone | always asks |
| `private=True` | the result is the user's own data | outgoing tools ask from then on |
| `outgoing=True` | the model picks the address its arguments go to | asks once private data was read |
| `untrusted=True` | the result quotes text written by others | it is fenced as data |
| `cancellable=True` | it takes a while | the function gets a second argument, an event set by Stop |

If you are unsure about a flag, set it. An extra question is a smaller mistake than a leak.

## Good results

- Say what you could confirm: `{"ok": True, "verified": False, "message": "I pressed play but nothing changed"}`.
- For a failure, return `{"ok": False, "error": "..."}` in words the user could act on.
- Schemas support `type`, `description`, `enum`, `maxLength`, `pattern`, `minimum`, `maximum`, `items`, `maxItems`, `properties`
  and `required`. Anything else is refused at start, because it would not be enforced.

Already have an MCP server that does it? Then you need no code: see [`[mcp]`](configuration.md#mcpname).
