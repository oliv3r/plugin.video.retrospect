# SPDX-License-Identifier: GPL-3.0-or-later

import json
import os
import time
import unittest
from typing import TYPE_CHECKING, Any, Dict, List, Tuple
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from resources.lib.service import _ChannelTask, RetroService


class TestRetroService(unittest.TestCase):
    """Unit tests for resources/lib/service.RetroService."""

    @classmethod
    def setUpClass(cls) -> None:
        from resources.lib.logger import Logger
        Logger.create_logger(None, str(cls), min_log_level=0)

    @classmethod
    def tearDownClass(cls) -> None:
        from resources.lib.addonsettings import AddonSettings
        AddonSettings.clear_cached_addon_settings_object()
        from resources.lib.logger import Logger
        if Logger.exists():
            Logger.instance().close_log()

    def setUp(self) -> None:
        pass

    def test_run_exits_when_no_service_channels(self) -> None:
        """_run() exits without entering the waitForAbort loop when no tasks are enrolled."""
        from resources.lib.service import RetroService

        instance = RetroService()
        instance.waitForAbort = MagicMock(return_value=True)

        with patch.object(instance, '_enroll_channels', return_value=[]):
            instance._run()

        instance.waitForAbort.assert_not_called()

    def test_run_enters_loop_when_channels_exist(self) -> None:
        """_run() enters the waitForAbort loop when at least one task is enrolled."""
        from resources.lib.service import RetroService, _ChannelTask, _CHECK_INTERVAL

        instance = RetroService()
        instance.waitForAbort = MagicMock(return_value=True)
        task = _ChannelTask("Ch", MagicMock(), 0.0, 10)

        with patch.object(instance, '_enroll_channels', return_value=[task]):
            instance._run()

        instance.waitForAbort.assert_called_once_with(_CHECK_INTERVAL)

    def test_tick_calls_service_update_when_interval_elapsed(self) -> None:
        """_tick() calls service_update() for channels whose interval has passed."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        fake_channel = MagicMock()
        fake_channel.service_update.__name__ = 'service_update'
        tasks = [_ChannelTask("TestCh", fake_channel.service_update, 0.0, 1)]

        instance._tick(tasks)

        fake_channel.service_update.assert_called_once()

    def test_tick_keeps_settings_saved_by_the_plugin(self) -> None:
        """SUCCESS → a task saving a setting does not restore outdated values of others."""

        from resources.lib.addonsettings import AddonSettings, LOCAL
        from resources.lib.retroconfig import Config
        from resources.lib.service import RetroService, _ChannelTask

        os.makedirs(Config.profileDir, exist_ok=True)
        AddonSettings.set_setting("test_token", "old", store=LOCAL)
        self.addCleanup(AddonSettings.set_setting, "test_token", "", store=LOCAL)

        # The plugin runs in another process, so it changes the file behind our back.
        settings_file = os.path.join(Config.profileDir, "settings.json")
        with open(settings_file, encoding="utf-8") as fp:
            content = json.load(fp)
        content["settings"]["test_token"] = "new"
        with open(settings_file, "w", encoding="utf-8") as fp:
            json.dump(content, fp)

        def callback() -> None:
            AddonSettings.set_setting("test_other", "x", store=LOCAL)

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        instance._tick([_ChannelTask("TestCh", callback, 0.0, 1)])

        with open(settings_file, encoding="utf-8") as fp:
            self.assertEqual(json.load(fp)["settings"]["test_token"], "new")

    def test_tick_skips_channel_before_interval(self) -> None:
        """_tick() does not call service_update() when the interval has not elapsed."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        fake_channel = MagicMock()
        fake_channel.service_update.__name__ = 'service_update'
        tasks = [_ChannelTask("TestCh", fake_channel.service_update, time.time(), 3600)]

        instance._tick(tasks)

        fake_channel.service_update.assert_not_called()

    def test_tick_stops_on_abort(self) -> None:
        """_tick() stops processing further tasks when abort is requested."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=True)
        cb = MagicMock()
        cb.__name__ = 'cb'
        tasks = [_ChannelTask("Ch", cb, 0.0, 1)]

        instance._tick(tasks)

        cb.assert_not_called()

    def test_tick_logs_warning_on_channel_error(self) -> None:
        """_tick() logs a warning but continues when service_update() raises an exception."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        bad_cb = MagicMock(side_effect=RuntimeError("boom"))
        bad_cb.__name__ = 'bad_cb'
        tasks = [_ChannelTask("ErrCh", bad_cb, 0.0, 1)]

        with patch('resources.lib.service.Logger') as mock_logger:
            instance._tick(tasks)

        mock_logger.warning.assert_called_once()

    def test_tick_fires_tasks_independently(self) -> None:
        """_tick() fires elapsed tasks and skips non-elapsed ones independently."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        fast_cb = MagicMock()
        fast_cb.__name__ = 'fast_cb'
        slow_cb = MagicMock()
        slow_cb.__name__ = 'slow_cb'
        tasks = [
            _ChannelTask("FastCh", fast_cb, 0.0, 1),
            _ChannelTask("SlowCh", slow_cb, time.time(), 3600),
        ]

        instance._tick(tasks)

        fast_cb.assert_called_once()
        slow_cb.assert_not_called()

    def _make_channel_info(self, name: str, guid: str,
                           service_interval: Any = None) -> Tuple[MagicMock, MagicMock]:
        """Build a minimal ChannelInfo-like mock."""
        ci = MagicMock()
        ci.channelName = name
        ci.guid = guid
        channel = MagicMock()
        channel.service_interval = service_interval
        ci.get_channel.return_value = channel
        return ci, channel

    def test_enroll_registers_valid_channel(self) -> None:
        """_enroll_channels() registers a channel with a valid interval."""
        from resources.lib.service import RetroService

        ci, ch = self._make_channel_info("TestCh", "guid-ok", service_interval=60)

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].interval, 60)
        self.assertEqual(tasks[0].channel_name, "TestCh")

    def test_enroll_clamps_interval_above_max(self) -> None:
        """_enroll_channels() clamps intervals exceeding MAX_SERVICE_INTERVAL."""
        from resources.lib.service import RetroService, MAX_SERVICE_INTERVAL

        ci, ch = self._make_channel_info("SlowCh", "guid-slow",
                                         service_interval=MAX_SERVICE_INTERVAL + 100)

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(tasks[0].interval, MAX_SERVICE_INTERVAL)

    def test_enroll_clamps_interval_below_min(self) -> None:
        """_enroll_channels() clamps intervals below MIN_SERVICE_INTERVAL."""
        from resources.lib.service import RetroService, MIN_SERVICE_INTERVAL

        ci, ch = self._make_channel_info("TinyCh", "guid-tiny",
                                         service_interval=MIN_SERVICE_INTERVAL - 1)

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(tasks[0].interval, MIN_SERVICE_INTERVAL)

    def test_enroll_skips_invalid_interval(self) -> None:
        """_enroll_channels() skips channels with a non-integer service_interval."""
        from resources.lib.service import RetroService

        ci, ch = self._make_channel_info("BadCh", "guid-bad", service_interval="bad")

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(len(tasks), 0)

    def test_enroll_skips_channel_without_service_interval(self) -> None:
        """_enroll_channels() ignores channels that do not set service_interval."""
        from resources.lib.service import RetroService

        ci, _ch = self._make_channel_info("NormalCh", "guid-n", service_interval=None)

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(len(tasks), 0)


    def test_enroll_skips_channel_when_get_channel_returns_none(self) -> None:
        """_enroll_channels() skips a channel entry when get_channel() returns None."""
        from resources.lib.service import RetroService

        ci = MagicMock()
        ci.channelName = "BrokenCh"
        ci.get_channel.return_value = None

        with patch('resources.lib.service.ChannelIndex') as mock_ci:
            mock_ci.get_register.return_value.get_channels.return_value = [ci]
            instance = RetroService()
            tasks = instance._enroll_channels()

        self.assertEqual(len(tasks), 0)


    def test_tick_updates_last_run_on_exception(self) -> None:
        """_tick() updates last_run via finally even when service_update() raises."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        bad_cb = MagicMock(side_effect=RuntimeError("boom"))
        bad_cb.__name__ = 'bad_cb'
        task = _ChannelTask("ErrCh", bad_cb, 0.0, 1)

        before = time.time()
        with patch('resources.lib.service.Logger'):
            instance._tick([task])

        self.assertGreaterEqual(task.last_run, before)


    def test_tick_reraises_keyboard_interrupt(self) -> None:
        """_tick() lets KeyboardInterrupt propagate out of the callback."""
        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        ki_cb = MagicMock(side_effect=KeyboardInterrupt)
        ki_cb.__name__ = 'ki_cb'
        task = _ChannelTask("KICh", ki_cb, 0.0, 1)

        with self.assertRaises(KeyboardInterrupt):
            instance._tick([task])


class TestChnClassServiceInterface(unittest.TestCase):
    """Service callback interface on the Channel base class."""

    @classmethod
    def setUpClass(cls) -> None:
        from resources.lib.logger import Logger
        Logger.create_logger(None, str(cls), min_log_level=0)

    @classmethod
    def tearDownClass(cls) -> None:
        from resources.lib.addonsettings import AddonSettings
        AddonSettings.clear_cached_addon_settings_object()
        from resources.lib.logger import Logger
        if Logger.exists():
            Logger.instance().close_log()

    def test_service_interval_default_is_none(self) -> None:
        """Channel.service_interval defaults to None (opts out of service callbacks)."""
        from resources.lib.chn_class import Channel
        self.assertIsNone(Channel.service_interval)

    def test_subclass_can_set_service_interval(self) -> None:
        """Subclass service_interval does not affect the base class attribute."""
        from resources.lib.chn_class import Channel

        class _MyChannel(Channel):
            service_interval = 300

        self.assertEqual(_MyChannel.service_interval, 300)
        self.assertIsNone(Channel.service_interval)

    def test_subclass_can_override_service_update(self) -> None:
        """Subclass service_update() override is called correctly."""
        from resources.lib.chn_class import Channel

        called = []

        class _MyChannel(Channel):
            def service_update(self) -> None:
                called.append(True)

        object.__new__(_MyChannel).service_update()
        self.assertEqual(called, [True])


    def test_base_service_update_is_noop(self) -> None:
        """Base Channel.service_update() is a no-op and does not raise."""
        from resources.lib.chn_class import Channel

        instance = object.__new__(Channel)
        instance.service_update()  # must not raise

    def test_base_service_playback_changed_is_noop(self) -> None:
        """SUCCESS → channels do not have to handle playback changes."""

        from resources.lib.chn_class import Channel
        object.__new__(Channel).service_playback_changed()  # must not raise

    def test_playback_change_reaches_the_channel_once(self) -> None:
        """SUCCESS → a playback notification runs the channel callback on the next tick."""

        from resources.lib.service import RetroService, _ChannelTask

        callback = MagicMock(__name__="service_playback_changed")
        tasks = [_ChannelTask("Ch", MagicMock(), 0.0, 10, playback_callback=callback),
                 _ChannelTask("Other", MagicMock(), 0.0, 10)]
        instance = RetroService()

        instance._report_playback(tasks)
        callback.assert_not_called()

        instance.onNotification("xbmc", "Player.OnAVStart", "{}")
        callback.assert_not_called()
        instance._report_playback(tasks)
        instance._report_playback(tasks)
        callback.assert_called_once_with()


class TestRetroServiceEnrollmentGate(unittest.TestCase):
    """Manifest gate deciding which channels _enroll_channels() instantiates at all."""

    @classmethod
    def setUpClass(cls) -> None:
        from resources.lib.logger import Logger
        Logger.create_logger(None, str(cls), min_log_level=0)


    @classmethod
    def tearDownClass(cls) -> None:
        from resources.lib.addonsettings import AddonSettings
        AddonSettings.clear_cached_addon_settings_object()
        from resources.lib.logger import Logger
        if Logger.exists():
            Logger.instance().close_log()


    @staticmethod
    def _make_channel_info(name: str, service_interval: Any = None,
                           instance_interval: Any = None) -> MagicMock:
        """Build a ChannelInfo-like mock whose manifest fields drive the gate."""

        entry = MagicMock()
        entry.channelName = name
        entry.service_interval = service_interval
        channel = MagicMock()
        channel.service_interval = (instance_interval if instance_interval is not None
                                    else service_interval)
        entry.get_channel.return_value = channel
        return entry


    @staticmethod
    def _make_broken_channel_info(name: str, service_interval: Any = None) -> MagicMock:
        """Build a ChannelInfo-like mock whose get_channel() fails and returns None."""

        entry = MagicMock()
        entry.channelName = name
        entry.service_interval = service_interval
        entry.get_channel.return_value = None
        return entry


    @staticmethod
    def _enroll(entries: List[MagicMock]) -> List["_ChannelTask"]:
        """Run _enroll_channels() over *entries* with a stubbed ChannelIndex."""

        from resources.lib.service import RetroService
        with patch('resources.lib.service.ChannelIndex') as mock_index:
            mock_index.get_register.return_value.get_channels.return_value = entries
            return RetroService()._enroll_channels()


    def test_gate_skips_instantiation_when_channel_declares_no_service_work(self) -> None:
        """SUCCESS → a channel without service_interval is never constructed."""

        entry = self._make_channel_info("PlainCh", service_interval=None)

        tasks = self._enroll([entry])

        entry.get_channel.assert_not_called()
        self.assertEqual(tasks, [])


    def test_gate_instantiates_when_manifest_declares_service_interval(self) -> None:
        """SUCCESS → a manifest service_interval opts the channel into construction."""

        entry = self._make_channel_info("ServiceCh", service_interval=90)

        tasks = self._enroll([entry])

        entry.get_channel.assert_called_once()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].interval, 90)
        self.assertEqual(tasks[0].channel_name, "ServiceCh")


    def test_gate_only_instantiates_the_opted_in_channels(self) -> None:
        """SUCCESS → only channels declaring service work are constructed from a mixed index."""

        opted_out = self._make_channel_info("PlainCh", service_interval=None)
        service_ch = self._make_channel_info("ServiceCh", service_interval=90)

        tasks = self._enroll([opted_out, service_ch])

        opted_out.get_channel.assert_not_called()
        service_ch.get_channel.assert_called_once()
        self.assertEqual([t.channel_name for t in tasks], ["ServiceCh"])


    def test_gate_uses_the_manifest_value_not_the_instance_value(self) -> None:
        """SUCCESS → the gate reads the manifest even when the instance sets service_interval."""

        entry = self._make_channel_info("StaleCh", service_interval=None,
                                        instance_interval=90)

        tasks = self._enroll([entry])

        entry.get_channel.assert_not_called()
        self.assertEqual(tasks, [])


    def test_enroll_logs_error_naming_the_channel_when_get_channel_returns_none(self) -> None:
        """SUCCESS → a gated-in channel that fails to construct is logged as an error."""

        entry = self._make_broken_channel_info("BrokenCh", service_interval=90)

        with patch('resources.lib.service.Logger') as mock_logger:
            tasks = self._enroll([entry])

        self.assertEqual(tasks, [])
        mock_logger.error.assert_called_once()
        self.assertIn("BrokenCh", str(mock_logger.error.call_args))


    def test_enroll_continues_after_a_channel_fails_to_construct(self) -> None:
        """SUCCESS → a failed channel construction does not raise or stop later channels."""

        broken = self._make_broken_channel_info("BrokenCh", service_interval=90)
        healthy = self._make_channel_info("HealthyCh", service_interval=120)

        tasks = self._enroll([broken, healthy])

        self.assertEqual([t.channel_name for t in tasks], ["HealthyCh"])


class TestRetroServiceIntervalRefresh(unittest.TestCase):
    """Live re-read of a channel's interval by RetroService._refresh_interval()."""

    @classmethod
    def setUpClass(cls) -> None:
        from resources.lib.logger import Logger
        Logger.create_logger(None, str(cls), min_log_level=0)


    @classmethod
    def tearDownClass(cls) -> None:
        from resources.lib.addonsettings import AddonSettings
        AddonSettings.clear_cached_addon_settings_object()
        from resources.lib.logger import Logger
        if Logger.exists():
            Logger.instance().close_log()


    @staticmethod
    def _make_task(interval: int = 60, source: Any = None, last_seen: Any = None,
                   last_run: float = 0.0) -> "_ChannelTask":
        """Build a _ChannelTask with a stubbed callback and interval source."""

        from resources.lib.service import _ChannelTask

        callback = MagicMock()
        callback.__name__ = 'callback'
        return _ChannelTask("Ch", callback, last_run, interval,
                            interval_source=source,
                            last_interval_source_value=last_seen)


    def test_refresh_updates_interval_when_the_source_value_changed(self) -> None:
        """SUCCESS → a changed in-range source value replaces the task interval."""

        from resources.lib.service import RetroService

        task = self._make_task(interval=60, source=lambda: 120)

        RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, 120)


    def test_refresh_leaves_interval_untouched_without_a_source(self) -> None:
        """SUCCESS → a task without an interval_source keeps its pinned interval."""

        from resources.lib.service import RetroService

        task = self._make_task(interval=60, source=None)

        RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, 60)
        self.assertIsNone(task.last_interval_source_value)


    def test_refresh_keeps_last_good_interval_when_the_source_returns_none(self) -> None:
        """SUCCESS → a source that stops reporting keeps the last good interval."""

        from resources.lib.service import RetroService

        task = self._make_task(interval=120, source=lambda: None, last_seen=120)

        RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, 120)


    def test_refresh_keeps_last_good_interval_when_the_source_returns_garbage(self) -> None:
        """SUCCESS → a non-numeric source value keeps the last good interval."""

        from resources.lib.service import RetroService

        task = self._make_task(interval=120, source=lambda: "not-a-number")

        RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, 120)


    def test_refresh_never_unschedules_a_task_on_a_bad_value(self) -> None:
        """SUCCESS → an unusable source value never leaves the interval as None."""

        from resources.lib.service import RetroService

        instance = RetroService()
        for bad in (None, "", "abc", object()):
            with self.subTest(value=bad):
                task = self._make_task(interval=90, source=lambda v=bad: v)
                instance._refresh_interval(task)
                self.assertEqual(task.interval, 90)


    def test_refresh_clamps_an_out_of_range_source_value(self) -> None:
        """SUCCESS → an out-of-range source value is clamped, not rejected."""

        from resources.lib.service import RetroService, MAX_SERVICE_INTERVAL

        task = self._make_task(interval=60, source=lambda: MAX_SERVICE_INTERVAL + 100)

        RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, MAX_SERVICE_INTERVAL)


    def test_refresh_logs_the_change_only_once_for_a_repeated_value(self) -> None:
        """SUCCESS → an unchanged source value is not re-resolved or re-logged."""

        from resources.lib.service import RetroService

        instance = RetroService()
        task = self._make_task(interval=60, source=lambda: 120)

        with patch('resources.lib.service.Logger') as mock_logger:
            instance._refresh_interval(task)
            instance._refresh_interval(task)
            instance._refresh_interval(task)

        self.assertEqual(task.interval, 120)
        self.assertEqual(mock_logger.info.call_count, 1)


    def test_refresh_does_not_log_when_the_value_matches_the_interval(self) -> None:
        """SUCCESS → a source value equal to the current interval logs nothing."""

        from resources.lib.service import RetroService

        task = self._make_task(interval=60, source=lambda: 60)

        with patch('resources.lib.service.Logger') as mock_logger:
            RetroService()._refresh_interval(task)

        self.assertEqual(task.interval, 60)
        mock_logger.info.assert_not_called()


    def test_tick_applies_the_refreshed_interval_before_dispatching(self) -> None:
        """SUCCESS → _tick() dispatches a task that only became due after the refresh."""

        from resources.lib.service import RetroService, _ChannelTask

        instance = RetroService()
        instance.abortRequested = MagicMock(return_value=False)
        callback = MagicMock()
        callback.__name__ = 'callback'
        task = _ChannelTask("Ch", callback, time.time() - 100, 3600,
                            interval_source=lambda: 60)

        instance._tick([task])

        self.assertEqual(task.interval, 60)
        callback.assert_called_once()


class TestRunServiceBootstrap(unittest.TestCase):
    """Process bootstrap performed by run_service() before the main loop starts."""

    def setUp(self) -> None:
        from resources.lib.chn_class import Channel
        self._orig_is_service = Channel.is_service


    def tearDown(self) -> None:
        from resources.lib.chn_class import Channel
        Channel.is_service = self._orig_is_service


    @staticmethod
    def _run_service(ignore_ssl_errors: bool = False,
                     run_side_effect: Any = None) -> Dict[str, Any]:
        """Run run_service() with every global side effect patched out."""

        from resources.lib import service

        with patch('resources.lib.service.Logger') as mock_logger, \
                patch('resources.lib.service.AddonSettings') as mock_settings, \
                patch('resources.lib.service.UriHandler') as mock_uri, \
                patch('resources.lib.service.TextureHandler') as mock_texture, \
                patch('resources.lib.service.RetroService') as mock_retro:
            mock_settings.ignore_ssl_errors.return_value = ignore_ssl_errors
            mock_retro.return_value._run.side_effect = run_side_effect
            error = None
            try:
                service.run_service()
            except BaseException as exc:  # NOSONAR
                if run_side_effect is None:
                    raise
                error = exc
            mocks = {
                "logger": mock_logger,
                "settings": mock_settings,
                "uri": mock_uri,
                "texture": mock_texture,
                "retro": mock_retro,
                "error": error,
            }
        return mocks


    def test_run_service_marks_channels_as_headless(self) -> None:
        """SUCCESS → Channel.is_service is True for every channel built by the service."""

        from resources.lib.chn_class import Channel

        self._run_service()

        self.assertTrue(Channel.is_service)


    def test_run_service_creates_an_uri_handler_without_shared_state(self) -> None:
        """SUCCESS → the service UriHandler shares no cache or cookie jar with the plugin."""

        mocks = self._run_service()

        mocks["uri"].create_uri_handler.assert_called_once()
        kwargs = mocks["uri"].create_uri_handler.call_args[1]
        self.assertIsNone(kwargs["cache_dir"])
        self.assertIsNone(kwargs["cookie_jar"])


    def test_run_service_caps_the_web_time_out(self) -> None:
        """SUCCESS → the service UriHandler uses the shortened 10s request time-out."""

        mocks = self._run_service()

        self.assertEqual(mocks["uri"].create_uri_handler.call_args[1]["web_time_out"], 10)


    def test_run_service_passes_ignore_ssl_errors_from_the_settings(self) -> None:
        """SUCCESS → the ignore_ssl_errors setting reaches the UriHandler unchanged."""

        for configured in (True, False):
            with self.subTest(ignore_ssl_errors=configured):
                mocks = self._run_service(ignore_ssl_errors=configured)
                kwargs = mocks["uri"].create_uri_handler.call_args[1]
                self.assertEqual(kwargs["ignore_ssl_errors"], configured)


    def test_run_service_installs_a_texture_handler(self) -> None:
        """SUCCESS → the TextureHandler is installed with the new UriHandler instance."""

        mocks = self._run_service()

        mocks["texture"].set_texture_handler.assert_called_once()
        args = mocks["texture"].set_texture_handler.call_args[0]
        self.assertIs(args[2], mocks["uri"].instance.return_value)


    def test_run_service_installs_the_texture_handler_after_the_uri_handler(self) -> None:
        """SUCCESS → the UriHandler exists before the TextureHandler asks for its instance."""

        mocks = self._run_service()

        mocks["uri"].instance.assert_called()
        self.assertEqual(mocks["uri"].create_uri_handler.call_count, 1)


    def test_run_service_starts_the_main_loop(self) -> None:
        """SUCCESS → the bootstrap ends by running the RetroService main loop."""

        mocks = self._run_service()

        mocks["retro"].return_value._run.assert_called_once_with()


    def test_run_service_closes_the_log_when_the_main_loop_raises(self) -> None:
        """SUCCESS → a failing main loop propagates but still closes the service log file."""

        mocks = self._run_service(run_side_effect=RuntimeError("boom"))

        self.assertIsInstance(mocks["error"], RuntimeError)
        mocks["logger"].create_logger.return_value.close_log.assert_called_once_with()
