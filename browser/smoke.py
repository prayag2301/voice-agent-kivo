"""Create and verify five fictional new leads in the public demo."""

import argparse
import asyncio
import re
from uuid import uuid4

from playwright.async_api import async_playwright

from .actions import open_new_lead, read_form, save, set_field
from .fields import DEMO_URL, LEADS


async def main(chrome: bool, headless: bool) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome" if chrome else None, headless=headless
        )
        page = await browser.new_page()
        page.set_default_timeout(12_000)
        await page.goto(DEMO_URL, wait_until="domcontentloaded")
        login = page.get_by_role("button", name=re.compile(r"^log\s*in$", re.I))
        await login.or_(page.locator(LEADS)).first.wait_for()
        if await login.is_visible():
            await login.click()
        for attempt in range(1, 6):
            result = await open_new_lead(page)
            if not result.ok:
                raise RuntimeError(result.message)
            tag = uuid4().hex[:8]
            fields = {
                "first_name": "Kivo",
                "last_name": f"Demo{tag}",
                "company": "Example Company",
                "email": f"kivo.{tag}@example.com",
                "phone": f"+1202555{100 + attempt:04}",
                "source": "Web Site",
                "status": "In Process",
            }
            for field, value in fields.items():
                result = await set_field(page, field, value)
                if not result.ok:
                    raise RuntimeError(result.message)
            confirmed = await read_form(page)
            if confirmed != fields:
                raise RuntimeError("Readback differed from the fictional sample.")
            result = await save(page, confirmed)
            if not result.ok:
                raise RuntimeError(result.message)
            print(f"{attempt}/5 verified: {result.record_url}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", action="store_true")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.chrome, args.headless))
