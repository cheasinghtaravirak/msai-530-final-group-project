import os

from retail_common.settings_base import *  # noqa: F403

INSTALLED_APPS += ["reporting", "forecasting", "replenishment", "insights", "jobs"]  # noqa: F405
EVENT_HANDLER_MODULES = ["reporting.handlers", "replenishment.handlers"]
ORDER_URL = os.environ.get("ORDER_URL", "http://order:8000")  # S7 sales summary for J1

# Local LLM (design doc §9.4)
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "claude")  # "claude", "ollama" or "fake"
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
