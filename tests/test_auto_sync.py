"""Auto-sync must be throttled through the shared cache, not a process global."""

from __future__ import annotations

from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase

from apps.blockchain import views


class AutoSyncThrottleTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_one_background_sync_per_cooldown_window(self):
        with (
            mock.patch("sys.argv", ["manage.py", "runserver"]),
            mock.patch("threading.Thread") as thread,
        ):
            views.maybe_auto_sync()
            views.maybe_auto_sync()
        self.assertEqual(thread.call_count, 1)
