import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import voice_training

# servingcall installs the SMS routes (against the production database) at
# import time; stub install_sms out just for the import, then restore it so
# the SMS suites keep binding the real installer.
import sms_gateway

_original_install_sms = sms_gateway.install_sms
sms_gateway.install_sms = lambda *args, **kwargs: None
try:
    import servingcall
finally:
    sms_gateway.install_sms = _original_install_sms


class TrainingMessageTests(unittest.TestCase):
    """Pure spoken-copy tests for the training status file handling."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.status_path = os.path.join(self.tmp.name, "training-status.json")
        self.path_patch = patch.object(
            voice_training, "TRAINING_STATUS_PATH", self.status_path
        )
        self.path_patch.start()
        # Thursday, December 3, 2026, 4:05 PM Eastern (21:05 UTC).
        self.now = datetime(2026, 12, 3, 21, 5, tzinfo=timezone.utc)

    def tearDown(self):
        self.path_patch.stop()
        self.tmp.cleanup()

    def write_status(self, payload):
        with open(self.status_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def test_active_status_speaks_estimate(self):
        # ETA: Saturday, December 5, 2026, 5:00 PM Eastern (22:00 UTC).
        self.write_status(
            {
                "active": True,
                "started_at": "2026-12-03T21:00:00Z",
                "total_tokens": 200000000,
                "tok_per_sec": 2500,
                "eta": "2026-12-05T22:00:00Z",
            }
        )
        message = voice_training.voice_training_message(self.now)
        self.assertIn("busy training a new model", message)
        self.assertIn(
            "Service is expected to resume around Saturday at 5 PM Eastern.",
            message,
        )

    def test_missing_file_speaks_no_estimate(self):
        message = voice_training.voice_training_message(self.now)
        self.assertIn("busy training a new model", message)
        self.assertNotIn("resume around", message)
        self.assertIn("Please try again later.", message)

    def test_inactive_status_speaks_no_estimate(self):
        self.write_status({"active": False, "eta": "2026-12-05T22:00:00Z"})
        message = voice_training.voice_training_message(self.now)
        self.assertNotIn("resume around", message)

    def test_stale_eta_speaks_no_estimate(self):
        # ETA more than an hour before "now" is stale news.
        self.write_status({"active": True, "eta": "2026-12-03T19:00:00Z"})
        message = voice_training.voice_training_message(self.now)
        self.assertNotIn("resume around", message)

    def test_malformed_status_speaks_no_estimate(self):
        with open(self.status_path, "w", encoding="utf-8") as handle:
            handle.write("not json {")
        message = voice_training.voice_training_message(self.now)
        self.assertNotIn("resume around", message)


class VoiceTrainingCallTests(unittest.IsolatedAsyncioTestCase):
    """Handler tests for /call: the Twilio VoiceUrl entry point."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.status_path = os.path.join(self.tmp.name, "training-status.json")
        self.path_patch = patch.object(
            voice_training, "TRAINING_STATUS_PATH", self.status_path
        )
        self.path_patch.start()

    def tearDown(self):
        self.path_patch.stop()
        self.tmp.cleanup()

    def write_status(self, payload):
        with open(self.status_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    async def run_call(self, status, caller="+15551234567"):
        request = SimpleNamespace(
            state=SimpleNamespace(
                phone_form={"CallSid": "CA-voice-training-test", "From": caller}
            )
        )
        with patch.object(
            servingcall,
            "portfolio_availability_status",
            new=AsyncMock(return_value=status),
        ), patch.object(servingcall, "log_event", lambda *a, **k: None), patch.object(
            servingcall.CONTROL, "issue", lambda sid: "test-token"
        ), patch.object(
            servingcall.requests, "post", lambda *a, **k: None
        ):
            response = await servingcall.handle_call(request)
        return response.body.decode("utf-8")

    async def test_backend_down_with_active_training_speaks_estimate(self):
        self.write_status(
            {
                "active": True,
                "started_at": "2026-12-03T21:00:00Z",
                "total_tokens": 200000000,
                "tok_per_sec": 2500,
                "eta": "2026-12-05T22:00:00Z",
            }
        )
        body = await self.run_call("busy")
        self.assertIn("<Say", body)
        self.assertIn("busy training a new model", body)
        self.assertIn(
            "Service is expected to resume around Saturday at 5 PM Eastern.",
            body,
        )
        self.assertIn("<Hangup", body)

    async def test_backend_down_without_status_file_speaks_plain_message(self):
        body = await self.run_call("offline")
        self.assertIn("<Say", body)
        self.assertIn("busy training a new model", body)
        self.assertNotIn("resume around", body)
        self.assertIn("Please try again later.", body)
        self.assertIn("<Hangup", body)

    async def test_backend_online_uses_existing_flow(self):
        body = await self.run_call("online")
        self.assertNotIn("training a new model", body)
        self.assertIn("/check_ready", body)


if __name__ == "__main__":
    unittest.main()
