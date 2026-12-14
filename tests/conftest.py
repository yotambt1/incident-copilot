import os

os.environ.setdefault("DB_PATH", ":memory:")
os.environ.pop("ANTHROPIC_API_KEY", None)
