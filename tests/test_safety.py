"""Policy allowlist, risk classification, and redaction tests."""

import json
from pathlib import Path

import pytest

from cua.safety.policy import Policy, PolicyGate, PolicyViolation
from cua.safety.redact import Redactor, mask_identifier
from cua.schema import RiskLevel, Sensitivity
from cua.discovery.spec import GoalSpec
from cua.runlog import RunLogger
from tests.conftest import REPO


@pytest.fixture()
def gate() -> PolicyGate:
    return PolicyGate(
        Policy(
            allowed_origins=["http://127.0.0.1:5000"],
            allowed_path_prefixes=["/"],
            blocked_path_prefixes=["/admin"],
        )
    )


class TestAllowlist:
    def test_allowed_url_passes(self, gate):
        gate.check_action("click", "http://127.0.0.1:5000/member/1")

    def test_foreign_origin_blocked(self, gate):
        with pytest.raises(PolicyViolation, match="origin"):
            gate.check_action("navigate", "https://evil.example.com/")

    def test_same_host_wrong_port_blocked(self, gate):
        with pytest.raises(PolicyViolation, match="origin"):
            gate.check_action("navigate", "http://127.0.0.1:9999/")

    def test_blocked_path_prefix_wins(self, gate):
        with pytest.raises(PolicyViolation, match="blocked"):
            gate.check_action("click", "http://127.0.0.1:5000/admin/panel")

    def test_disallowed_action_type_blocked(self, gate):
        with pytest.raises(PolicyViolation, match="action type"):
            gate.check_action("upload", "http://127.0.0.1:5000/")

    def test_browser_request_guard_blocks_redirect_destination(self, gate):
        class Context:
            handler = None

            def route(self, pattern, handler):
                assert pattern == "**/*"
                self.handler = handler

        class Request:
            def __init__(self, url):
                self.url = url

        class Route:
            def __init__(self, url):
                self.request = Request(url)
                self.result = None

            def continue_(self):
                self.result = "continued"

            def abort(self, reason):
                self.result = f"aborted:{reason}"

        context = Context()
        gate.protect_context(context)
        allowed = Route("http://127.0.0.1:5000/member/1")
        blocked = Route("https://evil.example.com/collect")
        context.handler(allowed)
        context.handler(blocked)
        assert allowed.result == "continued"
        assert blocked.result == "aborted:blockedbyclient"


class TestRiskClassification:
    def test_submit_like_click_is_risky(self, gate):
        assert gate.classify("click", "Create Sub-Account") == RiskLevel.RISKY

    def test_search_click_is_safe(self, gate):
        assert gate.classify("click", "Search") == RiskLevel.SAFE

    def test_fill_is_safe_even_with_scary_name(self, gate):
        assert gate.classify("fill", "Create Sub-Account") == RiskLevel.SAFE


class TestRedaction:
    def test_mask_identifier_keeps_ends(self):
        assert mask_identifier("10023") == "1***3"
        assert mask_identifier("ab") == "**"

    def test_registered_identifier_masked_everywhere(self):
        r = Redactor()
        r.register_identifier("10023")
        assert "10023" not in r.scrub("member 10023 was viewed")
        assert "1***3" in r.scrub("member 10023 was viewed")

    def test_secret_fully_removed(self):
        r = Redactor()
        r.register_secret("hunter2")
        assert r.scrub("password is hunter2") == "password is [REDACTED]"

    def test_pattern_scrubbing_without_registration(self):
        r = Redactor()
        text = "SSN ***-**-4417 acct 724401-S01 phone (313) 555-0164"
        scrubbed = r.scrub(text)
        assert "4417" not in scrubbed
        assert "724401" not in scrubbed
        assert "555-0164" not in scrubbed

    def test_generated_identifier_and_member_heading_are_scrubbed(self):
        r = Redactor()
        text = "Member 10777 (Hannah Whitfield), ref SA-2026-0042"
        scrubbed = r.scrub(text)
        assert "Hannah Whitfield" not in scrubbed
        assert "SA-2026-0042" not in scrubbed

    def test_registering_late_output_rescrubs_existing_text(self, tmp_path):
        logger = RunLogger(tmp_path, "run", Redactor())
        logger.event("observed", actor="automation", value="CONF-123")
        logger.register_identifier("CONF-123")
        assert "CONF-123" not in logger.events_path.read_text()

    def test_sensitive_goal_inputs_are_secure_tokens(self):
        spec = GoalSpec.load(REPO / "specs" / "open_sub_account.json")
        rendered = spec.goal_with_values()
        member = next(p for p in spec.inputs if p.name == "member_id")
        assert member.sensitivity == Sensitivity.IDENTIFIER
        assert member.value not in rendered
        assert "{member_id} (secure runtime token)" in rendered

    def test_screenshot_capture_masks_sensitive_dom_regions(self, tmp_path):
        logger = RunLogger(tmp_path, "run", Redactor())
        logger.register_identifier("10777")

        class Page:
            screenshot_args = None

            def evaluate(self, script, arg):
                return None

            def locator(self, selector):
                assert selector == '[data-cua-sensitive-evidence="1"]'
                return "mask-locator"

            def screenshot(self, **kwargs):
                self.screenshot_args = kwargs
                Path(kwargs["path"]).write_bytes(b"png")

        page = Page()
        path = logger.save_screenshot(page, "handoff")
        assert path == "screenshots/000_handoff.png"
        assert page.screenshot_args["mask"] == ["mask-locator"]
        assert page.screenshot_args["mask_color"] == "#000000"

    def test_screenshot_capture_fails_closed_if_masking_fails(self, tmp_path):
        logger = RunLogger(tmp_path, "run", Redactor())

        class Page:
            screenshot_called = False

            def evaluate(self, script, arg):
                raise RuntimeError("cannot inspect DOM")

            def screenshot(self, **kwargs):
                self.screenshot_called = True

        page = Page()
        assert logger.save_screenshot(page, "failure") == ""
        assert not page.screenshot_called

    def test_scrub_obj_reaches_nested_structures(self):
        r = Redactor()
        r.register_identifier("10023")
        obj = {"a": ["member 10023", {"b": "10023"}]}
        scrubbed = json.dumps(r.scrub_obj(obj))
        assert "10023" not in scrubbed
