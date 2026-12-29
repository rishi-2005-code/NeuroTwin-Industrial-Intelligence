"""Exercise the self-contained report with network access disabled."""

import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect


def check_replay(browser, path=Path("build/NeuroTwin-Incidents.html")):
    for width in (320, 390, 768, 1360):
        page = browser.new_page(viewport=dict(width=width, height=950), offline=True)
        errors = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        page.on(
            "request",
            lambda req, errors=errors: (
                errors.append(req.url)
                if req.url.startswith(("http:", "https:"))
                else None
            ),
        )
        page.goto(path.resolve().as_uri())
        expect(page.locator("#events button")).to_have_count(4)
        expect(page.locator("#summary h2")).to_have_text("Conveyor jam")
        expect(page.locator("#summary")).to_contain_text("208 min")
        expect(page.locator("#summary")).to_contain_text("204 min")
        page.get_by_text("Test a change in inlet flow").click()
        page.locator("#flow").press("End")
        expect(page.locator(".shift output")).to_have_text("+30%")
        page.get_by_text("Examine the model evidence").click()
        expect(page.locator(".neighbor")).to_have_count(3)
        page.locator(".departures button").last.click()
        expect(page.locator("#signal")).to_have_value("out_m3h")
        expect(page.locator("#clock")).to_have_text("08:00")
        page.locator("#minute").press("ArrowRight")
        expect(page.locator("#clock")).to_have_text("08:01")
        page.locator("#all").click()
        for i in [2, 3, 0]:
            page.locator("#events button").nth(i).click()
            page.locator("#detail").click()
            page.select_option("#signal", "quality")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                width
            )
        expect(page.locator("#summary")).to_contain_text("Quality loss")
        with page.expect_download() as download:
            page.locator("#export").click()
        payload = json.loads(download.value.path().read_text())
        if width == 1360:
            # Exercise JSON re-serialization in the browser, including small floats.
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "lab",
                    "neuro",
                    "verify-replay",
                    download.value.path(),
                ],
                timeout=30,
                check=True,
            )
        assert len(payload["trace"]["observed"]) == 1440
        assert payload["incidents"][1]["hindsight"]["status"] == "Missed spill"
        assert not errors, errors
        page.close()
        print("Incident replay passed", width, flush=True)
