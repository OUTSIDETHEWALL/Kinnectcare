"""Focused tests for safe, explicit invitation presentation."""

from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, urlsplit
import unittest
from unittest.mock import patch

from backend.invitation_presentation import (
    DEFAULT_PLAY_STORE_URL,
    invite_email_body,
    invite_landing_html,
)


class _LinksParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs))


class InvitationEmailTests(unittest.TestCase):
    def make_email(self, **overrides):
        arguments = {
            "inviter_name": "Mara",
            "group_name": "Mara's Family",
            "token": "invite-abc123",
            "invitee_name": "Lee",
            "expires_at": datetime(2031, 5, 17),
        }
        arguments.update(overrides)
        return invite_email_body(**arguments)

    def test_email_has_one_prominent_join_cta_and_no_download_cta(self):
        subject, text, rendered = self.make_email()
        parser = _LinksParser()
        parser.feed(rendered)

        self.assertEqual(subject, "Mara invited you to join Kinnship")
        self.assertEqual(len(parser.links), 1)
        self.assertIn("/invite/invite-abc123", parser.links[0]["href"])
        self.assertIn("Join Mara&#x27;s Family", rendered)
        self.assertEqual(text.count("https://"), 1)
        self.assertIn("Join Mara's Family:", text)
        self.assertNotIn("Download Kinnship", text + rendered)
        self.assertNotIn("return to this same email", (text + rendered).lower())

    def test_email_explains_app_sign_in_invitation_and_optional_location(self):
        _, text, rendered = self.make_email()
        for content in (text, rendered):
            self.assertIn("stay connected", content)
            self.assertIn("sign in securely", content)
            self.assertIn("after sign-in", content)
            self.assertIn("optional", content)
            self.assertIn("without sharing", content)
            self.assertIn("does not join", content)

    def test_dynamic_email_content_is_html_escaped(self):
        _, _, rendered = self.make_email(
            inviter_name='<Mara & "Co">',
            group_name="<Family & Friends>",
            invitee_name="<Lee>",
            relationship="<caregiver>",
        )
        self.assertIn("&lt;Mara &amp; &quot;Co&quot;&gt;", rendered)
        self.assertIn("&lt;Family &amp; Friends&gt;", rendered)
        self.assertIn("&lt;Lee&gt;", rendered)
        self.assertIn("&lt;caregiver&gt;", rendered)
        self.assertNotIn("<Family & Friends>", rendered)

    def test_email_join_url_uses_configured_public_https_base(self):
        with patch.dict("os.environ", {"KINNSHIP_WEB_BASE": "https://family.example/path/"}):
            _, text, rendered = self.make_email()
        self.assertIn("https://family.example/path/invite/invite-abc123", text)
        self.assertIn(
            "https://family.example/path/invite/invite-abc123",
            rendered,
        )


class InvitationLandingTests(unittest.TestCase):
    def test_token_is_sanitized_for_public_url_and_intent_path(self):
        page = invite_landing_html("a!b/c?d %e" + "X" * 140)
        expected_token = "abcde" + "X" * 123
        self.assertIn(f"intent://invite/{expected_token}#Intent;", page)
        self.assertNotIn("a!b", page)
        self.assertIn(f"intent://invite/{expected_token}#Intent;", page)
        self.assertNotIn("%20", page)

    def test_play_store_referrer_is_added_without_losing_existing_query(self):
        configured = (
            "https://play.example/store?campaign=spring&ref=family"
            "#details"
        )
        with patch.dict("os.environ", {"KINNSHIP_PLAY_STORE_URL": configured}):
            page = invite_landing_html("abc-123")

        parser = _LinksParser()
        parser.feed(page)
        play_link = next(
            link["href"]
            for link in parser.links
            if link["href"].startswith("https://play.example")
        )
        parts = urlsplit(play_link)
        self.assertEqual(parse_qs(parts.query), {
            "campaign": ["spring"],
            "ref": ["family"],
            "referrer": ["invite_token=abc-123"],
        })
        self.assertEqual(parts.fragment, "details")

    def test_android_intent_contains_package_scheme_path_and_encoded_fallback(self):
        token = "safe-token"
        with patch.dict(
            "os.environ",
            {
                "KINNSHIP_PLAY_STORE_URL":
                    DEFAULT_PLAY_STORE_URL + "&campaign=a&region=us"
            },
        ):
            page = invite_landing_html(token)
        parser = _LinksParser()
        parser.feed(page)
        open_link = next(
            link["href"] for link in parser.links if link.get("class") == "action"
        )
        self.assertEqual(open_link, f"kinnship://invite/{token}")
        intent_url = page.split('window.location.replace("', 1)[1].split('");', 1)[0]
        self.assertIn(f"intent://invite/{token}#Intent;", intent_url)
        self.assertIn("scheme=kinnship;", intent_url)
        self.assertIn("package=app.kinnship.client;", intent_url)
        fallback_encoded = intent_url.split("S.browser_fallback_url=", 1)[1].split(
            ";end", 1
        )[0]
        self.assertEqual(
            fallback_encoded,
            quote(
                DEFAULT_PLAY_STORE_URL
                + "&campaign=a&region=us&referrer=invite_token%3Dsafe-token",
                safe="",
            ),
        )
        self.assertIn("Get Kinnship on Google Play", page)

    def test_page_uses_https_invitation_url_outside_app_intent(self):
        with patch.dict("os.environ", {"KINNSHIP_WEB_BASE": "https://invite.example"}):
            _, _, email = invite_email_body(
                inviter_name="Mara",
                group_name="Family",
                token="abc",
                invitee_name="Lee",
                expires_at=datetime(2031, 5, 17),
            )
        self.assertIn('href="https://invite.example/invite/abc"', email)

    def test_landing_only_launches_app_and_never_accepts_invitation(self):
        page = invite_landing_html("abc")
        self.assertIn("Nothing is accepted until you choose to join in the app.", page)
        self.assertIn("This page never accepts or consumes your invitation.", page)
        self.assertIn("window.location.replace(", page)
        self.assertNotIn("<form", page.lower())
        self.assertNotIn("fetch(", page.lower())
        self.assertNotIn("XMLHttpRequest", page)
        self.assertNotIn("accept-invite", page.lower())
        self.assertNotIn("consume-invite", page.lower())

    def test_android_redirect_is_chrome_only_and_attempted_once_per_tab(self):
        page = invite_landing_html("abc")
        self.assertIn("/Android/i.test(navigator.userAgent)", page)
        self.assertIn("/Chrome\\//i.test(navigator.userAgent)", page)
        self.assertIn("!/(EdgA|OPR|SamsungBrowser)\\//i.test", page)
        self.assertIn('sessionStorage.getItem(key)', page)
        self.assertIn('sessionStorage.setItem(key, "1")', page)
        self.assertIn("if (!isAndroidChrome) return;", page)
        self.assertIn("window.location.replace(", page)
        self.assertIn('var key = "kinnship-invite-intent-attempted-abc";', page)

    def test_landing_has_manual_open_and_google_play_recovery_choices(self):
        parser = _LinksParser()
        parser.feed(invite_landing_html("abc"))
        labels = []
        for link in parser.links:
            labels.append(link)
        self.assertEqual(len(labels), 2)
        self.assertEqual(labels[0]["class"], "action")
        self.assertEqual(labels[1]["class"], "action secondary")

    def test_accessibility_and_reduced_motion_support_are_present(self):
        page = invite_landing_html("abc")
        self.assertIn('lang="en"', page)
        self.assertIn("a:focus-visible", page)
        self.assertIn("min-height:100dvh", page)
        self.assertIn("prefers-reduced-motion: reduce", page)
        self.assertNotIn("aria-", page)  # Native links and landmarks need no redundant ARIA.


class LandingSecurityPolicyTests(unittest.TestCase):
    def test_response_allows_only_the_exact_handoff_script(self):
        import ast
        import asyncio
        import base64
        import hashlib
        import pathlib
        import re
        from backend import invitation_presentation
        from fastapi.responses import HTMLResponse

        # Compile only the production handler: no server startup, database,
        # workers, credentials, email, or production access.
        tree = ast.parse(pathlib.Path(__file__).resolve().parents[1].joinpath("server.py").read_text())
        handler = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == "invite_landing_page")
        handler.decorator_list = []
        namespace = {"invitation_presentation": invitation_presentation, "HTMLResponse": HTMLResponse}
        exec(compile(ast.Module(body=[handler], type_ignores=[]), "isolated_landing_handler", "exec"), namespace)

        # Preserve pytest's ambient event loop used by legacy synchronous tests.
        loop = asyncio.new_event_loop()
        try:
            response = loop.run_until_complete(namespace["invite_landing_page"]("INV-ABC123"))
        finally:
            loop.close()
        page = response.body.decode()
        script = re.search(r"<script>(.*?)</script>", page, re.DOTALL)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        policy = response.headers["content-security-policy"]
        self.assertIn(f"script-src 'sha256-{digest}'", policy)
        self.assertNotIn("script-src 'unsafe-inline'", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertNotIn("open this invitation link again", page)


if __name__ == "__main__":
    unittest.main()
