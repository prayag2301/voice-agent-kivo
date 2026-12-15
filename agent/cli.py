"""Chat with the lead agent in a terminal and watch EspoCRM in Chrome."""

import argparse
import asyncio
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from playwright.async_api import Error, async_playwright

from browser.fields import DEMO_URL

from .brain import Brain

ROOT = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def open_agent(chrome=False, headless=False, narrate=print, *, voice=False):
    load_dotenv(ROOT / ".env")
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("Set ANTHROPIC_API_KEY in the project .env file.")
    logs = ROOT / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    log_path = logs / f"{uuid4().hex}.jsonl"
    log_path.touch(mode=0o600)
    async with AsyncAnthropic(timeout=30, max_retries=0) as client, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome" if chrome else None, headless=headless)
        page = await browser.new_page()
        page.set_default_timeout(12_000)
        await page.goto(os.getenv("ESPO_URL", DEMO_URL), wait_until="domcontentloaded")
        login = page.get_by_role("button", name=re.compile(r"^log\s*in$", re.I))
        main_view = page.locator("#main:visible")
        await login.or_(main_view).first.wait_for()
        if await login.is_visible():
            await login.click()
            await login.wait_for(state="hidden")
        await main_view.wait_for()
        yield Brain(client, page, os.getenv("CLAUDE_MODEL", "claude-haiku-5-5"), narrate, log_path, voice=voice)


async def main(chrome: bool) -> None:
    async with open_agent(chrome) as brain:
        print("Ask to create a fictional lead. Enter /quit to exit.")
        while True:
            try:
                text = await asyncio.to_thread(input, "\nYou: ")
            except EOFError:
                break
            if text.strip() == "/quit":
                break
            print("Agent:", await brain.turn(text))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", action="store_true", help="Use installed Google Chrome.")
    options = parser.parse_args()
    try:
        asyncio.run(main(options.chrome))
    except (RuntimeError, Error) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        pass
