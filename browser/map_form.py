"""Inspect the public demo's new-lead form without writing any records."""

import argparse
import re

from playwright.sync_api import Error, Locator, sync_playwright

from .fields import CANCEL, CREATE, DEMO_URL, FIELDS, LEADS, SAVE


def describe(control: Locator) -> dict:
    # Omit input values: the probe only reports markup and available choices.
    return control.evaluate(
        """element => ({
            tag: element.tagName.toLowerCase(),
            type: element.type,
            required: element.required,
            ariaRequired: element.getAttribute('aria-required'),
            options: (element.selectize ? Object.values(element.selectize.options) : Array.from(element.options ?? [])).map(option => option.text.trim())
        })"""
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEMO_URL)
    parser.add_argument("--chrome", action="store_true", help="Use installed Google Chrome.")
    args = parser.parse_args()

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=False, channel="chrome" if args.chrome else None
            )
            page = browser.new_page()
            page.set_default_timeout(12_000)
            page.goto(args.url, wait_until="domcontentloaded")
            login = page.get_by_role("button", name=re.compile(r"^log\s*in$", re.I))
            leads = page.locator(LEADS)
            login.or_(leads).first.wait_for()
            if login.is_visible():
                login.click()
            leads.click()
            page.locator(CREATE).click()
            page.locator(SAVE).wait_for()
            page.locator(CANCEL).wait_for()
            print(f"Create route: {page.url}")
            for label, selector in FIELDS.items():
                control = page.locator(selector)
                print(f"{label} | {selector} | {describe(control)}")
            browser.close()
    except Error as error:
        parser.exit(1, f"Lead form mapping failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
