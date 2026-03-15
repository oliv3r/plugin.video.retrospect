# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import dataclasses
import os.path
import time
from typing import Any, Callable, List, Optional

import xbmc

from resources.lib.addonsettings import AddonSettings
from resources.lib.helpers.channelimporter import ChannelIndex
from resources.lib.logger import Logger
from resources.lib.retroconfig import Config
from resources.lib.textures import TextureHandler
from resources.lib.urihandler import UriHandler

MIN_SERVICE_INTERVAL = 60     # 1 minute
MAX_SERVICE_INTERVAL = 3600   # 60 minutes

_CHECK_INTERVAL = 2           # seconds between stop-condition checks in the main loop


@dataclasses.dataclass
class _ChannelTask:
    channel_name: str
    callback: Callable[[], None]
    last_run: float
    interval: int

    interval_source: Optional[Callable[[], Any]] = None
    """ Supplies the channel's live interval each pass; ``None`` pins ``interval``. """

    last_interval_source_value: Any = None
    """ Last value seen from ``interval_source``, so an unchanged value is not re-resolved. """


class RetroService(xbmc.Monitor):
    """ Background service that dispatches periodic callbacks to enrolled channels. """

    def __init__(self) -> None:
        super(RetroService, self).__init__()


    @staticmethod
    def _resolve_interval(raw: Any) -> Optional[int]:
        """
        Convert *raw* to a clamped integer interval.

        :param raw:     Value to convert; any type accepted by ``int()``.
        :returns:       - Clamped interval in ``[MIN_SERVICE_INTERVAL, MAX_SERVICE_INTERVAL]``.
                        - ``None`` if *raw* is ``None`` or not numeric.
        """

        try:
            interval = int(raw)
        except (TypeError, ValueError):
            if raw is not None:
                Logger.error("RetroService: invalid interval=%r", raw)
            return None

        if not (MIN_SERVICE_INTERVAL <= interval <= MAX_SERVICE_INTERVAL):
            Logger.warning(
                "RetroService: interval=%ss out of range [%s, %s] — clamping",
                interval, MIN_SERVICE_INTERVAL, MAX_SERVICE_INTERVAL)
            interval = max(MIN_SERVICE_INTERVAL, min(interval, MAX_SERVICE_INTERVAL))

        return interval


    def _enroll_channels(self) -> List[_ChannelTask]:
        """ Enroll channels that opt into background service tasks.

        :returns:   List of tasks for all channels that expose a ``service_update`` callback.
        """

        tasks: List[_ChannelTask] = []

        channel_index = ChannelIndex.get_register()
        for channel_entry in channel_index.get_channels():
            # The manifest fields are a gate only: most channels want no service work at all and
            # constructing them is not free, so decide before instantiating anything.
            wants_service_update = channel_entry.service_interval is not None
            if not wants_service_update:
                Logger.debug("RetroService: '%s' declares no service work — not enrolling",
                             channel_entry.channelName)
                continue

            channel = channel_entry.get_channel()
            if channel is None:
                Logger.error("RetroService: could not instantiate '%s' — skipping",
                             channel_entry.channelName)
                continue

            # The instance is authoritative: channels may update their interval at runtime.
            service_interval = self._resolve_interval(
                getattr(channel, 'service_interval', None))
            if service_interval is not None:
                tasks.append(_ChannelTask(
                    channel_name=channel_entry.channelName,
                    callback=channel.service_update,
                    last_run=0.0,
                    interval=service_interval,
                    interval_source=lambda ch=channel: getattr(ch, 'service_interval', None)))
                Logger.info("RetroService: '%s' [service_update] every %ss",
                            channel_entry.channelName, service_interval)

        Logger.info("RetroService: %d task(s) enrolled", len(tasks))
        return tasks


    def _refresh_interval(self, task: _ChannelTask) -> None:
        # A channel may adjust its own interval at runtime, so the value captured at enrolment
        # goes stale. An unusable value keeps the last good interval: never un-schedule a task.
        if task.interval_source is None:
            return

        raw = task.interval_source()
        if raw == task.last_interval_source_value:
            return

        task.last_interval_source_value = raw
        interval = self._resolve_interval(raw)
        if interval is None:
            return

        if interval != task.interval:
            Logger.info("RetroService: '%s' interval %ss -> %ss",
                        task.channel_name, task.interval, interval)
            task.interval = interval


    def _tick(self, tasks: List[_ChannelTask]) -> None:
        """ Run pending service tasks.

        :param tasks:   List of enrolled channel tasks to evaluate and dispatch.

        """

        now = time.time()
        for task in tasks:
            if self.abortRequested():
                return

            self._refresh_interval(task)
            if now - task.last_run < task.interval:
                continue

            Logger.debug("RetroService: calling [%s] for '%s'",
                         task.callback.__name__, task.channel_name)
            try:
                # The plugin process writes the same settings file, and saving any setting writes
                # the whole file. Start from what is on disk, to not restore outdated values.
                AddonSettings.clear_cached_addon_settings_object()
                task.callback()
                Logger.debug("RetroService: [%s] done for '%s'",
                             task.callback.__name__, task.channel_name)
            except KeyboardInterrupt:
                raise
            except BaseException as e:
                Logger.warning("RetroService: [%s] failed for '%s': %s",
                               task.callback.__name__, task.channel_name, e)
            finally:
                task.last_run = now


    def _run(self) -> None:
        """ Service main loop. """

        Logger.info("RetroService: started")

        tasks = self._enroll_channels()

        if not tasks:
            Logger.info("RetroService: no tasks enrolled")
            return

        tick = min(_CHECK_INTERVAL, min(task.interval for task in tasks))
        Logger.info("RetroService: entering main loop")
        Logger.debug("RetroService: main loop tick every %ss", tick)
        while not self.waitForAbort(tick):
            self._tick(tasks)

        Logger.info("RetroService: stopped")


def run_service() -> None:
    """ Bootstrap the logger and run the Retrospect background service. """

    log_file = Logger.create_logger(
        os.path.join(Config.profileDir, Config.logFileNameAddon),
        Config.appName + " [service]",
        append=False,
        dual_logger=lambda msg, level=4: xbmc.log(msg, level))

    try:
        UriHandler.create_uri_handler(
            # No shared HTTP cache: it would contend with the plugin process over the same files.
            cache_dir=None,
            # In-memory jar: the shared cookiejar.dat has no cross-process lock and is saved on
            # every request, so this long-lived process would clobber the plugin's fresh cookies.
            cookie_jar=None,
            ignore_ssl_errors=AddonSettings.ignore_ssl_errors(),
            # Lower than the 30s default: caps how long an in-flight request stalls Kodi shutdown.
            web_time_out=10)
        TextureHandler.set_texture_handler(Config, Logger.instance(), UriHandler.instance())

        RetroService()._run()
    finally:
        log_file.close_log()
