from json import dumps, loads
from unittest.mock import patch

from motioneye.handlers.config import ConfigHandler
from tests.test_handlers import HandlerTestCase

_NETCAM = {
    'proto': 'netcam',
    'scheme': 'rtsp',
    'host': 'cam.example',
    'port': '',
    'path': '/stream',
    'username': '',
}


class AddCameraFieldsTest(HandlerTestCase):
    """Adding a camera without a field it needs answers with an error naming
    the field, as other refused details do; it gave 500."""

    handler_cls = ConfigHandler

    def _add(self, body):
        with patch('motioneye.config.set_camera') as set_camera:
            response = self.fetch(
                '/config/add/',
                method='POST',
                body=dumps(body),
                headers={
                    'Cookie': self.make_session_cookie('admin'),
                    'Content-Type': 'application/json',
                },
            )
        return response, set_camera

    def assert_refused(self, body, error):
        response, set_camera = self._add(body)

        self.assertEqual(200, response.code)
        self.assertEqual({'error': error}, loads(response.body))
        set_camera.assert_not_called()

    def test_without_a_proto(self):
        self.assert_refused({}, 'missing proto')

    def test_a_local_camera_without_a_path(self):
        for proto in ('v4l2', 'mmal'):
            with self.subTest(proto=proto):
                self.assert_refused({'proto': proto}, 'missing path')

    def test_a_network_camera_without_its_address(self):
        for proto in ('mjpeg', 'motioneye'):
            with self.subTest(proto=proto):
                self.assert_refused(
                    {'proto': proto, 'path': '/'}, 'missing scheme, host, port'
                )

        self.assert_refused(
            {'proto': 'netcam', 'path': '/'}, 'missing scheme, host, port, username'
        )

    def test_a_netcam_without_a_username(self):
        details = dict(_NETCAM)
        del details['username']

        self.assert_refused(details, 'missing username')

    def test_a_netcam_with_a_username_but_no_password(self):
        self.assert_refused(dict(_NETCAM, username='user'), 'missing password')

    def test_a_netcam_with_all_fields_is_added(self):
        with (
            patch('motioneye.config.get_camera_ids', return_value=[]),
            # the round trip through the UI settings needs a whole setup
            patch('motioneye.config.motion_camera_dict_to_ui', return_value={}),
            patch(
                'motioneye.config.motion_camera_ui_to_dict',
                side_effect=lambda ui, old: old,
            ),
            patch('motioneye.config.motion_resolution_support', return_value=False),
            patch('motioneye.motionctl.stop'),
            patch('motioneye.motionctl.start'),
            patch('motioneye.mediafiles.forget_cameras'),
        ):
            response, set_camera = self._add(dict(_NETCAM))

        self.assertEqual(200, response.code)
        self.assertNotIn('error', loads(response.body))
        set_camera.assert_called_once()
        self.assertEqual(
            'rtsp://cam.example/stream', set_camera.call_args.args[1]['netcam_url']
        )
