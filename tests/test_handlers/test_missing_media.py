from __future__ import annotations

from json import loads
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from motioneye.handlers.movie_playback import MoviePlaybackHandler
from tests.test_handlers import _FAKE_CAMERA_CONFIG, HandlerTestCase


class MissingMediaTest(HandlerTestCase):
    """A movie or picture that is not there answers 404: playing or downloading
    a movie gave 500, and downloading a picture 200 with nothing in it."""

    handler_cls = MoviePlaybackHandler

    def setUp(self):
        super().setUp()
        self._tmp = TemporaryDirectory()
        self._camera_patch = patch(
            'motioneye.config.get_camera',
            return_value={**_FAKE_CAMERA_CONFIG, 'target_dir': self._tmp.name},
        )
        self._camera_patch.start()
        for name in ('10-20-30.mp4', '10-20-30.jpg'):
            path = Path(self._tmp.name, '2026-12-13', name)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'data')

    def tearDown(self):
        self._camera_patch.stop()
        self._tmp.cleanup()
        super().tearDown()

    def fetch_as_admin(self, path):
        return self.fetch(path, headers={'Cookie': self.make_session_cookie('admin')})

    def test_a_missing_movie(self):
        for op in ('playback', 'download'):
            with self.subTest(op=op):
                response = self.fetch_as_admin(f'/movie/1/{op}/2026-12-13/gone.mp4')

                self.assertEqual(404, response.code)
                self.assertEqual({'error': 'no such movie'}, loads(response.body))

    def test_a_missing_picture(self):
        response = self.fetch_as_admin('/picture/1/download/2026-12-13/gone.jpg')

        self.assertEqual(404, response.code)
        self.assertEqual({'error': 'no such picture'}, loads(response.body))

    def test_files_that_are_there_are_still_sent(self):
        for path in (
            '/movie/1/playback/2026-12-13/10-20-30.mp4',
            '/movie/1/download/2026-12-13/10-20-30.mp4',
            '/picture/1/download/2026-12-13/10-20-30.jpg',
        ):
            with self.subTest(path=path):
                response = self.fetch_as_admin(path)

                self.assertEqual(200, response.code)
                self.assertEqual(b'data', response.body)
