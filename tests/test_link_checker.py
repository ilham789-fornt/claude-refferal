import unittest

from claude_referral_bot.link_checker import analyze_page_text, extract_visible_text
from claude_referral_bot.models import LinkStatus


class LinkCheckerTests(unittest.TestCase):
    def test_detects_available_invite_page(self) -> None:
        html = """
        <html>
          <head><title>Claude Referral</title></head>
          <body>
            <h1>You've been invited to try Claude!</h1>
            <button>Accept invite</button>
          </body>
        </html>
        """
        visible = extract_visible_text(html)
        status, reason = analyze_page_text(
            status_code=200,
            final_url="https://claude.ai/referral/XYZ123",
            visible_text=visible,
            raw_body=html,
        )
        self.assertEqual(status, LinkStatus.AVAILABLE)
        self.assertIn("invited", reason.lower())

    def test_detects_used_or_expired_link(self) -> None:
        html = """
        <html><body>
          <p>Sorry, this referral link has already been redeemed.</p>
        </body></html>
        """
        visible = extract_visible_text(html)
        status, _ = analyze_page_text(
            status_code=200,
            final_url="https://claude.ai/referral/USED1",
            visible_text=visible,
            raw_body=html,
        )
        self.assertEqual(status, LinkStatus.USED)

        status_404, _ = analyze_page_text(
            status_code=404,
            final_url="https://claude.ai/referral/MISSING",
            visible_text="Not found",
        )
        self.assertEqual(status_404, LinkStatus.USED)

        status_redir, _ = analyze_page_text(
            status_code=200,
            final_url="https://claude.ai/referral?error=expired",
            visible_text="Oops",
        )
        self.assertEqual(status_redir, LinkStatus.USED)

    def test_ignores_script_and_style_tokens(self) -> None:
        html = """
        <html>
          <head>
            <script>const errorStates = ["already redeemed", "expired"];</script>
            <style>.expired { color: red; }</style>
          </head>
          <body>
            <h1>You have been invited to Claude</h1>
            <p>Claim your guest pass below.</p>
          </body>
        </html>
        """
        visible = extract_visible_text(html)
        status, _ = analyze_page_text(
            status_code=200,
            final_url="https://claude.ai/invite/PASS1",
            visible_text=visible,
            raw_body=html,
        )
        self.assertEqual(status, LinkStatus.AVAILABLE)

    def test_cloudflare_or_antibot_returns_unknown_without_bypass(self) -> None:
        html = "<html><title>Just a moment...</title><body>Checking your browser</body></html>"
        status, reason = analyze_page_text(
            status_code=403,
            final_url="https://claude.ai/referral/CF1",
            visible_text="Just a moment...",
            raw_body=html,
            headers={"cf-mitigated": "challenge", "server": "cloudflare"},
        )
        self.assertEqual(status, LinkStatus.UNKNOWN)
        self.assertIn("cloudflare", reason.lower())


if __name__ == "__main__":
    unittest.main()
