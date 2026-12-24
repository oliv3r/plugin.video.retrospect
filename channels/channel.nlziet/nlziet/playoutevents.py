# SPDX-License-Identifier: GPL-3.0-or-later
""" Reports playback sessions to NLZIET. """

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Union

import pytz
import xbmc
import xbmcgui

from resources.lib.logger import Logger

STREAM_TYPE_REPLAY = "Replay"
STREAM_TYPE_VOD = "Vod"

_KODI_HOME_WINDOW = 10000
_STREAM_PROPERTY = "retrospect.nlziet.stream"
_SEEK_THRESHOLD = 5  # seconds


def announce_stream(handshake: Dict[str, Any], live_offset: int = 0) -> None:
    """ Tell the background service which stream is about to be played.

    Plugin and service share no memory, so this goes through a Kodi window property.

    :param handshake:    The stream handshake response.
    :param live_offset:  Seconds behind the live edge at which a live stream starts.

    """

    if not handshake.get("enablePlayoutEvents") or not handshake.get("streamSessionData"):
        return

    asset = handshake.get("asset") or {}
    xbmcgui.Window(_KODI_HOME_WINDOW).setProperty(_STREAM_PROPERTY, json.dumps({
        "duration": asset.get("durationInSeconds"),
        "live_offset": live_offset,
        "session_data": handshake["streamSessionData"],
        "start_at": asset.get("streamStartAt"),
        "type": handshake.get("type"),
        "url": handshake["manifestUrl"],
    }))


def announced_stream() -> Optional[Dict[str, Any]]:
    """ The stream that was last announced by the plugin.

    :returns:   The stream, or ``None`` if there is none.

    """

    value = xbmcgui.Window(_KODI_HOME_WINDOW).getProperty(_STREAM_PROPERTY)
    return json.loads(value) if value else None


class PlayoutSession:
    """ The playback of a single stream, in the form in which NLZIET expects it. """

    def __init__(self, stream: Dict[str, Any], position: float) -> None:
        """
        :param stream:    The announced stream.
        :param position:  The player position in seconds.

        """

        self.url: str = stream["url"]
        self._stream = stream
        self._position = position
        self._position_at = time.time()
        self._live_start = self._position_at - stream["live_offset"] - position
        self._playing = False
        self._player_events: List[Dict[str, Any]] = []
        self._session_events: List[Dict[str, Any]] = []


    @property
    def kind(self) -> str:
        """ The kind of session, as used in the reporting URL. """

        return "vod" if self._stream["type"] == STREAM_TYPE_VOD else "epg"


    def start(self, paused: bool) -> Dict[str, Any]:
        """ Start the session.

        :param paused:  Whether the player is paused.
        :returns:       The message to report.

        """

        self._add_event(self._session_events, "sessionevent", "SessionStarted")
        self._set_playing(not paused)
        return self._message("SessionStarted")


    def update(self, position: float, paused: bool) -> Dict[str, Any]:
        """ Process the current state of the player.

        :param position:  The player position in seconds.
        :param paused:    Whether the player is paused.
        :returns:         The message to report.

        """

        expected = self._expected_position()
        if abs(position - expected) > _SEEK_THRESHOLD:
            self._position = expected
            self._set_playing(False)

        self._position = position
        self._position_at = time.time()
        self._set_playing(not paused)
        return self._message("SessionActive")


    def stop(self) -> Dict[str, Any]:
        """ Stop the session.

        :returns:   The message to report.

        """

        self._position = self._expected_position()
        self._set_playing(False)
        self._add_event(self._session_events, "sessionevent", "SessionStopped")
        return self._message("SessionStopped")


    def _expected_position(self) -> float:
        if not self._playing:
            return self._position

        position = self._position + time.time() - self._position_at
        duration = self._stream["duration"]
        return min(position, duration) if self.kind == "vod" and duration else position


    def _set_playing(self, playing: bool) -> None:
        if playing == self._playing:
            return

        self._playing = playing
        self._add_event(self._player_events, "playoutevent",
                        "PlayStarted" if playing else "PlayEnded", progress=self._progress())


    def _progress(self) -> Union[float, str]:
        if self.kind == "vod":
            return self._position

        start = self._live_start
        if self._stream["type"] == STREAM_TYPE_REPLAY and self._stream["start_at"]:
            start = datetime.fromisoformat(self._stream["start_at"]).timestamp()
        progress = datetime.fromtimestamp(start + self._position, pytz.timezone("Europe/Amsterdam"))
        return progress.isoformat(timespec="milliseconds")


    def _message(self, message_type: str) -> Dict[str, Any]:
        message = {
            "clientRequestTime": self._now(),
            "lastSeenProgressUpdate": self._progress(),
            "messageType": message_type,
            "playerEvents": self._player_events,
            "sessionEvents": self._session_events,
            "streamSessionData": self._stream["session_data"],
        }
        if self.kind == "vod":
            message["duration"] = self._stream["duration"]
        return message


    def _add_event(self, events: List[Dict[str, Any]], prefix: str, event_type: str,
                   **details: Any) -> None:
        events.append(dict(id=f"{prefix}-{len(events)}", occurredAt=self._now(),
                           type=event_type, **details))


    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class PlayoutReporter:
    """ Follows the Kodi player and reports what it plays from NLZIET. """

    def __init__(self, send: Callable[[str, Dict[str, Any]], None]) -> None:
        """
        :param send:  Sends a message, given the kind of session and the message.

        """

        self._send = send
        self._session: Optional[PlayoutSession] = None


    def update(self) -> None:
        """ Report the current state of the player. """

        player = xbmc.Player()
        stream = self._playing_stream(player)

        if self._session and (stream is None or stream["url"] != self._session.url):
            self._send(self._session.kind, self._session.stop())
            self._session = None

        if stream is None:
            return

        paused = bool(xbmc.getCondVisibility("Player.Paused"))
        position = player.getTime()
        if self._session:
            self._send(self._session.kind, self._session.update(position, paused))
            return

        self._session = PlayoutSession(stream, position)
        Logger.debug(f"NLZIET: Reporting playback of a {stream['type']} stream")
        self._send(self._session.kind, self._session.start(paused))


    @staticmethod
    def _playing_stream(player: xbmc.Player) -> Optional[Dict[str, Any]]:
        if not player.isPlaying():
            return None

        stream = announced_stream()
        if stream and player.getPlayingFile().split("|")[0] == stream["url"]:
            return stream
        return None
