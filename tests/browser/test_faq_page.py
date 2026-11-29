# What it is for: proves the FAQ page reads well with and without JavaScript.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: the FAQ could stop opening its answers, or lose its help on reaching a shared link, without a test noticing.

"""What each test here proves, and what an engine cannot do:

- test_faq: the FAQ is readable with and without JavaScript and retains help for accessing a shared link.
"""

import re

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ENGINES
from tests.browser.probes import new_context


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("javascript", (True, False))
def test_faq(portal, browsers, engine, javascript):
    """The FAQ and its helpdesk action are available with or without JavaScript."""
    context, base = new_context(browsers(engine), portal, None, 390, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/faq")
        expect(page.get_by_role("heading", level=1)).to_have_text("FAQ")
        for heading in ("Signing in and access", "Finding records", "Privacy and security", "Need more help?"):
            expect(page.get_by_role("heading", name=heading)).to_be_visible()
        expect(page.locator(".journey-track, [data-journey]")).to_have_count(0)
        questions = page.locator(".faq-question")
        assert questions.count() == 8
        expect(page.locator(".faq-question[open]")).to_have_count(0)
        question = questions.first
        summary = question.locator("summary")
        summary.focus()
        page.keyboard.press("Enter")
        expect(question).to_have_attribute("open", "")
        expect(question.locator(".sheet-prose")).to_be_visible()
        page.keyboard.press("Enter")
        expect(question).not_to_have_attribute("open", "")
        helpdesk = page.get_by_role("link", name="Email IT helpdesk")
        expect(helpdesk).to_have_attribute("href", re.compile(r"^mailto:"))
        page.goto(base + "/how-it-works#training-link-example")
        expect(page.locator("#training-link-example")).to_be_visible()
        privacy_link = page.get_by_role("link", name="privacy page", exact=True)
        expect(privacy_link).to_be_hidden()
        page.locator("#hiw-audit-section .faq-question > summary").click()
        expect(privacy_link).to_be_visible()
        privacy_link.click()
        expect(page.get_by_role("heading", level=1)).to_have_text("Privacy")
    finally:
        context.close()
