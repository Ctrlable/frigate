"""Ctrlable patches to frigate/video/ffmpeg.py: capture-thread subscriber leak,
restart backoff and reconnect-on-reachable.

The watchdog runs for an hour of fake time (one loop tick per fake second)
with ffmpeg, zmq and the network replaced, so each test takes well under a
second. Every test here fails on stock 0.18.0.
"""

import enum
import io
import json
import types
import unittest
from datetime import UTC
from datetime import datetime as real_datetime
from unittest import mock

import frigate.video.ffmpeg as ff


class Role(str, enum.Enum):
    detect = "detect"
    record = "record"


class _Subscriber:
    created = 0

    def __init__(self, *args, **kwargs):
        _Subscriber.created += 1

    def check_for_updates(self):
        return {}

    def stop(self):
        pass


class _Requestor:
    def send_data(self, *args):
        pass


class _SegmentSubscriber:
    def __init__(self, *args):
        pass

    def check_for_update(self, timeout=0):
        return (None, None)

    def stop(self):
        pass


class _LogPipe:
    def __init__(self, *args):
        pass

    def dump(self):
        pass

    def close(self):
        pass


def _value():
    return types.SimpleNamespace(value=0)


class _Clock:
    def __init__(self):
        self.now_ts = 1_000_000.0
        clock = self

        class FakeDatetime:
            @staticmethod
            def now(tz=None):
                d = real_datetime.fromtimestamp(clock.now_ts, UTC)
                return d if tz else d.astimezone()

            fromtimestamp = staticmethod(real_datetime.fromtimestamp)

        self.datetime = FakeDatetime
        self.time = types.SimpleNamespace(sleep=self.advance)

    def advance(self, seconds):
        self.now_ts += seconds


class _Stop:
    """stop_event whose wait() advances the fake clock; stops after `ticks`."""

    def __init__(self, clock, ticks):
        self.clock = clock
        self.left = ticks

    def wait(self, seconds):
        self.clock.advance(seconds)
        self.left -= 1
        return self.left < 0

    def is_set(self):
        return False


def _camera_config(retry_interval=10):
    return types.SimpleNamespace(
        name="cam",
        enabled=True,
        frame_shape_yuv=(2, 2),
        ffmpeg=types.SimpleNamespace(
            retry_interval=retry_interval,
            inputs=[
                types.SimpleNamespace(path="rtsp://127.0.0.1:8554/cam"),
                types.SimpleNamespace(path="rtsp://127.0.0.1:8554/cam_sub"),
            ],
        ),
        record=types.SimpleNamespace(enabled=True, enabled_in_config=True),
        detect=types.SimpleNamespace(fps=5),
        ffmpeg_cmds=[
            {"cmd": ["detect"], "roles": [Role.detect]},
            {"cmd": ["record"], "roles": [Role.record]},
        ],
    )


class _Scenario:
    """A camera that answers TCP from `reachable_at` and streams from
    `streams_at` seconds after the watchdog starts (None = never)."""

    CAMERA = ("10.0.0.20", 554)

    def __init__(self, reachable_at, streams_at):
        self.clock = _Clock()
        self.t0 = self.clock.now_ts
        self.reachable_at = reachable_at
        self.streams_at = streams_at
        self.starts = {"detect": [], "record": []}
        self.probes = 0

    def t(self):
        return self.clock.now_ts - self.t0

    def _ok(self, at):
        return at is not None and self.t() >= at

    def run(self, seconds):
        scenario = self

        class Capture:
            def __init__(self, *args, **kwargs):
                self.current_frame = types.SimpleNamespace(value=0)
                self.on = scenario._ok(scenario.streams_at)

            def start(self):
                pass

            def is_alive(self):
                if self.on:
                    self.current_frame.value = scenario.clock.now_ts
                return self.on

            def join(self, timeout=None):
                pass

        class Process:
            pid = 1
            stdout = io.BytesIO(b"")

            def __init__(self):
                self.on = scenario._ok(scenario.streams_at)

            def poll(self):
                return None if self.on else 1

            def terminate(self):
                pass

            def communicate(self, timeout=None):
                pass

            def wait(self, timeout=None):
                pass

            def kill(self):
                pass

        def start_ffmpeg(cmd, logger, logpipe, frame_size=None, ffmpeg_process=None):
            role = cmd[0]
            if ffmpeg_process is not None or role == "detect":
                scenario.starts[role].append(scenario.t())
            return Process()

        def connect(addr, timeout=None):
            scenario.probes += 1
            if addr != scenario.CAMERA or not scenario._ok(scenario.reachable_at):
                raise TimeoutError("timed out")
            return types.SimpleNamespace(close=lambda: None)

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        producers = {"producers": [{"url": "rtsp://user:pw@10.0.0.20/stream1"}]}
        patches = {
            "datetime": self.clock.datetime,
            "time": self.clock.time,
            "start_or_restart_ffmpeg": start_ffmpeg,
            "stop_ffmpeg": lambda *a, **k: None,
            "CameraCaptureRunner": Capture,
            "CameraConfigUpdateSubscriber": _Subscriber,
            "InterProcessRequestor": _Requestor,
            "RecordingsDataSubscriber": _SegmentSubscriber,
            "LogPipe": _LogPipe,
            "get_record_segment_time": lambda config: 10,
            "socket": types.SimpleNamespace(create_connection=connect),
            "urlopen": lambda url, timeout=None: Response(
                json.dumps(producers).encode()
            ),
        }
        with mock.patch.multiple(ff, create=True, **patches):
            watchdog = ff.CameraWatchdog(
                _camera_config(),
                3,
                None,
                _value(),
                _value(),
                _value(),
                _value(),
                _value(),
                None,
                _Stop(self.clock, seconds),
            )
            watchdog.run()
        return self


class TestCaptureThreadSubscriber(unittest.TestCase):
    def test_capture_frames_creates_no_config_subscriber(self):
        """Upstream #23999: one subscriber per capture start leaked in main."""
        config = types.SimpleNamespace(name="cam", enabled=True)

        class FrameManager:
            def write(self, name):
                return memoryview(bytearray(4))

            def close(self, name):
                pass

        class Frames:
            def __init__(self):
                self.items = []

            def put(self, item, block):
                self.items.append(item)
                if len(self.items) == 5:
                    config.enabled = False  # the watchdog's subscriber flips this

        class Process:
            stdout = io.BytesIO(b"\x01" * 400)

            def poll(self):
                return None

        frames = Frames()
        _Subscriber.created = 0
        stop = mock.Mock(is_set=mock.Mock(return_value=False))
        with mock.patch.object(ff, "CameraConfigUpdateSubscriber", _Subscriber):
            ff.capture_frames(
                Process(),
                config,
                3,
                0,
                (2, 2),
                FrameManager(),
                frames,
                _value(),
                _value(),
                _value(),
                stop,
            )
        self.assertEqual(_Subscriber.created, 0)
        # still stops once the camera is disabled
        self.assertEqual(len(frames.items), 5)


class TestRestartBackoff(unittest.TestCase):
    def test_unreachable_camera_restarts_about_once_a_minute(self):
        s = _Scenario(reachable_at=None, streams_at=None).run(3600)
        # stock: detect every 10 s (360/h), record every tick (3600/h)
        self.assertLess(len(s.starts["detect"]), 75)
        self.assertLess(len(s.starts["record"]), 75)
        self.assertGreater(len(s.starts["record"]), 50)

    def test_reachable_but_broken_stream_is_still_paced(self):
        """A probe that succeeds must not turn into a restart loop."""
        s = _Scenario(reachable_at=0, streams_at=None).run(3600)
        self.assertLess(len(s.starts["detect"]), 75)
        self.assertLess(len(s.starts["record"]), 75)

    def test_healthy_camera_is_not_restarted(self):
        s = _Scenario(reachable_at=0, streams_at=0).run(600)
        self.assertEqual(len(s.starts["detect"]), 1)
        self.assertEqual(s.starts["record"], [])


class TestReconnectWhenReachable(unittest.TestCase):
    def _reconnect_delay(self, back_at, streams_at):
        s = _Scenario(reachable_at=back_at, streams_at=streams_at).run(2400)
        detect = next(x for x in s.starts["detect"] if x >= streams_at)
        record = next(x for x in s.starts["record"] if x >= streams_at)
        return detect - streams_at, record - streams_at

    def test_reconnects_within_seconds_after_long_outage(self):
        # backoff is at 60 s by now; the probe must bring it back much sooner
        for back_at in (1800, 1830.5):
            for streams_at in (back_at, back_at + 3, back_at + 20):
                with self.subTest(back_at=back_at, streams_at=streams_at):
                    detect, record = self._reconnect_delay(back_at, streams_at)
                    self.assertLessEqual(detect, 6)
                    self.assertLessEqual(record, 6)

    def test_probe_targets_the_camera_behind_go2rtc(self):
        s = _Scenario(reachable_at=None, streams_at=None).run(600)
        # resolved via go2rtc's producer URL, probed every 5 s while failing
        self.assertGreater(s.probes, 60)


if __name__ == "__main__":
    unittest.main()
