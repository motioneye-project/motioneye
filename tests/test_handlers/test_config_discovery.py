from json import dumps, loads
from unittest.mock import AsyncMock, patch

import tornado.testing

from motioneye.utils import GetCamerasResponse
from tests.test_handlers import HandlerTestCase

NAVIGATION = 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
DISCOVERY = '/config/list/?proto=netcam&scheme=http&host=127.0.0.1&port=80&path=/'


class DiscoveryTest(HandlerTestCase):
    """Discovery connects to the address it is given, so with the SameSite=Lax
    session cookie a link from another site must not start it."""

    def _discover(self, accept):
        with patch(
            'motioneye.handlers.config.test_mjpeg_url',
            new=AsyncMock(return_value=GetCamerasResponse([], None)),
        ) as probe:
            response = self.fetch(
                DISCOVERY,
                headers={'Accept': accept, 'Cookie': self.make_session_cookie('admin')},
            )
        return response, probe

    def test_navigation_does_not_connect(self):
        response, probe = self._discover(NAVIGATION)
        self.assertEqual(403, response.code)
        probe.assert_not_called()

    def test_script_request_still_connects(self):
        response, probe = self._discover('*/*')
        self.assertEqual(200, response.code)
        self.assertEqual({'cameras': []}, loads(response.body))
        probe.assert_awaited_once()


class DiscoveryVerifyTest(HandlerTestCase):
    """The certificate choice of the Add Camera dialog reaches the camera test as
    it was sent, for a network camera and a simple MJPEG camera, and only the
    admin can run that test. The handler does all of this already; the choice
    relies on it."""

    def _discover(self, body, content_type, user='admin'):
        headers = {'Content-Type': content_type}
        if user is not None:  # None: a request without a session
            headers['Cookie'] = self.make_session_cookie(user)

        with patch(
            'motioneye.handlers.config.test_mjpeg_url',
            new=AsyncMock(return_value=GetCamerasResponse([], None)),
        ) as probe:
            response = self.fetch(
                '/config/list/', method='POST', body=body, headers=headers
            )
        return response, probe

    def test_the_page_sends_it_as_json(self):
        for proto in ('netcam', 'mjpeg'):
            for verify in (False, True):
                camera = {'proto': proto, 'scheme': 'https', 'host': 'cam.example'}
                camera['verify'] = verify
                with self.subTest(proto=proto, verify=verify):
                    response, probe = self._discover(dumps(camera), 'application/json')
                    self.assertEqual(200, response.code)
                    self.assertIs(verify, probe.await_args.args[0]['verify'])

    def test_a_form_sends_it_as_text(self):
        body = 'proto=netcam&scheme=https&host=cam.example&verify=false'
        response, probe = self._discover(body, 'application/x-www-form-urlencoded')
        self.assertEqual(200, response.code)
        self.assertEqual('false', probe.await_args.args[0]['verify'])

    def test_without_it_nothing_is_added(self):
        camera = {'proto': 'netcam', 'scheme': 'https', 'host': 'cam.example'}
        response, probe = self._discover(dumps(camera), 'application/json')
        self.assertEqual(200, response.code)
        self.assertNotIn('verify', probe.await_args.args[0])

    def test_only_the_admin_can_run_the_test(self):
        camera = {'proto': 'netcam', 'scheme': 'https', 'host': 'cam.example'}
        camera['verify'] = False
        for user in ('normal', None):
            with self.subTest(user=user):
                response, probe = self._discover(
                    dumps(camera), 'application/json', user
                )
                self.assertEqual(403, response.code)
                probe.assert_not_called()


if __name__ == '__main__':
    tornado.testing.main()
