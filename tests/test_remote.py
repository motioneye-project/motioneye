# Copyright (c) 2013 Calin Crisan
# This file is part of motionEye.
#
# motionEye is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Tests for the remote module functions."""

from __future__ import annotations

import inspect
import json
import ssl
import unittest
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, unquote, urlsplit

from tornado.httputil import HTTPHeaders, parse_request_start_line

from motioneye import remote
from motioneye.utils.authstate import generate_hmac_signature


class TestRemotePathTraversal(unittest.IsolatedAsyncioTestCase):
    """Tests verifying that path traversal elements are rejected in remote functions.

    Each remote function performs its path traversal check synchronously before
    any network I/O, so awaiting the coroutine raises immediately.
    """

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'mjpeg',
        '@host': '127.0.0.1',
        '@port': 8765,
        '@username': '',
        '@password': '',
        '@path': '',
        '@remote_camera_id': 1,
    }

    # Traversal inputs to test for filenames/paths and groups/prefixes.
    _FILENAME_TRAVERSALS: ClassVar[list[str]] = [
        '../etc/passwd',
        '../../etc/passwd',
        'subdir/../../../etc/passwd',
        '../secret.jpg',
    ]
    _GROUP_TRAVERSALS: ClassVar[list[str]] = [
        '..',
        '../group',
        'subdir/..',
        'subdir/../../other',
    ]
    _PREFIX_TRAVERSALS: ClassVar[list[str]] = [
        '..',
        '../prefix',
        'prefix/../..',
    ]

    def _assert_raises_path_traversal(self, exception):
        self.assertIn('Path traversal', str(exception))

    async def test_list_media_rejects_prefix_traversal(self):
        for prefix in self._PREFIX_TRAVERSALS:
            with self.subTest(prefix=prefix):
                with self.assertRaises(Exception) as ctx:
                    await remote.list_media(
                        self._LOCAL_CONFIG, 'picture', prefix=prefix
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_get_media_content_rejects_traversal(self):
        for filename in self._FILENAME_TRAVERSALS:
            with self.subTest(filename=filename):
                with self.assertRaises(Exception) as ctx:
                    await remote.get_media_content(
                        self._LOCAL_CONFIG, filename, 'picture'
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_make_zipped_content_rejects_group_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.make_zipped_content(
                        self._LOCAL_CONFIG, 'picture', group
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_get_zipped_content_rejects_group_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.get_zipped_content(
                        self._LOCAL_CONFIG, 'picture', 'key123', group
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_make_timelapse_movie_rejects_group_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.make_timelapse_movie(self._LOCAL_CONFIG, 2, 1, group)
                self._assert_raises_path_traversal(ctx.exception)

    async def test_check_timelapse_movie_rejects_group_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.check_timelapse_movie(self._LOCAL_CONFIG, group)
                self._assert_raises_path_traversal(ctx.exception)

    async def test_get_timelapse_movie_rejects_group_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.get_timelapse_movie(
                        self._LOCAL_CONFIG, 'key123', group
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_get_media_preview_rejects_traversal(self):
        for filename in self._FILENAME_TRAVERSALS:
            with self.subTest(filename=filename):
                with self.assertRaises(Exception) as ctx:
                    await remote.get_media_preview(
                        self._LOCAL_CONFIG, filename, 'picture', None, None
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_del_media_content_rejects_traversal(self):
        for filename in self._FILENAME_TRAVERSALS:
            with self.subTest(filename=filename):
                with self.assertRaises(Exception) as ctx:
                    await remote.del_media_content(
                        self._LOCAL_CONFIG, filename, 'picture'
                    )
                self._assert_raises_path_traversal(ctx.exception)

    async def test_del_media_group_rejects_traversal(self):
        for group in self._GROUP_TRAVERSALS:
            with self.subTest(group=group):
                with self.assertRaises(Exception) as ctx:
                    await remote.del_media_group(self._LOCAL_CONFIG, group, 'picture')
                self._assert_raises_path_traversal(ctx.exception)


def _http_answer(body, content_type='application/json'):
    return patch.object(
        remote,
        'AsyncHTTPClient',
        return_value=SimpleNamespace(
            fetch=AsyncMock(
                return_value=SimpleNamespace(
                    code=200,
                    body=body,
                    headers={'Content-Type': content_type},
                    error=None,
                )
            )
        ),
    )


class TestRemoteGetConfig(unittest.IsolatedAsyncioTestCase):
    """Tests for get_config() answers."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'motioneye',
        '@host': 'hub.example',
        '@port': 8765,
        '@remote_camera_id': 2,
    }

    @staticmethod
    def _answer(body):
        return SimpleNamespace(error=None, body=json.dumps(body).encode())

    async def test_error_payload_is_returned_as_error(self):
        # answer of a remote motionEye which cannot reach its own camera
        error = 'Failed to connect to cam.example:8765'
        body = {
            'error': error,
            'connection_failed': True,
            'connection_url': 'http://cam.example:8765',
        }
        with _http_answer(json.dumps(body).encode()):
            resp = await remote.get_config(self._LOCAL_CONFIG)

        self.assertIsNone(resp.remote_ui_config)
        self.assertEqual(error, resp.error)

    async def test_camera_config_is_returned_with_host_and_port(self):
        body = {'enabled': True, 'name': 'cam'}
        with patch.object(
            remote, '_send_request', AsyncMock(return_value=self._answer(body))
        ):
            resp = await remote.get_config(self._LOCAL_CONFIG)

        self.assertIsNone(resp.error)
        self.assertEqual(
            {'enabled': True, 'name': 'cam', 'host': 'hub.example', 'port': 8765},
            resp.remote_ui_config,
        )

    async def test_empty_error_is_not_an_error(self):
        body = {'enabled': True, 'error': None}
        with patch.object(
            remote, '_send_request', AsyncMock(return_value=self._answer(body))
        ):
            resp = await remote.get_config(self._LOCAL_CONFIG)

        self.assertIsNone(resp.error)
        self.assertTrue(resp.remote_ui_config['enabled'])

    async def test_set_streaming_password_is_left_out(self):
        # older remotes send it masked, an unset one is empty
        for sent, expected in (('*****', {}), ('', {'streaming_password': ''})):
            body = {'streaming_username': 'viewer', 'streaming_password': sent}
            with patch.object(
                remote, '_send_request', AsyncMock(return_value=self._answer(body))
            ):
                resp = await remote.get_config(self._LOCAL_CONFIG)

            expected.update(streaming_username='viewer', host='hub.example', port=8765)
            self.assertEqual(expected, resp.remote_ui_config)


class TestRemoteCameraName(unittest.IsolatedAsyncioTestCase):
    """A hub names downloaded files after the camera. It stores a remote camera's
    address but not its name, which comes with the camera's settings."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'motioneye',
        '@host': 'cam.example',
        '@port': 8765,
        '@remote_camera_id': 2,
    }

    def setUp(self):
        remote._camera_names.clear()

    @staticmethod
    def _answer(body):
        return SimpleNamespace(error=None, body=json.dumps(body).encode())

    @staticmethod
    def _no_answer(message='Connection refused'):
        return SimpleNamespace(code=599, error=Exception(message))

    async def _name(self, body, local_config=None):
        """The name, from a camera that answers its settings with this."""
        with patch.object(
            remote, '_send_request', AsyncMock(return_value=self._answer(body))
        ):
            return await remote.get_camera_name(local_config or self._LOCAL_CONFIG)

    async def test_the_name_is_the_one_of_the_remote_config(self):
        self.assertEqual('Front Door', await self._name({'name': 'Front Door'}))

    async def test_a_name_that_looks_like_nothing_is_still_a_name(self):
        self.assertEqual('0', await self._name({'name': 0}))

    async def test_there_is_none_without_an_answer_that_has_it(self):
        for body in ({'enabled': True}, {'name': None}):
            with self.subTest(body=body):
                remote._camera_names.clear()
                self.assertEqual('', await self._name(body))

    async def test_there_is_none_when_the_remote_cannot_be_asked(self):
        with (
            patch.object(
                remote, '_send_request', AsyncMock(return_value=self._no_answer())
            ),
            self.assertLogs(level='ERROR'),
        ):
            self.assertEqual('', await remote.get_camera_name(self._LOCAL_CONFIG))

    async def test_the_camera_is_asked_once_a_minute_at_most(self):
        # asking fetches all of the camera's settings, and a download can be many
        # requests, e.g. when it is resumed
        for body in ({'name': 'Front Door'}, {'enabled': True}):
            with self.subTest(body=body):
                remote._camera_names.clear()
                send = AsyncMock(return_value=self._answer(body))
                with (
                    patch.object(remote, '_send_request', send),
                    patch.object(remote, 'monotonic', return_value=1000.0) as now,
                ):
                    name = await remote.get_camera_name(self._LOCAL_CONFIG)
                    now.return_value = 1059.0
                    self.assertEqual(
                        name, await remote.get_camera_name(self._LOCAL_CONFIG)
                    )
                    send.assert_awaited_once()

                    now.return_value = 1060.0
                    await remote.get_camera_name(self._LOCAL_CONFIG)
                    self.assertEqual(2, send.await_count)

    async def test_the_last_known_name_is_kept_when_the_remote_cannot_be_asked(self):
        # a movie that the hub still has is then downloaded under the same name as before
        for message in ('Connection refused', ' '):
            with (
                self.subTest(message=message),
                patch.object(remote, 'monotonic', return_value=1000.0) as now,
            ):
                remote._camera_names.clear()
                self.assertEqual('Front Door', await self._name({'name': 'Front Door'}))

                now.return_value = 1060.0
                send = AsyncMock(return_value=self._no_answer(message))
                with (
                    patch.object(remote, '_send_request', send),
                    self.assertLogs(level='ERROR'),
                ):
                    self.assertEqual(
                        'Front Door', await remote.get_camera_name(self._LOCAL_CONFIG)
                    )
                    # the camera is left alone for a minute
                    now.return_value = 1119.0
                    self.assertEqual(
                        'Front Door', await remote.get_camera_name(self._LOCAL_CONFIG)
                    )
                    send.assert_awaited_once()

                # when the camera answers again, the name is the one it has then
                now.return_value = 1120.0
                self.assertEqual('Side Door', await self._name({'name': 'Side Door'}))

    async def test_the_name_is_learned_whenever_the_settings_are_fetched(self):
        # the hub fetches a camera's settings when its page is opened; a movie that
        # is then only played keeps its name when it is downloaded later, also when
        # the camera's motionEye has gone off in between
        with patch.object(remote, 'monotonic', return_value=1000.0) as now:
            with patch.object(
                remote,
                '_send_request',
                AsyncMock(return_value=self._answer({'name': 'Front Door'})),
            ):
                await remote.get_config(self._LOCAL_CONFIG)

            send = AsyncMock(return_value=self._no_answer())
            with patch.object(remote, '_send_request', send):
                # within a minute, the camera is not asked at all
                now.return_value = 1059.0
                self.assertEqual(
                    'Front Door', await remote.get_camera_name(self._LOCAL_CONFIG)
                )
                send.assert_not_awaited()

                # later it is asked, and when it does not answer, the name stays
                now.return_value = 1060.0
                with self.assertLogs(level='ERROR'):
                    self.assertEqual(
                        'Front Door', await remote.get_camera_name(self._LOCAL_CONFIG)
                    )
                send.assert_awaited_once()

    async def test_each_camera_has_its_own_name(self):
        # also two motionEyes on one host, on the ports that a URL may leave out
        cameras = {
            'Front Door': self._LOCAL_CONFIG,
            'Back Door': {**self._LOCAL_CONFIG, '@remote_camera_id': 3},
            'On port 80': {**self._LOCAL_CONFIG, '@port': 80},
            'On port 443': {**self._LOCAL_CONFIG, '@port': 443},
            'On https': {**self._LOCAL_CONFIG, '@port': 443, '@scheme': 'https'},
            'Under a path': {**self._LOCAL_CONFIG, '@path': '/cams'},
            'On another host': {**self._LOCAL_CONFIG, '@host': 'cam2.example'},
        }
        for name, local_config in cameras.items():
            self.assertEqual(name, await self._name({'name': name}, local_config))

        # none of them is asked again, and none got the name of another
        for name, local_config in cameras.items():
            with self.subTest(name=name):
                self.assertEqual(
                    name, await self._name({'name': 'asked'}, local_config)
                )

    async def test_an_answer_belongs_to_the_address_that_was_asked(self):
        # the "Edit credentials" dialog changes the address of a camera in place, and
        # an answer from the old address may arrive only after that
        local_config = dict(self._LOCAL_CONFIG)

        async def answer_late(request):
            local_config['@host'] = 'new.example'
            return self._answer({'name': 'Old Cam'})

        with patch.object(remote, '_send_request', answer_late):
            await remote.get_config(local_config)

        self.assertEqual('New Cam', await self._name({'name': 'New Cam'}, local_config))

    async def test_a_name_is_not_kept_longer_than_a_file_name_can_be(self):
        self.assertEqual(255, len(await self._name({'name': 'x' * 5000})))


class TestRemoteErrorAnswers(unittest.IsolatedAsyncioTestCase):
    """A remote motionEye answers some failures with 200 and an error in the body."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'motioneye',
        '@host': 'hub.example',
        '@port': 8765,
        '@remote_camera_id': 2,
    }

    async def test_failed_test_is_an_error(self):
        with _http_answer(json.dumps({'error': 'check SMTP port'}).encode()):
            resp = await remote.test(self._LOCAL_CONFIG, {'what': 'email'})

        self.assertEqual('check SMTP port', resp.error)

    async def test_failed_set_is_an_error(self):
        error = 'Failed to connect to cam.example:8765'
        with _http_answer(
            json.dumps({'reload': False, 'reboot': False, 'error': error}).encode(),
            content_type='application/json; charset=UTF-8',
        ):
            result = await remote.set_config(self._LOCAL_CONFIG, {'name': 'cam'})

        self.assertEqual(error, result)

    async def test_set_with_an_empty_error_succeeds(self):
        with _http_answer(
            json.dumps({'reload': False, 'reboot': False, 'error': None}).encode(),
            content_type='application/json; charset=UTF-8',
        ):
            result = await remote.set_config(self._LOCAL_CONFIG, {'name': 'cam'})

        self.assertIsNone(result)

    async def test_error_of_a_camera_further_away_is_kept_as_it_is(self):
        error = (
            'failed to get remote camera config for http://far.example:8765/config/1: '
            'request timed out'
        )
        with _http_answer(json.dumps({'error': error}).encode()):
            resp = await remote.get_config(self._LOCAL_CONFIG)

        self.assertEqual(error, resp.error)

    async def test_a_zip_that_was_not_made_is_an_error_with_its_reason(self):
        error = 'not enough free memory to zip these files'
        with _http_answer(json.dumps({'error': error}).encode()):
            resp = await remote.make_zipped_content(self._LOCAL_CONFIG, 'picture', 'g')

        self.assertEqual(error, resp.error)

    async def test_failed_list_is_an_error(self):
        with _http_answer(json.dumps({'error': 'motion is not running'}).encode()):
            resp = await remote.list_cameras(self._LOCAL_CONFIG)

        self.assertIsNone(resp.cameras)
        self.assertEqual('motion is not running', resp.error)

    async def test_other_answers_are_not_parsed(self):
        with _http_answer(b'\xff\xd8\xff\xe0', content_type='image/jpeg'):
            response = await remote._send_request(None)

        self.assertIsNone(response.error)


class TestRemoteVerifyCertificate(unittest.IsolatedAsyncioTestCase):
    """Requests to a remote motionEye verify its certificate unless the camera says not to."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'motioneye',
        '@scheme': 'https',
        '@host': 'hub.example',
        '@port': 8765,
        '@remote_secret': 'secret',
        '@remote_camera_id': 2,
    }

    # every function that talks to the remote, with the arguments it needs
    _CALLS: ClassVar[dict[str, tuple]] = {
        'list_cameras': (),
        'get_config': (),
        'get_camera_name': (),
        'set_config': ({'name': 'cam'},),
        'test': ({'what': 'email'},),
        'get_current_picture': (None, None),
        'list_media': ('picture',),
        'get_media_content': ('a.jpg', 'picture'),
        'make_zipped_content': ('picture', 'group'),
        'get_zipped_content': ('picture', 'key123', 'group'),
        'make_timelapse_movie': (2, 1, 'group'),
        'check_timelapse_movie': ('group',),
        'get_timelapse_movie': ('key123', 'group'),
        'get_media_preview': ('a.jpg', 'picture'),
        'del_media_content': ('a.jpg', 'picture'),
        'del_media_group': ('group', 'picture'),
        'exec_action': ('snapshot',),
        'get_authorize_url': ('gdrive',),
    }

    @staticmethod
    def _answer():
        # an answer each of the functions can take
        return SimpleNamespace(
            error=None,
            code=200,
            body=b'{"cameras": [], "key": "k"}',
            headers=HTTPHeaders({'Content-Type': 'application/json'}),
        )

    async def _assert_every_request_verifies(self, local_config, expected):
        send = AsyncMock(return_value=self._answer())
        fetch = AsyncMock(return_value=self._answer())
        with (
            patch.object(remote, '_send_request', send),
            patch.object(
                remote, 'AsyncHTTPClient', return_value=SimpleNamespace(fetch=fetch)
            ),
        ):
            for name, args in self._CALLS.items():
                with self.subTest(function=name):
                    send.reset_mock()
                    fetch.reset_mock()
                    # a camera's name is remembered; forgotten, it is asked for
                    remote._camera_names.clear()
                    await getattr(remote, name)(local_config, *args)

                    request = (send.call_args or fetch.call_args).args[0]
                    self.assertIs(expected, request.validate_cert)

    def test_every_function_of_the_module_is_covered(self):
        functions = {
            name
            for name, value in vars(remote).items()
            if inspect.iscoroutinefunction(value) and not name.startswith('_')
        }

        self.assertEqual(functions, set(self._CALLS))

    async def test_the_certificate_is_verified_by_default(self):
        await self._assert_every_request_verifies(self._LOCAL_CONFIG, True)

    async def test_the_certificate_is_verified_when_the_camera_says_so(self):
        local_config = dict(self._LOCAL_CONFIG, **{'@remote_verify': True})

        await self._assert_every_request_verifies(local_config, True)

    async def test_the_certificate_check_can_be_turned_off_per_camera(self):
        local_config = dict(self._LOCAL_CONFIG, **{'@remote_verify': False})

        await self._assert_every_request_verifies(local_config, False)

    async def test_the_add_camera_dialog_can_turn_the_check_off(self):
        # camera discovery sends the dialog's fields without the '@', as booleans
        # from the JSON body or as strings from the deprecated query string
        for value, expected in ((False, False), ('false', False), ('true', True)):
            with self.subTest(remote_verify=value):
                details = {
                    'scheme': 'https',
                    'host': 'hub.example',
                    'port': 8765,
                    'remote_verify': value,
                }
                send = AsyncMock(return_value=self._answer())
                with patch.object(remote, '_send_request', send):
                    await remote.list_cameras(details)

                self.assertIs(expected, send.call_args.args[0].validate_cert)

    def test_the_flag_is_read_the_way_the_dialogs_send_it(self):
        for value, expected in (
            (None, True),
            (True, True),
            (False, False),
            ('true', True),
            ('on', True),
            ('1', True),
            ('false', False),
            ('off', False),
            ('0', False),
            ('no', False),
            ('', True),
            ('maybe', True),
            (' False ', False),
        ):
            with self.subTest(remote_verify=value):
                self.assertIs(expected, remote._verify_flag({'remote_verify': value}))

        self.assertIs(True, remote._verify_flag({}))
        stored = {'@remote_verify': False, 'remote_verify': True}
        self.assertIs(False, remote._verify_flag(stored))

    async def test_a_certificate_failure_is_shown_verbatim(self):
        failure = ssl.SSLCertVerificationError(
            1,
            '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: '
            'self-signed certificate',
        )
        client = SimpleNamespace(fetch=AsyncMock(side_effect=failure))
        failing_client = patch.object(remote, 'AsyncHTTPClient', return_value=client)
        with failing_client, self.assertLogs(level='ERROR'):
            resp = await remote.get_config(self._LOCAL_CONFIG)

        self.assertIsNone(resp.remote_ui_config)
        self.assertIn('CERTIFICATE_VERIFY_FAILED', resp.error)
        self.assertIn('self-signed certificate', resp.error)


class TestRemoteAuthorizeUrl(unittest.IsolatedAsyncioTestCase):
    """The remote redeems the upload service key, with the PKCE verifier it kept
    when creating the link, so the link has to come from the remote (#2516)."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@host': '192.168.1.20',
        '@port': 8765,
        '@path': '',
        '@remote_camera_id': 3,
    }

    def _answer(self, code, body):
        headers = HTTPHeaders({'Content-Type': 'application/json'})
        answer = SimpleNamespace(code=code, headers=headers, body=body, error=None)
        fetch = AsyncMock(return_value=answer)
        return fetch, patch.object(
            remote, 'AsyncHTTPClient', return_value=SimpleNamespace(fetch=fetch)
        )

    async def test_returns_the_link_the_remote_sends(self):
        fetch, client = self._answer(200, b'{"url": "https://accounts.google.com/x"}')
        with client:
            url = await remote.get_authorize_url(self._LOCAL_CONFIG, 'gdrive')

        self.assertEqual('https://accounts.google.com/x', url)
        request = fetch.call_args[0][0]
        self.assertEqual(
            'http://192.168.1.20:8765/config/3/authorize/?service=gdrive', request.url
        )
        self.assertFalse(request.follow_redirects)

    async def test_no_url_without_one_in_the_answer(self):
        for code, body in (
            (400, b'{"error": "no authorization url for upload service gdrive"}'),
            (200, b'{}'),
            (302, b''),  # a 0.45.0b1 remote redirects instead
        ):
            with self.subTest(code=code):
                _fetch, client = self._answer(code, body)
                with client, self.assertLogs(level='ERROR'):
                    url = await remote.get_authorize_url(self._LOCAL_CONFIG, 'gdrive')

                self.assertIsNone(url)


class TestRemoteNamesInTheUrl(unittest.IsolatedAsyncioTestCase):
    """A hub asks a camera's motionEye for a file by putting the file's name into the
    URL. The name has to be encoded for that (a space becomes %20), or the camera's
    motionEye refuses the request and the file cannot be opened through the hub."""

    _LOCAL_CONFIG: ClassVar[dict[str, str | int]] = {
        '@proto': 'motioneye',
        '@host': 'cam.example',
        '@port': 8765,
        '@remote_secret': 'secret',
        '@remote_camera_id': 2,
    }

    # awkward on purpose: a space, as the file name setting
    # "%Y-%m-%d/%Y-%m-%d %H-%M-%S" gives it, other characters that have to be encoded
    # (# % é ?) and some that must stay as they are (( ) +)
    _FILE = '2026-12-13/2026-12-13 10-20-30 (1)+#%é?.mp4'
    _GROUP = 'Front Door+1/2026-12-13#?'

    # every function that puts a file or folder name into the URL: its arguments,
    # and the path that the camera's motionEye must end up with
    _CALLS: ClassVar[dict[str, tuple]] = {
        'get_media_content': ((_FILE, 'movie'), f'/movie/2/download/{_FILE}'),
        'get_media_preview': ((_FILE, 'movie'), f'/movie/2/preview/{_FILE}'),
        'del_media_content': ((_FILE, 'movie'), f'/movie/2/delete/{_FILE}'),
        'make_zipped_content': (('picture', _GROUP), f'/picture/2/zipped/{_GROUP}/'),
        'get_zipped_content': (
            ('picture', 'key 1#', _GROUP),
            f'/picture/2/zipped/{_GROUP}/',
        ),
        'make_timelapse_movie': ((2, 1, _GROUP), f'/picture/2/timelapse/{_GROUP}/'),
        'check_timelapse_movie': ((_GROUP,), f'/picture/2/timelapse/{_GROUP}/'),
        'get_timelapse_movie': (
            ('key 1#', _GROUP),
            f'/picture/2/timelapse/{_GROUP}/',
        ),
        'del_media_group': ((_GROUP, 'picture'), f'/picture/2/delete_all/{_GROUP}/'),
    }

    async def _request(self, name, *args):
        answer = SimpleNamespace(
            error=None,
            code=200,
            body=b'{"key": "k"}',
            headers=HTTPHeaders({'Content-Type': 'application/json'}),
        )
        send = AsyncMock(return_value=answer)
        with patch.object(remote, '_send_request', send):
            await getattr(remote, name)(self._LOCAL_CONFIG, *args)

        return send.call_args.args[0]

    def test_every_function_with_a_name_in_its_path_is_covered(self):
        # found by their parameter names: a new function with a "filename" or "group"
        # has to be added to the table above
        with_a_name = {
            name
            for name, value in vars(remote).items()
            if inspect.iscoroutinefunction(value)
            and {'filename', 'group'} & set(inspect.signature(value).parameters)
        }

        self.assertEqual(with_a_name, set(self._CALLS))

    async def test_the_remote_sees_the_name_as_it_is(self):
        for name, (args, path) in self._CALLS.items():
            with self.subTest(function=name):
                request = await self._request(name, *args)
                sent = urlsplit(request.url)
                uri = sent.path + ('?' + sent.query if sent.query else '')

                # the camera's web server (Tornado) must accept the request at all:
                # it refuses one with a space in the path
                line = parse_request_start_line(f'{request.method} {uri} HTTP/1.1')
                self.assertEqual(uri, line.path)
                self.assertEqual('', sent.fragment)
                # and after decoding, it must see the very name that was asked for
                self.assertEqual(path, unquote(sent.path))
                if 'key 1#' in args:
                    self.assertEqual({'key': ['key 1#']}, parse_qs(sent.query))

    async def test_the_signature_is_for_the_url_that_is_sent(self):
        for name, (args, _path) in self._CALLS.items():
            with self.subTest(function=name):
                request = await self._request(name, *args)
                sent = urlsplit(request.url)

                self.assertEqual(
                    generate_hmac_signature(
                        'secret',
                        request.method,
                        sent.path + ('?' + sent.query if sent.query else ''),
                        request.headers['X-Timestamp'],
                        request.headers['X-Nonce'],
                        request.body,
                    ),
                    request.headers['X-HMAC-Signature'],
                )

    async def test_a_name_that_needs_no_encoding_is_sent_as_before(self):
        # only what has to be encoded is encoded. If "(" were sent as %28, a proxy
        # between hub and camera could turn it back, and the request's signature,
        # which covers the exact URL, would no longer match
        file = "2026-12-13/10-20-30_(1)+a,b;c=d&e@f!g$h*i:j'k.mp4"
        request = await self._request('get_media_content', file, 'movie')

        self.assertEqual(
            f'http://cam.example:8765/movie/2/download/{file}', request.url
        )

    async def test_media_without_a_group_has_an_empty_one(self):
        request = await self._request('del_media_group', '', 'picture')

        self.assertEqual('http://cam.example:8765/picture/2/delete_all/', request.url)


class TestPrettyCameraUrl(unittest.TestCase):
    def test_only_the_default_port_of_the_scheme_is_left_out(self):
        for scheme, port, url in (
            ('http', '80', 'http://nas/config/1'),
            ('https', '443', 'https://nas/config/1'),
            ('HTTPS', '443', 'HTTPS://nas/config/1'),
            ('http', '443', 'http://nas:443/config/1'),
            ('https', '80', 'https://nas:80/config/1'),
            ('http', '8765', 'http://nas:8765/config/1'),
            ('http', '', 'http://nas/config/1'),
        ):
            with self.subTest(scheme=scheme, port=port):
                local_config = {
                    '@scheme': scheme,
                    '@host': 'nas',
                    '@port': port,
                    '@path': '/',
                    '@remote_camera_id': 1,
                }

                self.assertEqual(url, remote.pretty_camera_url(local_config))

    def test_the_url_keeps_the_port_the_hub_uses(self):
        # the Edit credentials dialog sends this URL back, and the camera's
        # address is then read from it
        for scheme, port in (('http', '443'), ('https', '80'), ('https', '8443')):
            with self.subTest(scheme=scheme, port=port):
                local_config = {'@scheme': scheme, '@host': 'nas', '@port': port}
                url = remote.pretty_camera_url(local_config, camera=False)

                self.assertEqual(int(port), urlsplit(url).port)


if __name__ == '__main__':
    unittest.main()
