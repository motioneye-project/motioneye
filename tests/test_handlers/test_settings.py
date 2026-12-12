import importlib.util
import json
import logging
import os
import re
import unittest
from unittest.mock import patch

from motioneye import settings
from motioneye.handlers import settings as settings_handler
from motioneye.handlers.settings import SettingsHandler
from tests.test_handlers import HandlerTestCase

_SAMPLE = os.path.join(
    os.path.dirname(settings.__file__), 'extra', 'motioneye.conf.sample'
)


class SettingsHandlerTest(HandlerTestCase):
    handler_cls = SettingsHandler

    def fetch_settings(self, user: str):
        return self.fetch(
            '/settings/', headers={'Cookie': self.make_session_cookie(user)}
        )

    def test_the_normal_user_is_refused(self):
        response = self.fetch_settings('normal')

        self.assertEqual(403, response.code)
        self.assertNotIn(b'enable_reboot', response.body)

    def test_the_admin_reads_whether_the_power_buttons_are_offered(self):
        # what #1290 asks for, for a client app
        for enabled in (False, True):
            with (
                self.subTest(enable_reboot=enabled),
                patch.object(settings, 'ENABLE_REBOOT', enabled),
            ):
                response = self.fetch_settings('admin')

                self.assertEqual(200, response.code)
                self.assertIs(enabled, json.loads(response.body)['enable_reboot'])

    def test_every_option_is_shown_by_its_name_in_motioneye_conf(self):
        body = json.loads(self.fetch_settings('admin').body)

        self.assertEqual(list(settings_handler.OPTIONS), list(body))
        self.assertEqual(settings.PORT, body['port'])
        self.assertEqual(settings.ADD_REMOVE_CAMERAS, body['add_remove_cameras'])

    def test_a_switch_set_as_a_number_is_shown_as_true_or_false(self):
        # "enable_reboot 1" in motioneye.conf reaches the settings as 1
        for value, shown in ((1, True), (0, False)):
            with (
                self.subTest(value=value),
                patch.object(settings, 'ENABLE_REBOOT', value),
            ):
                body = json.loads(self.fetch_settings('admin').body)

                self.assertIs(shown, body['enable_reboot'])

    def test_the_motion_control_login_is_masked(self):
        for value, shown in (('admin:s3cret', '*****'), ('', '')):
            with (
                self.subTest(value=value),
                patch.object(settings, 'MOTION_CONTROL_AUTHENTICATION', value),
            ):
                response = self.fetch_settings('admin')

                self.assertEqual(
                    shown, json.loads(response.body)['motion_control_authentication']
                )
                self.assertNotIn(b's3cret', response.body)

    def test_the_log_level_is_shown_by_its_name(self):
        for level, shown in ((logging.DEBUG, 'debug'), (100, 'quiet'), (15, 15)):
            with (
                self.subTest(level=level),
                patch.object(settings, 'LOG_LEVEL', level),
            ):
                body = json.loads(self.fetch_settings('admin').body)

                self.assertEqual(shown, body['log_level'])


class SettingsOptionsTest(unittest.TestCase):
    def test_every_option_of_the_sample_config_is_listed(self):
        # a new option has to be listed, after deciding whether it is a secret
        with open(_SAMPLE) as f:
            names = set(re.findall(r'^#?([a-z0-9_]+)(?: |$)', f.read(), re.MULTILINE))

        self.assertEqual(set(), names - set(settings_handler.OPTIONS))

    def test_the_switches_are_the_options_that_default_to_a_boolean(self):
        # the defaults, from a fresh copy of the module that no config has touched
        spec = importlib.util.spec_from_file_location('_defaults', settings.__file__)
        defaults = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(defaults)

        self.assertEqual(
            {
                name
                for name in settings_handler.OPTIONS
                if isinstance(getattr(defaults, name.upper()), bool)
            },
            settings_handler.SWITCHES,
        )

    def test_every_listed_option_is_a_setting(self):
        for name in settings_handler.OPTIONS:
            with self.subTest(name=name):
                self.assertTrue(hasattr(settings, name.upper()))


if __name__ == '__main__':
    unittest.main()
