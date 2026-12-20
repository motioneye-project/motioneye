from json import dumps, loads
from unittest.mock import patch

from motioneye.handlers.config import ConfigHandler
from tests.test_handlers import HandlerTestCase

_EMAIL = {
    'smtp_server': 'smtp.example',
    'smtp_port': '25',
    'smtp_account': '',
    'smtp_password': '',
    'smtp_tls': False,
    'from': 'cam@example.com',
    'addresses': 'me@example.com',
}
_SHARE = {
    'server': 'nas',
    'share': 'cams',
    'smb_ver': '3.0',
    'username': '',
    'password': '',
    'root_directory': '',
}


class TestFieldsTest(HandlerTestCase):
    """Testing a setting without a field the test reads answers with an error
    naming the field: upload services and network shares gave 500, email and
    Telegram the bare key name."""

    handler_cls = ConfigHandler

    def _test(self, what, body):
        return self.fetch(
            f'/config/1/test/?what={what}',
            method='POST',
            body=dumps(body),
            headers={
                'Cookie': self.make_session_cookie('admin'),
                'Content-Type': 'application/json',
            },
        )

    def assert_refused(self, what, body, error):
        response = self._test(what, body)

        self.assertEqual(200, response.code)
        self.assertEqual({'error': error}, loads(response.body))

    def test_an_upload_service_without_its_name(self):
        with patch('motioneye.uploadservices.test_access') as test_access:
            self.assert_refused('upload_service', {}, 'missing service')
        test_access.assert_not_called()

    def test_a_network_share_without_its_server(self):
        with patch('motioneye.controls.smbctl.test_share') as test_share:
            self.assert_refused(
                'network_share',
                {'share': 'cams'},
                'missing server, smb_ver, username, password, root_directory',
            )
        test_share.assert_not_called()

    def test_an_email_without_its_server(self):
        body = dict(_EMAIL)
        del body['smtp_server']
        with patch('motioneye.sendmail.send_mail') as send_mail:
            self.assert_refused('email', body, 'missing smtp_server')
        send_mail.assert_not_called()

    def test_telegram_without_a_chat(self):
        with patch('motioneye.sendtelegram.send_message') as send_message:
            self.assert_refused('telegram', {'api': 'key'}, 'missing chatid')
        send_message.assert_not_called()

    def test_complete_settings_are_still_tested(self):
        with patch('motioneye.sendmail.send_mail') as send_mail:
            response = self._test('email', _EMAIL)
        self.assertEqual({}, loads(response.body))
        send_mail.assert_called_once()

        with patch('motioneye.controls.smbctl.test_share') as test_share:
            response = self._test('network_share', _SHARE)
        self.assertEqual({}, loads(response.body))
        test_share.assert_called_once()
