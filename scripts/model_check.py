"""Does a model work as the assistant's brain? Real requests with the real prompt and tool list; the tools themselves are
stand-ins, so nothing opens, plays or rings.

    python scripts/model_check.py --url http://localhost:11434/v1 --model qwen3:8b
    python scripts/model_check.py --url https://api.groq.com/openai/v1 --model openai/gpt-oss-120b --key-env GROQ_API_KEY

The key is read from the environment or from .env in the settings folder, and is never printed."""
import argparse
import dataclasses
import json
import os
import sys
import threading
import time
from unittest.mock import MagicMock

from jarvis import config
from jarvis.control.guide import planner
from jarvis.control.service import GUIDE
from jarvis.core.agent import Agent
from jarvis.core.gate import Gate
from jarvis.core.llm import Client, LLMError
from jarvis.skills import registry

# what is said, the tool it needs, what must be in its arguments
TURNS = (("Open Notepad please", "open_app", "notepad"),
         ("Remind me in 25 minutes to call the dentist", "timer", "1500"),
         ("What will the weather be in Oslo tomorrow?", "weather", "oslo"),
         ("What time is it in Tokyo right now?", "world_time", "tokyo"),
         ("Who won the last Formula 1 race? Look it up.", "web_search", ""),
         ("What does the error in this window mean?", "screen_text", ""),
         ("Thanks, that's all.", "", ""))
RESULTS = {"weather": "Tomorrow in Oslo: snow, -4 to -1 degrees", "world_time": "Tokyo: 09:41, Tuesday",
           "web_search": [{"title": "Grand Prix result", "text": "Example Driver won the race on Sunday"}],
           "screen_text": "ModuleNotFoundError: No module named 'numpy'"}
LABELS = ["File", "Home", "Insert", "Page Layout", "Formulas", "Data", "Review", "View", "Help", "Paste", "Bold"]


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--url", required=True)
    a.add_argument("--model", required=True)
    a.add_argument("--key-env", default="")
    args = a.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    home = config.home_dir()
    cfg = config.Config(home, (config.Provider("check", args.url, args.model, args.key_env, timeout=180),),
                        env={**config.read_env(home / ".env"), **os.environ})
    client, called = Client(cfg), []

    def stand_in(tool):
        def run(given: dict) -> dict:
            called.append((tool.name, json.dumps(given).lower()))
            return {"ok": True, "result": RESULTS.get(tool.name, "done")}
        return dataclasses.replace(tool, run=run, effect="read", outgoing=False, cancellable=False)
    tools = [stand_in(t) for t in registry.build(client, *(MagicMock() for _ in range(5)))]
    good = 0
    for text, want, part in TURNS:
        agent, first, t0 = Agent(cfg, client, Gate(tools)), [], time.monotonic()
        called.clear()
        try:
            said = agent.ask(text, lambda piece, t0=t0, first=first: first.append(time.monotonic() - t0), threading.Event())
        except LLMError as e:
            print(f"FAIL  {text}: {e}")
            continue
        ok = bool(said.strip()) and (any(n == want and part in g for n, g in called) if want else not called)
        good += ok
        print(f"{'ok  ' if ok else 'FAIL'}  {time.monotonic() - t0:5.1f} s  {text}  ->  "
              f"{', '.join(n for n, _ in called) or 'no tool'}  |  {' '.join(said.split())[:90]}")
    t0 = time.monotonic()
    try:
        plan = planner(lambda text, cancel: client.complete(GUIDE, text, cancel=cancel))
        steps = plan("freeze the top row", "Excel", threading.Event(), LABELS)
    except LLMError as e:
        steps = print(f"FAIL  {e}")
    ok = bool(steps) and steps[0][1] == "View" and any("freeze" in c.lower() for _, c in steps)
    good += ok
    print(f"{'ok  ' if ok else 'FAIL'}  {time.monotonic() - t0:5.1f} s  show me how to freeze the top row  ->  "
          f"{' > '.join(c or s for s, c in steps or [])}")
    print(f"{good} of {len(TURNS) + 1}")
    return 0 if good == len(TURNS) + 1 else 1


if __name__ == "__main__":
    sys.exit(main())
