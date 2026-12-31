from __future__ import annotations

from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import AsyncMock, patch

from motioneye import config
from motioneye.handlers.movie_playback import MovieDownloadHandler, MoviePlaybackHandler
from motioneye.utils import CommonExternalResponse
from motioneye.utils.authstate import generate_hmac_signature
from tests.test_handlers import (
    _FAKE_CAMERA_CONFIG,
    HandlerTestCase,
    RemoteCameraTestCase,
)


class LocalDownloadNameTest(HandlerTestCase):
    """Downloading from the motionEye that the camera belongs to: the file is named
    after the camera, the folders and the file name."""

    handler_cls = MovieDownloadHandler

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

    def test_a_movie_is_named_with_its_folder(self):
        response = self.fetch_as_admin('/movie/1/download/2026-12-13/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=test_2026-12-13_10-20-30.mp4;',
            response.headers['Content-Disposition'],
        )

    def test_a_picture_is_named_with_its_folder(self):
        response = self.fetch_as_admin('/picture/1/download/2026-12-13/10-20-30.jpg')

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=test_2026-12-13_10-20-30.jpg;',
            response.headers['Content-Disposition'],
        )

    def test_a_played_movie_has_no_name(self):
        response = self.fetch_as_admin('/movie/1/playback/2026-12-13/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertNotIn('Content-Disposition', response.headers)

    def test_a_folder_that_a_header_cannot_hold_does_not_stop_the_download(self):
        path = Path(self._tmp.name, 'Вход', '10-20-30.mp4')
        path.parent.mkdir()
        path.write_bytes(b'data')

        response = self.fetch_as_admin(
            '/movie/1/download/%D0%92%D1%85%D0%BE%D0%B4/10-20-30.mp4'
        )

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=test______10-20-30.mp4;',
            response.headers['Content-Disposition'],
        )


class RemoteDownloadNameTest(RemoteCameraTestCase):
    """Downloading through a hub, a motionEye that shows another motionEye's camera:
    the file gets the same name. The hub does not know the camera's name itself, so it
    asks the camera's motionEye for it."""

    handler_cls = MovieDownloadHandler

    def setUp(self):
        super().setUp()
        self._cache = TemporaryDirectory()
        self._cache_patch = patch.object(
            MoviePlaybackHandler, 'tmpdir', self._cache.name
        )
        self._cache_patch.start()
        self.content = AsyncMock(return_value=CommonExternalResponse(result=b'data'))
        self.name = AsyncMock(return_value='Front Door')
        self._remote_patches = (
            patch('motioneye.remote.get_media_content', self.content),
            patch('motioneye.remote.get_camera_name', self.name),
        )
        for remote_patch in self._remote_patches:
            remote_patch.start()

    def tearDown(self):
        for remote_patch in self._remote_patches:
            remote_patch.stop()
        self._cache_patch.stop()
        self._cache.cleanup()
        super().tearDown()

    def test_a_movie_is_named_after_the_remote_camera(self):
        response = self.fetch_as_admin('/movie/1/download/2026-12-13/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=Front Door_2026-12-13_10-20-30.mp4;',
            response.headers['Content-Disposition'],
        )

    def test_a_picture_is_named_after_the_remote_camera(self):
        response = self.fetch_as_admin('/picture/1/download/2026-12-13/10-20-30.jpg')

        self.assertEqual(200, response.code)
        self.assertEqual(
            'attachment; filename=Front Door_2026-12-13_10-20-30.jpg;',
            response.headers['Content-Disposition'],
        )

    def test_without_the_name_the_camera_is_called_by_its_number(self):
        # the camera's motionEye cannot be asked, e.g. it is switched off while the
        # hub still has the movie in its cache
        self.name.return_value = ''
        for url, name in (
            (
                '/movie/1/download/2026-12-13/10-20-30.mp4',
                'Camera1_2026-12-13_10-20-30.mp4',
            ),
            (
                '/picture/1/download/2026-12-13/10-20-30.jpg',
                'Camera1_2026-12-13_10-20-30.jpg',
            ),
        ):
            with self.subTest(url=url):
                response = self.fetch_as_admin(url)

                self.assertEqual(
                    f'attachment; filename={name};',
                    response.headers['Content-Disposition'],
                )

    def test_a_cached_movie_is_named_without_fetching_it_again(self):
        for _ in range(2):
            response = self.fetch_as_admin('/movie/1/download/2026-12-13/10-20-30.mp4')

            self.assertEqual(
                'attachment; filename=Front Door_2026-12-13_10-20-30.mp4;',
                response.headers['Content-Disposition'],
            )

        self.content.assert_awaited_once()
        self.assertEqual(2, self.name.await_count)

    def test_playing_a_movie_does_not_ask_for_the_name(self):
        response = self.fetch_as_admin('/movie/1/playback/2026-12-13/10-20-30.mp4')

        self.assertEqual(200, response.code)
        self.assertNotIn('Content-Disposition', response.headers)
        self.name.assert_not_awaited()

    def test_a_name_from_the_camera_cannot_add_something_to_the_header(self):
        # the hub does not check what the other motionEye calls its camera
        self.name.return_value = "a.exe; filename*=UTF-8''b.exe; x="

        response = self.fetch_as_admin('/movie/1/download/2026-12-13/10-20-30.mp4')

        self.assertEqual(
            "attachment; filename=a.exe_ filename*=UTF-8''b.exe_ x=_2026-12-13_10-20-30.mp4;",
            response.headers['Content-Disposition'],
        )

    def test_another_hub_that_fetches_the_file_is_not_asked_for(self):
        # a hub above this one names the file itself, also when it only plays a movie
        secret = {'@client_secret': 'secret'}
        for url, name in (
            (
                '/movie/1/download/2026-12-13/10-20-30.mp4',
                'Camera1_2026-12-13_10-20-30.mp4',
            ),
            (
                '/picture/1/download/2026-12-13/10-20-30.jpg',
                'Camera1_2026-12-13_10-20-30.jpg',
            ),
        ):
            with (
                self.subTest(url=url),
                patch.object(config, 'get_main', return_value=secret),
            ):
                timestamp = str(int(time()))
                nonce = token_hex(16)
                response = self.fetch(
                    url,
                    headers={
                        'X-HMAC-Signature': generate_hmac_signature(
                            'secret', 'GET', url, timestamp, nonce
                        ),
                        'X-Timestamp': timestamp,
                        'X-Nonce': nonce,
                    },
                )

                self.assertEqual(200, response.code)
                self.assertEqual(
                    f'attachment; filename={name};',
                    response.headers['Content-Disposition'],
                )

        self.name.assert_not_awaited()

    def test_a_failed_picture_download_does_not_ask_for_the_name(self):
        self.content.return_value = CommonExternalResponse(error='no such file')

        response = self.fetch_as_admin('/picture/1/download/2026-12-13/10-20-30.jpg')

        self.assertIn(b'no such file', response.body)
        self.name.assert_not_awaited()
