"""LLM calls for briefings and "Why?" explanations (design doc §9.4).

The LLM only turns numbers computed by code into text. Every reply is checked twice: it must
match the prompt's shape, and every number in its text must appear in the input. A reply that
fails either check is retried once; after that the caller stores the prompt's code template.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import httpx
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from django.conf import settings

log = logging.getLogger(__name__)

SYSTEM = (
    "You write short summaries for retail store managers. Use only numbers that appear in the "
    "input JSON, exactly as given; never calculate or invent a figure. Be brief and plain. "
    "Write in English."
)
OLLAMA_SYSTEM = f"{SYSTEM} Reply with JSON only, matching the requested schema."
# Claude returns the JSON through the SDK's StructuredOutput tool; told to "reply with JSON" as well,
# it nested a JSON string inside the text field.
CLAUDE_SYSTEM = f"{SYSTEM} Give your answer with the StructuredOutput tool; every string in it is plain prose."
TIMEOUT_SECONDS = 60
TEMPLATE_MODEL = "TEMPLATE"


@dataclass(frozen=True)
class Prompt:
    version: str
    instructions: str
    schema: dict
    validate: Callable[[object], bool]
    template: Callable[[dict], dict]  # the code-built fallback, also what FakeProvider returns


@dataclass
class Result:
    output: dict
    status: str  # OK or FALLBACK
    model: str
    latency_ms: int


def user_message(prompt: Prompt, data: dict) -> str:
    return f"{prompt.instructions}\n\nInput JSON:\n{json.dumps(data)}"


class ClaudeProvider:
    """LLM_PROVIDER=claude: Claude through the Agent SDK, signed in with CLAUDE_CODE_OAUTH_TOKEN (a Claude plan)."""

    def __init__(self, model: str):
        self.model = model

    def reply(self, prompt: Prompt, data: dict) -> object:
        try:
            result = asyncio.run(asyncio.wait_for(self.ask(prompt, data), TIMEOUT_SECONDS))
        except Exception as exc:  # the SDK raises its own errors, TimeoutError and bare Exception
            raise ValueError(f"Claude call failed: {exc!r}") from exc
        if result is None or result.is_error or result.structured_output is None:
            raise ValueError(f"Claude returned no answer: {result and result.result}")
        return result.structured_output

    async def ask(self, prompt: Prompt, data: dict) -> ResultMessage | None:
        options = ClaudeAgentOptions(
            model=self.model,
            system_prompt=CLAUDE_SYSTEM,
            tools=[],  # no file, shell or web access: the reply is text about the input only
            setting_sources=[],  # ignore any Claude Code settings or CLAUDE.md in the container
            output_format={"type": "json_schema", "schema": prompt.schema},
        )
        result = None
        async for message in query(prompt=user_message(prompt, data), options=options):  # read to the end
            if isinstance(message, ResultMessage):
                result = message
        return result


class OllamaProvider:
    def __init__(self, url: str, model: str):
        self.url, self.model = url.rstrip("/"), model

    def reply(self, prompt: Prompt, data: dict) -> object:
        response = httpx.post(
            f"{self.url}/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "format": prompt.schema,
                "options": {"temperature": 0.2},
                "messages": [
                    {"role": "system", "content": OLLAMA_SYSTEM},
                    {"role": "user", "content": user_message(prompt, data)},
                ],
            },
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return json.loads(response.json()["message"]["content"])


class FakeProvider:
    """LLM_PROVIDER=fake: answers instantly with the prompt's template, for laptops without an LLM."""

    model = "fake"

    def reply(self, prompt: Prompt, data: dict) -> object:
        return prompt.template(data)


def provider() -> ClaudeProvider | OllamaProvider | FakeProvider:
    if settings.LLM_PROVIDER == "fake":
        return FakeProvider()
    if settings.LLM_PROVIDER == "ollama":
        return OllamaProvider(settings.OLLAMA_URL, settings.OLLAMA_MODEL)
    return ClaudeProvider(settings.CLAUDE_MODEL)


NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> set[Decimal]:
    found = set()
    for token in NUMBER.findall(text):
        try:
            found.add(Decimal(token.replace(",", "")).normalize())
        except InvalidOperation:
            continue
    return found


def allowed_numbers(data: dict) -> set[Decimal]:
    """Every number in the input, as given and rounded to 0, 1 and 2 decimals, so "1,240.50" may be written "1,241"."""
    allowed = set()
    for value in numbers_in(json.dumps(data)):
        allowed |= {value} | {value.quantize(Decimal(10) ** -d, rounding=ROUND_HALF_UP).normalize() for d in (0, 1, 2)}
    # ponytail: small counts ("top 3", "2 SKUs") are always allowed; tighten if the model abuses it.
    return allowed | {Decimal(n) for n in range(1, 6)}


def texts(output: object) -> list[str]:
    if isinstance(output, str):
        return [output]
    if isinstance(output, list):
        return [t for item in output for t in texts(item)]
    if isinstance(output, dict):
        return [t for item in output.values() for t in texts(item)]
    return []


def invented_numbers(output: dict, data: dict) -> set[Decimal]:
    allowed = allowed_numbers(data)
    return {n for text in texts(output) for n in numbers_in(text)} - allowed


def generate(prompt: Prompt, data: dict, llm=None) -> Result:
    """Ask the LLM twice at most; fall back to the template if both replies fail a check."""
    llm = llm or provider()
    started = time.monotonic()
    for attempt in (1, 2):
        try:
            output = llm.reply(prompt, data)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("%s attempt %d: LLM call failed: %s", prompt.version, attempt, exc)
            continue
        if not prompt.validate(output):
            log.warning("%s attempt %d: reply does not match the schema", prompt.version, attempt)
            continue
        if extra := invented_numbers(output, data):
            log.warning("%s attempt %d: numbers not in the input: %s", prompt.version, attempt, sorted(extra))
            continue
        return Result(output, "OK", llm.model, int((time.monotonic() - started) * 1000))
    return Result(prompt.template(data), "FALLBACK", TEMPLATE_MODEL, int((time.monotonic() - started) * 1000))
