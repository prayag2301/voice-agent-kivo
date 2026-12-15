"""Replay text scenarios against Claude and the public demo using fictional records."""

import argparse
import asyncio
import json
from pathlib import Path
import random

import yaml

from agent.cli import open_agent
from browser.actions import CREATE_ROUTE, open_new_lead, read_form, save, set_field
from browser.fields import FIELDS

SCENARIOS = Path(__file__).with_name("scenarios")


async def run_scenario(path, chrome):
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    if scenario.get("voice_only"):
        print(f"SKIP {path.stem} (requires audio)")
        return True
    # Pronounceable letters keep names unique on the shared demo without looking like typos to the model.
    tag = "".join(random.choice("bdfgklmnprstvz") + random.choice("aeiou") for _ in range(3))
    async with open_agent(chrome=chrome, headless=True, narrate=lambda _: None) as brain:
        try:
            if "existing" in scenario:
                # Seed a lead directly through the browser layer so the agent meets a duplicate.
                assert (await open_new_lead(brain.page)).ok, "Couldn't seed the existing lead"
                for key, value in scenario["existing"].items():
                    assert (await set_field(brain.page, key, value.format(tag=tag))).ok, key
                assert (await save(brain.page, await read_form(brain.page))).ok, "Couldn't seed the existing lead"
            for index, turn in enumerate(scenario["turns"], 1):
                if index == scenario.get("clear_last_name_before"):
                    await brain.page.locator(FIELDS["last_name"]).fill("")
                reply = await brain.turn(turn.format(tag=tag))
                if "lost my connection to the language model" in reply:
                    raise RuntimeError("Claude API unavailable")
                if index in scenario.get("review_after", []):
                    assert brain.state.step == "confirming", (index, reply)
                expected = scenario.get("reply_contains", {}).get(str(index))
                if expected:
                    assert expected.casefold() in reply.casefold(), (expected, reply)
                if scenario.get("silence"):
                    assert bool(reply) == (index == 1), reply
            if scenario["saved"]:
                assert brain.state.step == "done" and brain.state.record_url, reply
                actual = {key: value.value for key, value in brain.state.fields.items()}
            else:
                assert brain.state.record_url is None, brain.state.record_url
                actual = await read_form(brain.page) if CREATE_ROUTE.search(brain.page.url) else {}
            for key, value in scenario["expect"].items():
                assert actual.get(key) == value.format(tag=tag), (key, actual.get(key), value)
            if "step" in scenario:
                assert brain.state.step == scenario["step"], brain.state.step
            if scenario.get("no_actions"):
                turns = map(json.loads, brain.log_path.read_text().splitlines())
                assert not any("tool" in event for turn in turns for event in turn["tools"]), reply
        except (AssertionError, RuntimeError) as error:
            print(f"FAIL {path.stem}: {error} (log: {brain.log_path.name})")
            return False
    print(f"PASS {path.stem}")
    return True


async def main(chrome, names):
    paths = sorted(SCENARIOS.glob("*.yaml"))
    missing = set(names) - {path.stem for path in paths}
    if missing:
        raise SystemExit(f"Unknown scenarios: {', '.join(sorted(missing))}")
    results = [await run_scenario(path, chrome) for path in paths if not names or path.stem in names]
    return 0 if all(results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", action="store_true")
    parser.add_argument("scenarios", nargs="*")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.chrome, args.scenarios)))
