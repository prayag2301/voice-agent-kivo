"""Send the most recent Chromium frame to the live session."""

import base64
from contextlib import suppress

from playwright.async_api import Error


class Screencast:
    def __init__(self, cdp, publish):
        self.cdp = cdp
        self.publish = publish

    @classmethod
    async def start(cls, page, publish):
        cast = cls(await page.context.new_cdp_session(page), publish)
        cast.cdp.on("Page.screencastFrame", cast.frame)
        await cast.cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": 60, "maxWidth": 1280, "maxHeight": 800,
        })
        return cast

    async def frame(self, event):
        with suppress(Error):
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
            self.publish(base64.b64decode(event["data"]))

    async def close(self):
        with suppress(Error):
            await self.cdp.send("Page.stopScreencast")
            await self.cdp.detach()
