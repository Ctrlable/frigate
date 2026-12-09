"""Ctrlable 0.18.4-ctrlable.2 API fixes (backports of upstream 0.19 work).

1. /recordings/unavailable asks SQLite once per camera with a bounded
   start_time range instead of "camera IN (...)", which scanned every listed
   camera's rows (upstream #24011/#25068).
2. /recordings/unavailable walks the gaps between recordings instead of
   every scale-sized bucket of the requested span (upstream #25068).
3. /{camera}/latest.{ext} stays async but fetches, resizes and encodes the
   frame in a worker thread (upstream discussion #25111).
"""

import asyncio
import time
from datetime import datetime
from unittest.mock import MagicMock

import numpy as np
from fastapi import Request

from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.models import Recordings
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

CAMERAS = ["front_door", "back_yard"]


class TestCtrlableApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Recordings])
        self.app = super().create_app()

        async def mock_get_current_user(request: Request):
            return {
                "username": request.headers.get("remote-user"),
                "role": request.headers.get("remote-role"),
            }

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return CAMERAS

        self.app.dependency_overrides[get_current_user] = mock_get_current_user
        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _insert_recording(self, id: str, camera: str, start: float, end: float):
        Recordings.insert(
            id=id,
            path=f"/media/recordings/{id}.mp4",
            camera=camera,
            start_time=start,
            end_time=end,
            duration=end - start,
            motion=0,
        ).execute()

    def _capture_sql(self) -> list[str]:
        statements: list[str] = []
        original = self.db.execute_sql

        def execute_sql(sql, *args, **kwargs):
            statements.append(sql)
            return original(sql, *args, **kwargs)

        self.db.execute_sql = execute_sql
        return statements

    def test_unavailable_queries_each_camera_by_index_range(self):
        self._insert_recording("a", "front_door", 1000, 1100)
        self._insert_recording("b", "back_yard", 1050, 1200)
        statements = self._capture_sql()

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/recordings/unavailable",
                params={"after": 900, "before": 1300, "scale": 10},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {"start_time": 900, "end_time": 1000},
                {"start_time": 1200, "end_time": 1300},
            ],
        )
        recording_queries = [s for s in statements if '"recordings"' in s]
        self.assertEqual(len(recording_queries), len(CAMERAS), recording_queries)
        for sql in recording_queries:
            self.assertNotIn(" IN (", sql)
            self.assertIn('"camera" = ?', sql)

    def test_unavailable_wide_span_is_not_walked_bucket_by_bucket(self):
        self._insert_recording("only", "front_door", 1000, 1100)
        span_end = 20_000_000  # 20 million 1 s buckets: seconds when walked

        with AuthTestClient(self.app) as client:
            started = time.monotonic()
            response = client.get(
                "/recordings/unavailable",
                params={"after": 1, "before": span_end, "scale": 1},
            )
            elapsed = time.monotonic() - started

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {"start_time": 1, "end_time": 1000},
                {"start_time": 1100, "end_time": span_end},
            ],
        )
        self.assertLess(elapsed, 2.0)

    def test_latest_frame_work_runs_off_the_event_loop(self):
        on_loop: list[bool] = []

        def get_current_frame(camera, draw_options=None):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                on_loop.append(False)
            return np.zeros((90, 160, 3), np.uint8)

        processor = MagicMock()
        processor.get_current_frame.side_effect = get_current_frame
        processor.get_current_frame_time.return_value = datetime.now().timestamp()
        self.app.detected_frames_processor = processor

        with AuthTestClient(self.app) as client:
            response = client.get("/front_door/latest.jpg", params={"height": 45})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(on_loop, [False])
