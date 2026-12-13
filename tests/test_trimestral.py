import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import apple_export  # noqa: E402
import trimestral  # noqa: E402

ASKED = datetime(2026, 12, 13, 10, 7, tzinfo=timezone.utc)
EXPIRES = ASKED + timedelta(days=20)


def mail(requested):
    return {"ready": True, "requested": requested, "expires": "2027-01-02T03:30:15+01:00"}


class ReadyEmailTests(unittest.TestCase):
    def test_email_for_this_request(self):
        with patch.object(apple_export, "claude", return_value=mail("2026-12-13T11:05:00+01:00")):
            self.assertEqual(apple_export.ready_email(ASKED).isoformat(), "2027-01-02T03:30:15+01:00")

    def test_email_about_an_older_copy_is_ignored(self):
        with patch.object(apple_export, "claude", return_value=mail("2026-11-16T11:22:38+01:00")):
            self.assertIsNone(apple_export.ready_email(ASKED))


class StepTests(unittest.TestCase):
    def run_step(self, *, monday, expires=None, mail_error=None, force=False, status="requested"):
        state = {"status": status, "requested_at": ASKED.isoformat(), "last_cycle": None}
        login = {"status": "login_required", "detail": "pide contraseña"}
        with patch.object(trimestral, "is_monday", return_value=monday), \
             patch.object(apple_export, "ready_email", return_value=expires, side_effect=mail_error) as ready, \
             patch.object(apple_export, "check", return_value=login) as check, \
             patch.object(apple_export, "request", return_value=login) as request, \
             patch.object(trimestral, "avisar") as avisar:
            trimestral.step(state, force=force)
        return ready, check, request, avisar

    def test_no_email_midweek_leaves_chrome_alone(self):
        _, check, _, avisar = self.run_step(monday=False)
        check.assert_not_called()
        avisar.assert_not_called()

    def test_email_midweek_opens_chrome_and_the_alert_carries_the_deadline(self):
        _, check, _, avisar = self.run_step(monday=False, expires=EXPIRES)
        check.assert_called_once()
        self.assertIn(f"Caduca el {EXPIRES.astimezone():%d/%m}", avisar.call_args.args[1])

    def test_gmail_down_still_checks_on_monday(self):
        _, check, _, _ = self.run_step(monday=True, mail_error=RuntimeError("sin Gmail"))
        check.assert_called_once()

    def test_now_skips_the_email(self):
        ready, check, _, _ = self.run_step(monday=False, force=True)
        ready.assert_not_called()
        check.assert_called_once()

    def test_new_requests_only_on_mondays(self):
        self.assertFalse(self.run_step(monday=False, status="idle")[2].called)
        self.assertTrue(self.run_step(monday=True, status="idle")[2].called)


if __name__ == "__main__":
    unittest.main()
