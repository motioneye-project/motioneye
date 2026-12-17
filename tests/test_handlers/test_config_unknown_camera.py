from json import dumps, loads
from unittest.mock import patch

import tornado.testing

from motioneye.handlers.config import ConfigHandler
from tests.test_handlers import HandlerTestCase


class UnknownCameraTest(HandlerTestCase):
    """Removing or testing a camera that does not exist answers 404, as getting
    or setting it does; both gave 500."""

    handler_cls = ConfigHandler

    def _post(self, path, body):
        return self.fetch(
            path,
            method='POST',
            body=dumps(body),
            headers={
                'Cookie': self.make_session_cookie('admin'),
                'Content-Type': 'application/json',
            },
        )

    def test_removing_an_unknown_camera(self):
        with (
            patch('motioneye.config.rem_camera') as rem_camera,
            patch('motioneye.motionctl.stop'),
            patch('motioneye.motionctl.start') as start,
        ):
            response = self._post('/config/2/rem/', {})

        self.assertEqual(404, response.code)
        self.assertEqual({'error': 'no such camera'}, loads(response.body))
        rem_camera.assert_not_called()
        start.assert_not_called()

    def test_testing_an_unknown_camera(self):
        with patch('motioneye.sendmail.send_mail') as send_mail:
            response = self._post('/config/2/test/', {'what': 'email'})

        self.assertEqual(404, response.code)
        self.assertEqual({'error': 'no such camera'}, loads(response.body))
        send_mail.assert_not_called()

    def test_a_known_camera_is_still_removed(self):
        with (
            patch('motioneye.config.rem_camera') as rem_camera,
            patch('motioneye.motionctl.stop'),
            patch('motioneye.motionctl.start'),
        ):
            response = self._post('/config/1/rem/', {})

        self.assertEqual(200, response.code)
        rem_camera.assert_called_once_with(1)


if __name__ == '__main__':
    tornado.testing.main()
