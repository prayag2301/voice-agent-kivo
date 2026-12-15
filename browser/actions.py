"""Browser operations for creating and checking one new lead."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urldefrag

from playwright.async_api import Error, Page, expect

from .fields import CANCEL, CREATE, ENUM_FIELDS, FIELDS, LEADS, SAVE, SOURCE_GROUP, STATUS_GROUP

HIGHLIGHT = Path(__file__).with_name("overlay.js").read_text()
CREATE_ROUTE = re.compile(r"#Lead/create$")
DETAIL_ROUTE = re.compile(r"#Lead/view/[A-Za-z0-9]+$")
# EspoCRM accepts any text here, so reject what would save a useless record.
TEXT_CHECKS = {
    "email": (re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+"), "That email address doesn't look valid."),
    "phone": (re.compile(r"\+?[\d\s().-]*(?:\d[\s().-]*){7,}"), "That phone number doesn't look valid. Say it as digits."),
}


def loose(text: str) -> str:
    """Match spoken variants such as "website" or "e-mail" against dropdown labels."""
    return re.sub(r"[\W_]", "", text.casefold())


@dataclass
class ActionResult:
    ok: bool
    message: str
    values: dict[str, str] | None = None
    record_url: str | None = None
    duplicate: bool = False


async def open_new_lead(page: Page) -> ActionResult:
    step = "open the Leads list"
    try:
        if not CREATE_ROUTE.search(page.url):
            if urldefrag(page.url).fragment != "Lead":
                control = page.locator(LEADS)
                if await control.is_visible():
                    await control.evaluate(HIGHLIGHT)
                    await control.click()
                else:
                    # The Leads list remains reachable when the demo sidebar omits its link.
                    await page.goto(f"{urldefrag(page.url).url}#Lead")
            step = "find the Create Lead button"
            control = page.locator(CREATE)
            await control.wait_for()
            await control.evaluate(HIGHLIGHT)
            await control.click()
        step = "load the new lead form"
        await expect(page).to_have_url(CREATE_ROUTE)
        await page.locator(SAVE).wait_for()
        return ActionResult(True, "New lead form opened.")
    except (Error, AssertionError) as error:
        return ActionResult(False, f"Couldn't {step} in EspoCRM. Try reconnecting if the demo didn't load.\n{error}")


async def read_form(page: Page) -> dict[str, str]:
    if not CREATE_ROUTE.search(page.url):
        raise ValueError("Open the new lead form first.")
    return {
        field: (await page.locator(selector).input_value()).strip()
        for field, selector in FIELDS.items()
    }


async def set_field(page: Page, field: str, value: str) -> ActionResult:
    if field not in FIELDS or not isinstance(value, str):
        return ActionResult(False, "Choose a supported lead field and a text value.")
    if not CREATE_ROUTE.search(page.url):
        return ActionResult(False, "Open the new lead form first.")
    value = value.strip()
    try:
        control = page.locator(FIELDS[field])
        if field in ENUM_FIELDS:
            options, enhanced = await control.evaluate(
                """e => [
                    (e.selectize ? Object.values(e.selectize.options) : Array.from(e.options))
                        .filter(o => !o.disabled).map(o => [o.value, o.text.trim()]),
                    Boolean(e.selectize)
                ]"""
            )
            if field == "status":
                options = [(key, label) for key, label in options
                           if key and key.casefold() != "converted"]
            match = next(
                ((key, label) for key, label in options if loose(value) in (loose(key), loose(label))),
                None,
            )
            if match is None:
                return ActionResult(False, f"Choose a {field.title()}: " + ", ".join(
                    label for _, label in options if label
                ))
            value, label = match
            if await control.input_value() != value:
                if enhanced:
                    group = SOURCE_GROUP if field == "source" else STATUS_GROUP
                    trigger = page.locator(group + " .selectize-input input")
                    await trigger.evaluate(HIGHLIGHT)
                    await trigger.press("ArrowDown")
                    option = page.locator(".selectize-dropdown:visible [data-selectable]").filter(
                        has_text=re.compile(r"^\s*" + re.escape(label) + r"\s*$")
                    )
                    await option.evaluate(HIGHLIGHT)
                    await option.click()
                else:
                    await control.evaluate(HIGHLIGHT)
                    await control.select_option(value)
        else:
            pattern, problem = TEXT_CHECKS.get(field, (None, ""))
            if value and pattern and not pattern.fullmatch(value):
                return ActionResult(False, problem)
            await control.evaluate(HIGHLIGHT)
            await control.fill(value)
        actual = (await control.input_value()).strip()
        if actual != value:
            return ActionResult(False, f"The form shows a different value for {field}.")
        return ActionResult(True, f"Updated {field}.", {field: actual})
    except Error as error:
        return ActionResult(False, f"Couldn't set {field}: {error}")


async def cancel(page: Page) -> ActionResult:
    if not CREATE_ROUTE.search(page.url):
        return ActionResult(False, "There is no new lead form to cancel.")
    try:
        control = page.locator(CANCEL)
        await control.evaluate(HIGHLIGHT)
        await control.click()
        await expect(page).to_have_url(re.compile(r"#Lead$"))
        return ActionResult(True, "Draft discarded.")
    except (Error, AssertionError) as error:
        return ActionResult(False, f"Couldn't confirm cancellation: {error}")


async def save(page: Page, confirmed: dict[str, str], allow_duplicate: bool = False) -> ActionResult:
    try:
        control = page.locator(SAVE)
        if not CREATE_ROUTE.search(page.url):
            return ActionResult(False, "There is no new lead form to save.")
        await control.evaluate(HIGHLIGHT)
        current = await read_form(page)
        if current != confirmed or not current["last_name"]:
            return ActionResult(False, "Review the current form with a last name before saving.", current)
        await control.click()
        name = " ".join(filter(None, (current["first_name"], current["last_name"])))
        detail = page.locator('.field[data-name="name"]').filter(
            has_text=re.compile(r"^\s*" + re.escape(name) + r"\s*$")
        )
        invalid = page.get_by_text("Not valid", exact=True)
        dialog = page.locator(".modal:visible").first
        await detail.or_(invalid).or_(dialog).first.wait_for(timeout=10_000)
        if not DETAIL_ROUTE.search(page.url):
            if await invalid.is_visible():
                problems = [text.strip() for text in await page.locator(".popover:visible").all_inner_texts()]
                return ActionResult(False, "EspoCRM rejected the form: " + (
                    "; ".join(filter(None, problems)) or "check its validation messages") + ".")
            if await dialog.is_visible():
                body = dialog.locator(".modal-body")
                if not await body.get_by_text("might already exist").count():
                    summary = (await body.inner_text()).strip().splitlines() or ["a dialog is open"]
                    return ActionResult(False, f"EspoCRM requires a decision before saving: {summary[0]}")
                if not allow_duplicate:
                    names = [name.strip() for name in await body.locator('td[data-name="name"]').all_inner_texts()]
                    await dialog.locator('button[data-name="cancel"]').click()
                    await dialog.wait_for(state="hidden")
                    return ActionResult(False, "EspoCRM found a lead that might already exist: "
                                        + (", ".join(filter(None, names)) or "a similar record") + ".",
                                        current, duplicate=True)
                await dialog.locator('button[data-name="save"]').click()
            await page.wait_for_url(DETAIL_ROUTE, timeout=10_000)
        return await check_saved(page, current)
    except (Error, ValueError) as error:
        return ActionResult(False, f"Save could not be verified. Check the browser before retrying: {error}")


async def check_saved(page: Page, expected: dict[str, str]) -> ActionResult:
    if not DETAIL_ROUTE.search(page.url):
        return ActionResult(False, "The browser did not land on a saved lead.")
    record_url = page.url
    name = " ".join(filter(None, (expected["first_name"], expected["last_name"])))
    selectors = {
        "name": '.field[data-name="name"]',
        "company": '.field[data-name="accountName"]',
        "email": '.field[data-name="emailAddress"] [data-email-address]',
        "phone": '.field[data-name="phoneNumber"] [data-phone-number]',
        "source": SOURCE_GROUP,
        "status": STATUS_GROUP,
    }
    desired = {"name": name, **{key: expected[key] for key in ("company", "email", "phone", "source", "status")}}
    try:
        for key, value in desired.items():
            if not value and key in ("email", "phone"):
                await expect(page.locator(selectors[key])).to_have_count(0)
                continue
            target = page.locator(selectors[key])
            if value:
                await expect(target).to_have_text(value)
            else:
                await expect(target).to_have_text(re.compile(r"^\s*(?:None)?\s*$"))
    except (Error, AssertionError) as error:
        return ActionResult(False, f"The saved lead's {key} could not be verified: {error}", record_url=record_url)
    return ActionResult(True, "Lead created and verified.", expected, record_url)
