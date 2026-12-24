# SPDX-License-Identifier: GPL-3.0-or-later

import json
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock, patch

import xbmcgui

from resources.lib.urihandler import UriHandler, UriStatus
from .channeltest import ChannelTest

STREAM_URL = "https://cdn.example.com/stream.mpd"


class _FakeWindow:
    """ The part of xbmcgui.Window that is missing from the Kodi emulator. """

    properties: Dict[str, str] = {}

    def __init__(self, window_id: int) -> None:
        self._id = window_id


    def setProperty(self, key: str, value: str) -> None:  # NOSONAR
        self.properties[key] = value


    def getProperty(self, key: str) -> str:  # NOSONAR
        return self.properties.get(key, "")


class TestNlzietPlayoutEvents(ChannelTest):
    """ Playback reporting, from the stream set-up in the plugin to the call by the service. """

    def __init__(self, method_name: str) -> None:
        super().__init__(method_name, "channel.nlziet.nlziet", None)


    def setUp(self) -> None:
        UriHandler.instance().status = UriStatus(code=0, url=None, error=False, reason=None)
        with patch("resources.lib.urihandler.UriHandler.open",
                   return_value='{"heartbeatInterval": 90, "isAppBlocked": false}'), \
                patch("resources.lib.xbmcwrapper.XbmcWrapper.show_yes_no"):
            super().setUp()

        import playoutevents
        self.module = playoutevents
        _FakeWindow.properties = {}
        self.now = 1767297600.0  # 2026-01-01T20:00:00Z
        self.player = MagicMock()
        self.player.isPlaying.return_value = True
        self.player.getPlayingFile.return_value = f"{STREAM_URL}|User-Agent=x"
        self.player.getTime.return_value = 0.0
        self.paused = False
        self.sent: List[Tuple[str, Dict[str, Any]]] = []

        for patcher in (
                patch.object(xbmcgui, "Window", _FakeWindow, create=True),
                patch("playoutevents.xbmc.Player", return_value=self.player),
                patch("playoutevents.xbmc.getCondVisibility", side_effect=lambda _: self.paused),
                patch("playoutevents.time.time", side_effect=lambda: self.now)):
            patcher.start()
            self.addCleanup(patcher.stop)

        # Messages grow during a session, so keep a copy of each one as it was sent.
        self.reporter = playoutevents.PlayoutReporter(
            lambda kind, message: self.sent.append((kind, json.loads(json.dumps(message)))))


    @staticmethod
    def _handshake(stream_type: str = "Vod", **asset: Any) -> Dict[str, Any]:
        return {
            "asset": dict({"durationInSeconds": 3600}, **asset),
            "enablePlayoutEvents": True,
            "manifestUrl": STREAM_URL,
            "streamSessionData": {"streamSessionDataString": "session"},
            "type": stream_type,
        }


    def _play(self, seconds: float) -> None:
        self.now += seconds
        self.player.getTime.return_value += seconds


    def _event_types(self) -> List[str]:
        return [event["type"] for event in self.sent[-1][1]["playerEvents"]]


    def test_reports_a_vod_session(self) -> None:
        """SUCCESS → start, progress and stop are reported with the position in seconds."""

        self.module.announce_stream(self._handshake())
        self.reporter.update()
        self._play(90)
        self.reporter.update()
        self._play(10)
        self.player.isPlaying.return_value = False
        self.reporter.update()

        self.assertEqual([kind for kind, _ in self.sent], ["vod"] * 3)
        messages = [message for _, message in self.sent]
        self.assertEqual([m["messageType"] for m in messages],
                         ["SessionStarted", "SessionActive", "SessionStopped"])
        self.assertEqual([m["lastSeenProgressUpdate"] for m in messages], [0.0, 90.0, 100.0])
        self.assertEqual(messages[0]["duration"], 3600)
        self.assertEqual(messages[0]["streamSessionData"], {"streamSessionDataString": "session"})
        self.assertEqual([e["id"] for e in messages[-1]["playerEvents"]],
                         ["playoutevent-0", "playoutevent-1"])
        self.assertEqual([e["type"] for e in messages[-1]["sessionEvents"]],
                         ["SessionStarted", "SessionStopped"])


    def test_reports_nothing_after_the_session_stopped(self) -> None:
        """SUCCESS → a stopped session is reported once."""

        self.module.announce_stream(self._handshake())
        self.reporter.update()
        self.player.isPlaying.return_value = False
        self.reporter.update()
        self.reporter.update()
        self.assertEqual(len(self.sent), 2)


    def test_ignores_other_videos(self) -> None:
        """SUCCESS → a video that was not announced is not reported."""

        self.module.announce_stream(self._handshake())
        self.player.getPlayingFile.return_value = "https://example.com/other.mpd"
        self.reporter.update()
        self.assertEqual(self.sent, [])


    def test_ignores_streams_without_playout_events(self) -> None:
        """SUCCESS → NLZIET can turn reporting off per stream."""

        self.module.announce_stream(dict(self._handshake(), enablePlayoutEvents=False))
        self.reporter.update()
        self.assertEqual(self.sent, [])


    def test_pause_and_resume(self) -> None:
        """SUCCESS → a pause ends the playing period and resuming starts another."""

        self.module.announce_stream(self._handshake())
        self.reporter.update()
        self._play(30)
        self.paused = True
        self.reporter.update()
        self.assertEqual(self._event_types(), ["PlayStarted", "PlayEnded"])

        self.now += 600
        self.paused = False
        self.reporter.update()
        self.assertEqual(self._event_types(), ["PlayStarted", "PlayEnded", "PlayStarted"])
        self.assertEqual(self.sent[-1][1]["playerEvents"][-1]["progress"], 30.0)


    def test_seek(self) -> None:
        """SUCCESS → a seek ends the period at the old and starts one at the new position."""

        self.module.announce_stream(self._handshake())
        self.reporter.update()
        self._play(30)
        self.player.getTime.return_value = 1800.0
        self.reporter.update()

        events = self.sent[-1][1]["playerEvents"]
        self.assertEqual([(e["type"], e["progress"]) for e in events],
                         [("PlayStarted", 0.0), ("PlayEnded", 30.0), ("PlayStarted", 1800.0)])


    def test_another_stream_stops_the_session(self) -> None:
        """SUCCESS → switching streams stops the first session and starts a second."""

        self.module.announce_stream(self._handshake())
        self.reporter.update()
        other = "https://cdn.example.com/other.mpd"
        self.module.announce_stream(dict(self._handshake("Live"), manifestUrl=other))
        self.player.getPlayingFile.return_value = other
        self.reporter.update()
        self.assertEqual([(kind, m["messageType"]) for kind, m in self.sent],
                         [("vod", "SessionStarted"), ("vod", "SessionStopped"),
                          ("epg", "SessionStarted")])


    def test_live_progress_is_the_dutch_broadcast_time(self) -> None:
        """SUCCESS → live progress is the time of the broadcast, behind by the offset."""

        self.module.announce_stream(self._handshake("Live"), live_offset=60)
        self.player.getTime.return_value = 500.0
        self.reporter.update()
        self.assertEqual(self.sent[-1][1]["lastSeenProgressUpdate"],
                         "2026-01-01T20:59:00.000+01:00")


    def test_replay_progress_counts_from_the_start_of_the_stream(self) -> None:
        """SUCCESS → replay progress is the original broadcast time of what is shown."""

        self.module.announce_stream(
            self._handshake("Replay", streamStartAt="2025-12-31T10:00:00+01:00"))
        self.player.getTime.return_value = 120.0
        self.reporter.update()
        self.assertEqual(self.sent[-1][1]["lastSeenProgressUpdate"],
                         "2025-12-31T10:02:00.000+01:00")


    def _set_up_and_play(self, enabled: str) -> MagicMock:
        """ Resolve a stream as the plugin does, then run the callback of the service. """

        with patch.object(self.channel, "_get_setting", return_value=enabled), \
                patch.object(self.channel._handler, "reload_session"), \
                patch("resources.lib.urihandler.UriHandler.open",
                      return_value=json.dumps(self._handshake())):
            self.assertIsNotNone(self.channel._configure_drm_stream("https://example.com/"))
            with patch("resources.lib.urihandler.UriHandler.open", return_value="{}") as mock_open:
                self.channel.service_playback_changed()
        return mock_open


    def test_service_reports_the_stream_of_the_plugin(self) -> None:
        """SUCCESS → a stream set up by the plugin is reported by the service."""

        mock_open = self._set_up_and_play("true")
        mock_open.assert_called_once()
        self.assertTrue(mock_open.call_args[0][0].endswith("/v9/playoutevents/vod/SessionStarted"))
        self.assertEqual(mock_open.call_args[1]["json"]["messageType"], "SessionStarted")


    def test_service_reports_nothing_when_disabled(self) -> None:
        """SUCCESS → nothing is announced or reported when the setting is off."""

        self._set_up_and_play("false").assert_not_called()
        self.assertEqual(_FakeWindow.properties, {})
