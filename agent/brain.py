"""Claude tool loop for the text prototype."""

import asyncio
import json
import re
from dataclasses import asdict
from inspect import isawaitable
from pathlib import Path
from time import monotonic
from typing import Awaitable, Callable

from anthropic import APIError
from playwright.async_api import Error

from browser import actions
from browser.fields import ENUM_FIELDS

from .prompt import SYSTEM_PROMPT
from .state import FieldValue, TaskState
from .tools import TOOLS

AFFIRM = (r"(?:yes|yeah|yep|yup|sure|ok(?:ay)?|correct|confirm(?:ed)?|go ahead|looks good|"
          r"that[’']?s (?:right|correct)|(?:save|create)(?: it| the lead)?(?: anyway)?)")
# A whole utterance of affirmations, e.g. "Yes.", "Yeah, save it.", "Yes please." Anything else is not a yes.
YES = re.compile(rf"(?:please\s+)?{AFFIRM}(?:[\s,.!]+(?:{AFFIRM}|please))*[.!]?", re.I)
SILENCE_PROMPTS = {
    "idle": "Tell me the lead details when you're ready.",
    "collecting": "I'm still here. Tell me the next detail, or say review when you're done.",
    "confirming": "Should I save this lead? Say yes, or tell me what to change.",
}
START_LEAD = re.compile(r"^(?:please\s+)?(?:help me\s+)?(?:create|add)\s+(?:a\s+)?(?:new\s+)?lead\b", re.I)
LABELS = {
    "first_name": "First name",
    "last_name": "Last name",
    "company": "Company",
    "email": "Email",
    "phone": "Phone",
    "source": "Source",
    "status": "Status",
}
COMPLETION = re.compile(
    r"\b(?:lead (?:has been |was |is )?(?:saved|created|verified)|"
    r"(?:i (?:have )?|i've )(?:successfully )?(?:saved|created|verified)\b|"
    r"(?:saved|created|verified) (?:the |your |a |this )lead)\b",
    re.I,
)


class TurnInterrupted(Exception):
    """Stop the conversation after the current browser action finishes."""


class Brain:
    def __init__(self, client, page, model: str, narrate: Callable[[str], Awaitable[None] | None], log_path: Path | None = None, *, voice: bool = False):
        self.client = client
        self.page = page
        self.model = model
        self.narrate = narrate
        self.log_path = log_path
        self.voice = voice
        self.model_options = {"output_config": {"effort": "low"}} if voice and model == "claude-haiku-5-5" else {}
        self.state = TaskState()
        self.history = []
        self.prompted_for_silence = False
        self.playback_ack = False
        self.review_heard = False
        self.interrupted = False
        self.generation = None
        self.on_action = lambda *_: None

    def interrupt(self):
        self.interrupted = True
        if self.generation:
            self.generation.cancel()

    def heard(self, text: str):
        self.state.last_spoken = " ".join(filter(None, (self.state.last_spoken, text)))
        if self.history and self.history[-1]["role"] == "assistant":
            self.history[-1]["content"] = self.state.last_spoken
        else:
            self.history.append({"role": "assistant", "content": self.state.last_spoken})

    def _check_interruption(self):
        if self.interrupted:
            raise TurnInterrupted()

    async def _narrate(self, text: str) -> None:
        result = self.narrate(text)
        if isawaitable(result):
            await result

    async def turn(self, text: str) -> str:
        text = text.strip()
        before = asdict(self.state)
        self.interrupted = False
        if text and self.playback_ack:
            self.state.last_spoken = ""
            self.history.append({"role": "user", "content": text})
        prior_review_heard = self.review_heard
        if text:
            self.review_heard = False
        events = []
        start = monotonic()
        try:
            if not text:
                reply = "" if self.prompted_for_silence else SILENCE_PROMPTS.get(self.state.step, "")
                self.prompted_for_silence = True
            elif self.state.step == "confirming" and YES.fullmatch(text):
                if self.playback_ack and not prior_review_heard:
                    reply = self.state.duplicate or self._review_text(self.state.review)
                else:
                    result = await self._run_tool("save", {}, events, confirmed=True)
                    reply = self.state.duplicate if result.duplicate else result.message
                    if result.ok:
                        reply += f" Open it in EspoCRM: {result.record_url}"
                    elif self.state.record_url:
                        reply = f"The record opened, but I couldn't verify its fields. Check {self.state.record_url}."
            else:
                if self.state.step == "confirming":
                    self.state.review = self.state.duplicate = None
                    self.state.step = "collecting"
                if self.voice and self.state.step == "idle" and START_LEAD.match(text):
                    # Opening a blank form requires no field inference and writes no record.
                    opened = await self._run_tool("open_new_lead", {}, events)
                    reply = await self._ask_claude(text, asdict(self.state), events) if opened.ok else opened.message
                else:
                    reply = await self._ask_claude(text, before, events)
        except TurnInterrupted:
            events.append({"interrupted": True})
            reply = ""
        except APIError as error:
            events.append({"error": type(error).__name__, "status": getattr(error, "status_code", None)})
            reply = "Sorry, I lost my connection to the language model. Please say that again."
        if text:
            self.prompted_for_silence = False
            if not self.playback_ack:
                self.history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": reply}])
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps({
                    "user": text, "before": before, "tools": events, "reply": reply,
                    "after": asdict(self.state), "elapsed_ms": round((monotonic() - start) * 1000),
                }) + "\n")
        return reply

    async def _ask_claude(self, text, before, events) -> str:
        messages = [*self.history]
        if not self.playback_ack:
            messages.append({"role": "user", "content": text})
        changed = {}
        for _ in range(8):
            started = monotonic()
            self._check_interruption()
            self.generation = asyncio.create_task(self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=SYSTEM_PROMPT + "\nState at turn start: " + json.dumps(before),
                tools=TOOLS,
                messages=messages,
                **self.model_options,
            ))
            try:
                response = await self.generation
            except asyncio.CancelledError:
                self._check_interruption()
                raise
            finally:
                self.generation = None
            events.append({"claude_ms": round((monotonic() - started) * 1000)})
            results = []
            review = None
            enum_error = False
            for block in response.content:
                if block.type != "tool_use":
                    continue
                result = await self._run_tool(block.name, block.input, events)
                if block.name == "set_field":
                    if result.ok:
                        changed.update(result.values)
                    elif block.input.get("field") in ENUM_FIELDS:
                        enum_error = True
                if result.ok and block.name == "cancel":
                    return result.message
                if result.ok and block.name == "request_confirmation":
                    review = result
                results.append({
                    "type": "tool_result", "tool_use_id": block.id,
                    "content": json.dumps(asdict(result)), "is_error": not result.ok,
                })
            if (not results and changed and self.state.step == "collecting"
                    and all(self.state.fields.get(key, FieldValue("")).value for key in LABELS if key != "status")):
                # Every field is on the form (Status defaults to New): review it now instead of asking whether to review.
                result = await self._run_tool("request_confirmation", {}, events)
                review = result if result.ok else None
            if review and self.state.review == review.values:
                correction = self._change_summary(changed, before) if before["step"] == "confirming" else ""
                return correction + self._review_text(review.values)
            if enum_error and self.state.enum_issues:
                return " ".join(self.state.enum_issues.values()) + " Which would you like?"
            if not results:
                reply = " ".join(block.text for block in response.content if block.type == "text").strip()
                if not reply or COMPLETION.search(reply):
                    return "The current draft hasn't been saved. What would you like to do next?"
                return reply
            messages.extend([
                {"role": "assistant", "content": [block.model_dump(exclude_none=True) for block in response.content]},
                {"role": "user", "content": results},
            ])
        return "I paused after several browser actions. Tell me what you'd like to do next."

    @staticmethod
    def _review_text(values):
        return "Here is what the form shows:\n" + "\n".join(
            f"- {label}: {values[key] or '(blank)'}" for key, label in LABELS.items()
        ) + "\nSave this lead?"

    @staticmethod
    def _change_summary(changed, before):
        updates = [
            f"{LABELS[key].lower()} to {value or '(blank)'}"
            for key, value in changed.items()
            if before["fields"].get(key, {}).get("value") != value
        ]
        return ("I changed " + ", ".join(updates) + ".\n") if updates else ""

    async def _run_tool(self, name, data, events, confirmed=False):
        self._check_interruption()
        start = monotonic()
        try:
            result = await self._dispatch(name, data, confirmed)
        except (Error, ValueError):
            result = actions.ActionResult(False, "The form is unavailable. Check the browser and try again.")
        events.append({
            "tool": name, "input": data, "result": asdict(result),
            "elapsed_ms": round((monotonic() - start) * 1000),
        })
        self.on_action(name, data, result)
        self._check_interruption()
        return result

    async def _dispatch(self, name, data, confirmed):
        error = lambda message: actions.ActionResult(False, message)
        state = self.state
        if name == "save":
            if not confirmed or state.step != "confirming" or state.review is None:
                return error("Save requires a separate yes after reviewing the current form.")
            review = state.review
            state.review = None
            state.step = "collecting"
            await self._narrate("I'll save the lead and verify the record.")
            result = await actions.save(self.page, review, allow_duplicate=bool(state.duplicate))
            if result.ok:
                state.step, state.record_url = "done", result.record_url
            elif result.duplicate:
                # The dialog was dismissed and the form is unchanged: confirm once more, knowingly.
                state.step, state.review = "confirming", review
                state.duplicate = result.message + " Say yes to create it anyway, or tell me what to change."
            elif result.record_url or actions.DETAIL_ROUTE.search(self.page.url):
                state.step, state.record_url = "failed", result.record_url or self.page.url
            elif not actions.CREATE_ROUTE.search(self.page.url) or result.message.startswith("Save could not be verified"):
                state.step = "failed"
                result.message = "I couldn't verify Save. Check EspoCRM before trying again."
            return result
        if state.step in {"done", "failed"}:
            return error("This demo session has ended. Start a new session for another lead.")
        if name == "open_new_lead":
            if state.step in {"collecting", "confirming"} and actions.CREATE_ROUTE.search(self.page.url):
                return actions.ActionResult(True, "The new lead form is already open.")
            await self._narrate("I'll open the new lead form.")
            result = await actions.open_new_lead(self.page)
            if result.ok:
                state.step = "collecting"
            return result
        if state.step not in {"collecting", "confirming"}:
            return error("Open the new lead form first.")
        if name == "set_field":
            key = data.get("field")
            value = data.get("value")
            if not isinstance(key, str) or key not in LABELS or not isinstance(value, str):
                return error("Choose a supported lead field and provide a text value.")
            state.review = None
            state.step = "collecting"
            await self._narrate(f"I'll update the {LABELS[key].lower()}.")
            result = await actions.set_field(self.page, key, value)
            if result.ok:
                state.fields[key] = FieldValue(result.values[key], True)
            if key in ENUM_FIELDS:
                if result.ok:
                    state.enum_issues.pop(key, None)
                else:
                    state.enum_issues[key] = result.message
            return result
        if name in {"read_form", "request_confirmation"}:
            values = await actions.read_form(self.page)
            state.fields = {key: FieldValue(value, True) for key, value in values.items()}
            if name == "request_confirmation":
                if not values["last_name"]:
                    return error("Ask for the last name before reviewing.")
                if state.enum_issues:
                    return error(" ".join(state.enum_issues.values()))
                state.step = "confirming"
                state.review = values.copy()
                state.duplicate = None
            return actions.ActionResult(True, "Read the current form.", values)
        if name == "cancel":
            await self._narrate("I'll discard the draft.")
            result = await actions.cancel(self.page)
            if result.ok:
                self.state = TaskState()
            return result
        return error("That action is outside the lead creation workflow.")
