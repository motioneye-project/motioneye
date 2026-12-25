from __future__ import annotations

from io import BytesIO
from json import dumps, loads
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from tornado.httpclient import HTTPRequest, HTTPResponse

from motioneye.handlers.movie_playback import MoviePlaybackHandler
from tests.test_handlers import RemoteCameraTestCase


class RemoteMissingMediaTest(RemoteCameraTestCase):
    """A movie or picture that a hub cannot fetch from the camera's motionEye: a movie
    gave 500 with two errors in the answer, and a picture 200 with an error."""

    handler_cls = MoviePlaybackHandler

    _PATHS = (
        '/movie/1/playback/2026-12-13/gone.mp4',
        '/movie/1/download/2026-12-13/gone.mp4',
        '/picture/1/download/2026-12-13/gone.jpg',
    )

    def setUp(self):
        super().setUp()
        self._cache = TemporaryDirectory()
        self._cache_patch = patch.object(
            MoviePlaybackHandler, 'tmpdir', self._cache.name
        )
        self._cache_patch.start()

    def tearDown(self):
        self._cache_patch.stop()
        self._cache.cleanup()
        super().tearDown()

    def assert_answers(self, code, error, **remote_fetch):
        client = Mock(return_value=Mock(fetch=AsyncMock(**remote_fetch)))
        for path in self._PATHS:
            with self.subTest(path=path):
                with patch('motioneye.remote.AsyncHTTPClient', client):
                    response = self.fetch_as_admin(path)

                self.assertEqual(code, response.code)
                # a single error: a second one after it would not parse
                self.assertTrue(loads(response.body)['error'].endswith(': ' + error))

    @staticmethod
    def remote_answer(code, error):
        return HTTPResponse(
            HTTPRequest('http://remote/'),
            code,
            buffer=BytesIO(dumps({'error': error}).encode()),
        )

    def test_a_file_that_is_not_there(self):
        self.assert_answers(
            404, 'no such file', return_value=self.remote_answer(404, 'no such file')
        )

    def test_another_error_of_the_remote(self):
        self.assert_answers(
            502, 'server error', return_value=self.remote_answer(500, 'server error')
        )

    def test_a_remote_that_is_switched_off(self):
        self.assert_answers(
            502,
            'Connection refused',
            side_effect=ConnectionRefusedError('[Errno 111] Connection refused'),
        )
