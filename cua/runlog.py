"""Structured run logging — JSONL events, redacted at the boundary.

Every run (discovery or replay) gets a directory::

    runs/<run_id>/
        events.jsonl        one JSON object per observe/decide/act/verify event
        screenshots/        numbered PNGs (checkpoint failures, interventions)
        dom/                HTML snapshots captured on failure

Nothing is written to any of these files except through ``RunLogger``, which
scrubs every event through the injected ``Redactor`` first. Evidence runs
are copied verbatim from ``runs/`` into ``/evidence/`` — same files, no
separate (and therefore divergent) logging path.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from cua.safety.redact import Redactor


def new_run_id(prefix: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{ts}-{uuid.uuid4().hex[:6]}"


class RunLogger:
    def __init__(self, runs_root: str | Path, run_id: str, redactor: Redactor):
        self.run_id = run_id
        self.dir = Path(runs_root) / run_id
        self.screenshots_dir = self.dir / "screenshots"
        self.dom_dir = self.dir / "dom"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(exist_ok=True)
        self.dom_dir.mkdir(exist_ok=True)
        self.events_path = self.dir / "events.jsonl"
        self.redactor = redactor
        self._seq = 0

    def event(self, kind: str, **fields) -> None:
        self._seq += 1
        record = {
            "seq": self._seq,
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "event": kind,
            **fields,
        }
        record = self.redactor.scrub_obj(record)
        with self.events_path.open("a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def register_identifier(self, value: str) -> None:
        """Register a newly discovered identifier and re-scrub prior text.

        Outputs are not known until a READ step executes. A value may already
        have appeared in an immediately preceding URL, so registering it must
        also sanitize text evidence that was written earlier in the run.
        """
        self.redactor.register_identifier(value)
        self._rescrub_text_evidence()

    def register_secret(self, value: str) -> None:
        """Register a newly discovered secret and re-scrub prior text."""
        self.redactor.register_secret(value)
        self._rescrub_text_evidence()

    def _rescrub_text_evidence(self) -> None:
        for path in self.dir.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {
                ".json", ".jsonl", ".html", ".txt"
            }:
                continue
            try:
                current = path.read_text()
                scrubbed = self.redactor.scrub(current)
                if scrubbed != current:
                    path.write_text(scrubbed)
            except (OSError, UnicodeError):
                # A logging safeguard must not crash the live session. Binary
                # evidence is handled by screenshot masking below.
                continue

    def save_screenshot(self, page, label: str) -> str:
        path = self.screenshots_dir / f"{self._seq:03d}_{label}.png"
        marker = "data-cua-sensitive-evidence"
        masking_installed = False
        try:
            # Mark the smallest visible DOM nodes that contain a registered
            # sensitive value or a regulated-data pattern. Playwright masks
            # those nodes in the captured bitmap without mutating app data.
            page.evaluate(
                """
                ({ marker, literals, patterns }) => {
                  const regexes = patterns.map(p => new RegExp(p, 'i'));
                  const sensitive = text => {
                    if (!text) return false;
                    return literals.some(v => v && text.includes(v)) ||
                      regexes.some(rx => rx.test(text));
                  };
                  const ownText = el => {
                    if (el instanceof HTMLInputElement ||
                        el instanceof HTMLTextAreaElement ||
                        el instanceof HTMLSelectElement) return el.value || '';
                    return Array.from(el.childNodes)
                      .filter(n => n.nodeType === Node.TEXT_NODE)
                      .map(n => n.textContent || '').join(' ').trim();
                  };
                  for (const el of document.querySelectorAll('body *')) {
                    if (sensitive(ownText(el))) el.setAttribute(marker, '1');
                  }
                }
                """,
                {
                    "marker": marker,
                    "literals": list(self.redactor.sensitive_literals),
                    "patterns": list(self.redactor.screenshot_pattern_sources),
                },
            )
            masking_installed = True
            mask = page.locator(f'[{marker}="1"]')
            page.screenshot(
                path=str(path), full_page=True, mask=[mask], mask_color="#000000"
            )
        except Exception:
            # Fail closed: never fall back to an unmasked screenshot.
            return ""
        finally:
            if masking_installed:
                try:
                    page.evaluate(
                        "marker => document.querySelectorAll(`[${marker}]`).forEach(el => el.removeAttribute(marker))",
                        marker,
                    )
                except Exception:
                    pass
        return self.relative_path(path)

    def save_dom(self, page, label: str) -> str:
        path = self.dom_dir / f"{self._seq:03d}_{label}.html"
        try:
            path.write_text(self.redactor.scrub(page.content()))
        except Exception:
            return ""
        return self.relative_path(path)

    def save_json(self, name: str, obj) -> str:
        path = self.dir / name
        path.write_text(json.dumps(self.redactor.scrub_obj(obj), indent=2, default=str))
        return self.relative_path(path)

    def relative_path(self, path: str | Path) -> str:
        """Portable path relative to the run directory."""
        return str(Path(path).relative_to(self.dir))
