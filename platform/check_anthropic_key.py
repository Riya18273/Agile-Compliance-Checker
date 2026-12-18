"""Checks that the Anthropic key in your .env works and the account has credit. One 1-token call with the small model.
Prints only the result. The key is never printed.   Run from the project folder:  python platform\\check_anthropic_key.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_bridge

agent_bridge.agent()
from agent.env import load_env

load_env()
if not os.environ.get("ANTHROPIC_API_KEY"):
    raise SystemExit("No ANTHROPIC_API_KEY found in .env or the environment. (Is an old $env:ANTHROPIC_API_KEY set in this window? Names only are checked, never values.)")

import anthropic
from engine import Registry

model = Registry().model_for("checker")
try:
    r = anthropic.Anthropic().messages.create(model=model, max_tokens=1, messages=[{"role": "user", "content": "ok"}])
    print(f"OK: the key works and the account has credit (model {model}, {r.usage.input_tokens} input tokens used).")
except anthropic.BadRequestError as e:
    msg = str(e).lower()
    print("FAILED: credit balance is too low. Add credits (Plans and Billing), or ask your admin." if "credit balance" in msg
          else "FAILED: " + ("the key is not scoped to a workspace. Create a key in the Default workspace." if "workspace" in msg else str(e)[:300]))
except anthropic.AuthenticationError:
    print("FAILED: the key was rejected (401). It is wrong, revoked or truncated. Create a new one and paste it into .env by hand.")
except anthropic.NotFoundError:
    print(f"FAILED: model {model} not available to this key. Set AGENT_MODEL_SMALL to a model your account can use.")
except anthropic.RateLimitError:
    print("The key works, but you are rate limited right now. Try again in a minute.")
