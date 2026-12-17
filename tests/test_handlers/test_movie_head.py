from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from motioneye.handlers.movie_playback import MoviePlaybackHandler
from tests.test_handlers import _FAKE_CAMERA_CONFIG, HandlerTestCase


class MovieHeadTest(HandlerTestCase):
    """HEAD on a movie answers as GET does, without the body."""

    handler_cls = MoviePlaybackHandler

    def setUp(self):
        super().setUp()
        self._tmp = TemporaryDirectory()
        self._camera_patch = patch(
            'motioneye.config.get_camera',
            return_value={**_FAKE_CAMERA_CONFIG, 'target_dir': self._tmp.name},
        )
        self._camera_patch.start()
        path = Path(self._tmp.name, '2026-12-18', '10-20-30.mp4')
        path.parent.mkdir()
        path.write_bytes(b'data')

    def tearDown(self):
        self._camera_patch.stop()
        self._tmp.cleanup()
        super().tearDown()

    def head(self, path, cookie=True):
        headers = {'Cookie': self.make_session_cookie('admin')} if cookie else {}
        return self.fetch(path, method='HEAD', headers=headers)

    def test_a_played_movie_has_its_type_and_length(self):
        response = self.head('/movie/1/playback/2026-12-18/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertEqual('video/mp4', response.headers['Content-Type'])
        self.assertEqual('4', response.headers['Content-Length'])
        self.assertEqual(b'', response.body)

    def test_a_downloaded_movie_has_its_name(self):
        response = self.head('/movie/1/download/2026-12-18/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=test_2026-12-18_10-20-30.mp4;',
            response.headers['Content-Disposition'],
        )

    def test_an_unknown_camera_is_not_found(self):
        response = self.head('/movie/9/playback/2026-12-18/10-20-30.mp4')

        self.assertEqual(404, response.code)

    def test_it_needs_a_login_as_get_does(self):
        response = self.head('/movie/1/playback/2026-12-18/10-20-30.mp4', cookie=False)

        self.assertEqual(403, response.code)
