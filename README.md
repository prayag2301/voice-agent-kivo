# Voice Agent Kivo

A voice agent that creates leads in a CRM while the user watches. You speak or type the lead's details, the agent fills the real CRM form in a browser, reads the form back, asks for a clear yes, saves, and checks the saved record before saying it's done.

This is a public, self-contained prototype of a lead-intake pipeline Kivo built for a client, so their sales team could log a new lead by talking instead of clicking through the CRM. The client's system and data stay private, so this version runs the same pipeline against the [public EspoCRM demo](https://demo.us.espocrm.com/) with fictional leads.

**[Live demo](https://129-159-197-133.sslip.io/)** · [Backup walkthrough video](demo/lead-voice-walkthrough.mp4)

## What it does

One workflow, done carefully: create a new **Lead** with first name, last name, company (Account Name), email, phone, Source and Status.

- Details can come all at once, out of order, or one at a time. Corrections replace earlier values.
- The agent asks for a missing last name, and reads out the valid choices when a Source or Status doesn't match.
- You can interrupt it mid-sentence, ask a question without losing the draft, or cancel.
- Editing, deleting or converting existing leads, and other CRM modules, are out of scope. The agent says so and offers to carry on.

## How it works

```mermaid
flowchart LR
    subgraph Client["Browser page"]
        Mic["Mic and speaker"]
        View["Live CRM view and conversation"]
    end
    subgraph Server["FastAPI server, one session per user"]
        VAD["Silero VAD"] --> STT["Deepgram Nova-3"] --> Turn["Turn manager"]
        Turn --> Brain["Brain and task state"] --> TTS["Deepgram Aura-2"]
        Brain --> PW["Playwright browser layer"]
    end
    Mic -- "WebRTC audio" --> VAD
    TTS -- "WebRTC audio" --> Mic
    PW -- "CDP screencast frames" --> View
    Brain <--> Claude["Claude (tool use)"]
    PW <--> CRM[("EspoCRM")]
```

- **Speech.** Pipecat carries WebRTC audio. Silero detects speech locally, so barge-in doesn't wait for recognition. Deepgram streams recognition and synthesis, and recognition is primed with the form's vocabulary (Source and Status choices, "Account Name"). Common words such as "lead" are left out, since boosting them made "leave" sound like "lead". With no Deepgram key, it falls back to local Moonshine and Piper.
- **Turn-taking.** Two recognizers are available. Nova-3 (the default) ends a turn after 0.5 s of silence. Flux decides from the words and tone whether you've finished, so a pause mid-sentence doesn't cut you off. Choose with `DEEPGRAM_STT_MODEL=flux`, or per session by opening the page as `/?stt=flux` or `/?stt=nova-3`.
- **Reasoning.** Claude picks from six browser tools: `open_new_lead`, `set_field`, `read_form`, `request_confirmation`, `save` and `cancel`. Voice and text share the same brain and the same draft.
- **Acting.** Playwright drives Chromium in its own context per session. Every write is read back from the DOM before it counts. For dropdowns, the live options are read from the widget at runtime.
- **Watching.** The Chrome DevTools screencast sends the latest JPEG frame over the session WebSocket, and the page draws it on a canvas. Each agent reply is one bubble in the conversation; sentences fill in as they play, and any that were cut off by an interruption disappear. Only the first browser step of a turn is spoken ("Opening a new lead form."); the rest appear under Browser activity.

### Rules enforced in code, not just the prompt

| Rule | Where |
| --- | --- |
| Save needs a yes to the latest review. Any other message, or any changed field, drops the review. | `agent/brain.py` |
| In voice, a yes counts only if the end of the review was actually played to the user. | `voice/interrupts.py` |
| Save re-reads the form and refuses if it differs from what was reviewed. | `browser/actions.py` |
| "Created" is only said after the saved record page is checked field by field. | `browser/actions.py` (`check_saved`) |
| Replies that claim a save the browser didn't verify are replaced. | `agent/brain.py` |
| On interruption, audio and pending model calls stop, but a browser action already running finishes and is recorded. History keeps only speech that was heard. | `voice/pipeline.py`, `agent/brain.py` |

## Edge cases covered

Each row is a live scenario in `tests/scenarios/` that runs against Claude and the EspoCRM demo, unless marked as a unit test.

| Situation | What the agent does |
| --- | --- |
| All seven values in one sentence, or out of order | Fills them all, then reviews without asking whether to review |
| Missing last name | Asks for it before any review |
| "Actually, the last name is Meyer" during the review | Rewrites the field, says what changed, reviews again |
| Status changed after the review | New review shows the new Status, saved record matches |
| "Source is a trade show" | Reads out the real Source choices, blocks review until resolved |
| "Source website", "e-mail" (how speech recognition writes them) | Matched to *Web Site* and *Email* |
| Invalid email or a phone in words | Rejected before typing, with the reason |
| "No." or "Wait, change the email" at the review | Nothing saved, draft kept |
| A lead with the same name already exists | EspoCRM's duplicate warning is relayed. A separate yes saves anyway. |
| Question mid-flow ("What's lead source for?") | Short answer, draft kept |
| Field the demo doesn't fill (title, address) | Says so and keeps going |
| Edit, delete or convert an existing lead | Declines, touches nothing |
| Form changed in the browser before the yes | Save refused against the reviewed snapshot |
| Cancel | Form closed, nothing saved |
| 10 seconds of silence, in text or voice | One prompt that fits the current step, never repeated. None right after a review, which already asked. |
| Talking over the agent | Playback cut, unheard sentences dropped from history (unit test) |
| A pause mid-sentence while recognition is slow | Waits for every part of the sentence before acting (unit test) |
| Several kinds of yes ("Yeah, save it", "Yes, create it anyway") | Accepted only when the whole reply is a yes (unit test) |

## Repository layout

```
agent/     brain.py (turn loop and Save gate), state.py, tools.py, prompt.py, cli.py (text mode)
browser/   fields.py (selectors), actions.py (open, set, read, save, check, cancel),
           screencast.py, overlay.js, map_form.py (form probe), smoke.py (5-save check)
voice/     pipeline.py (Pipecat pipeline, turn completion, silence prompt), interrupts.py
app/       main.py (FastAPI page, session WebSocket, WebRTC signalling, TURN credentials)
web/       index.html, client.js, style.css
tests/     unit tests and scenarios/*.yaml with run_scenarios.py
deploy/    systemd unit and Caddyfile template
```

## Run it locally

Requires Python 3.11+ and either Google Chrome or Playwright's Chromium.

```sh
python -m venv .venv && source .venv/bin/activate
pip install -e '.[voice]'
playwright install chromium     # or use installed Chrome with --chrome / VOICE_CHROME=1
cp .env.example .env            # add ANTHROPIC_API_KEY, and DEEPGRAM_API_KEY for hosted speech
```

Open http://127.0.0.1:7861/?stt=flux to try the Flux recognizer.

| Mode | Command |
| --- | --- |
| Full app: voice or text, with live CRM view | `VOICE_CHROME=1 uvicorn app.main:app --host 127.0.0.1 --port 7861`, then open http://127.0.0.1:7861 |
| Text only, in the terminal | `python -m agent.cli --chrome` |
| Map the lead form, writes nothing | `python -m browser.map_form --chrome` |

Browsers allow the microphone only on HTTPS or localhost. In the app, choose the microphone or text icon, click **Connect**, and try: *"Create a lead for Nora Westbrook from Paper Kite, source website. Leave the rest blank."* Interrupt the readback with *"Actually, the last name is Miller"*, then say *"Yes"* to the new review.

Use fictional data. The EspoCRM demo is shared and public.

## Tests

```sh
python -m unittest discover -s tests -t .    # offline: gate, duplicates, interruptions, turn completion, TURN credentials
python tests/run_scenarios.py --chrome       # live: Claude + EspoCRM demo, creates fictional leads
python tests/run_scenarios.py --chrome duplicate-lead bare-no   # selected scenarios
python -m browser.smoke --chrome             # browser layer only: five verified saves, no model
```

Each scenario is a short YAML file: the user's turns, the expected form or saved values, whether a lead should be saved, and optional checks such as which turns must end in a review. `{tag}` is replaced with a unique suffix so repeated runs don't collide on the shared demo. Every session writes a JSONL log to `logs/` with the user text, state before and after, tool calls, results and timings. When a scenario fails, the log shows whether the model misread, picked the wrong action, or the browser disagreed.

## Deploy

The hosted demo runs one Uvicorn worker on a small Linux VM, with Caddy for HTTPS and coturn as a WebRTC relay.

```sh
docker build -t voice-agent-kivo .
docker run --rm --network host --env-file .env \
  -v voice-agent-kivo-cache:/srv/voice-agent-kivo/.voice-cache \
  voice-agent-kivo uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Put Caddy (`deploy/oracle/Caddyfile.template`) in front of port 8000 and keep WebSocket upgrades. For a venv install instead of a container, use `deploy/oracle/voice-agent-kivo.service`. Open TCP 80 and 443 in both the VM firewall and the cloud security list.

Mobile networks often block direct WebRTC media. Set `VOICE_TURN_TLS_URL` and `VOICE_TURN_SECRET` to a coturn relay on TLS/TCP 443, and `/voice/network` then hands the browser a signed, one-hour credential with relay-only ICE. Without them, `VOICE_ICE_SERVERS` accepts STUN/TURN entries as JSON. `MAX_SESSIONS` caps concurrent browsers (default 3). Idle sessions end after five minutes.

## Known limits

- One lead per session. After a save, reconnect to create another.
- Playback is acknowledged per sentence. A sentence cut off halfway is left out of the history, even if part of it was heard.
- Turns that need Claude can take longer than the ~1.5 s target. On the hosted demo, turns handled without Claude, such as opening the form or saving on a yes, start speaking about 1.1 to 1.3 s after the user stops. That includes the 0.5 s pause used to detect the end of speech.
- With Nova-3 over the TCP relay, Deepgram sometimes returns a sentence's last few words after it has confirmed the rest. Those words become their own turn after 3 seconds (`STT_GRACE_SECONDS`), so nothing is lost, but the agent may review again. Flux doesn't split turns this way.
- Flux waits longer before answering a finished sentence than the 0.5 s silence rule (about 1.3 to 1.7 s on synthetic test speech). `FLUX_EOT_THRESHOLD` (default 0.6) and `FLUX_EOT_TIMEOUT_MS` (default 3000) tune it.
- English only. One email and one phone number per lead.
