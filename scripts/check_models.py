"""Day-1 verification (TALOS_BUILD.md §10.6): list models enabled on the key.

Run: uv run python scripts/check_models.py
Findings get pinned in docs/STACK_NOTES.md and .env — never print the key.
"""
from dotenv import load_dotenv

load_dotenv()

from openai import OpenAI  # noqa: E402

ids = sorted(m.id for m in OpenAI().models.list())
print(f"{len(ids)} models enabled on this key:")
for mid in ids:
    print(f"  {mid}")
