"""Test configuration: offline and deterministic (no .env key, no strict LLM requirement)."""

import os

os.environ["SYSMEASY_SKIP_DOTENV"] = "1"
os.environ["SYSMEASY_STRICT_LLM"] = "0"
os.environ.pop("GEMINI_API_KEY", None)
