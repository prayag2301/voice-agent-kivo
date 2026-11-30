# A voice guide for creating a lead in EspoCRM

A reviewer can dictate a fictional lead, watch the agent fill the form, interrupt to correct a field, and open the verified record. Voice and text share the same draft. The prototype supports new leads, including their initial Status. Conversion and updates to existing leads are outside its scope. [Open the live demo](https://129-159-197-133.sslip.io/)

**Stack.** Python, FastAPI and Uvicorn serve a JavaScript client. Pipecat connects WebRTC audio, Silero voice activity detection, Deepgram Nova-3 recognition and Aura-2 synthesis. Anthropic Claude selects browser tools. Playwright operates Chromium, and the Chrome DevTools Protocol streams JPEG frames to the client over a WebSocket. The deployed service runs in Podman on Oracle Linux behind Caddy.

**Mobile voice.** The browser uses a short-lived credential to send WebRTC audio through coturn over TLS on TCP port 443. This keeps voice available on cellular networks that restrict direct connections. Two-way speech was verified in Android and iPhone browser profiles and confirmed on a physical phone using mobile data.

**How it reads and acts.** Each session opens EspoCRM in its own browser context. To set Status, for example, Playwright reads the live dropdown options, opens the widget, clicks the matching label and reads the underlying field value back. Text fields use the same read-after-write check. The model receives the action outcome and observed value. The reviewer sees the control highlighted in the live browser view.

**How it knows it succeeded.** Before Save, the agent reads the form and asks for confirmation. An interruption stops playback, and a correction requires a fresh review. On confirmation, the browser checks that the current form still matches the reviewed values, clicks Save, and verifies the fields on the record detail page before sharing its link.
