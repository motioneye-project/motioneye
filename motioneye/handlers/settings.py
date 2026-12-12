from __future__ import annotations

import logging

from motioneye import settings
from motioneye.handlers.base import BaseHandler

__all__ = ('SettingsHandler',)

# the options of motioneye.conf, listed one by one so that a setting added later
# is not shown before it is decided whether it holds a secret
OPTIONS = (
    'conf_path',
    'run_path',
    'log_path',
    'media_path',
    'log_level',
    'log_to_file',
    'listen',
    'port',
    'trusted_proxies',
    'motion_binary',
    'libcamera_v4l2',
    'motion_control_localhost',
    'motion_control_port',
    'motion_control_authentication',
    'motion_check_interval',
    'motion_restart_on_errors',
    'mount_check_interval',
    'cleanup_interval',
    'remote_request_timeout',
    'mjpg_client_timeout',
    'mjpg_client_idle_timeout',
    'smb_shares',
    'smb_mount_root',
    'enable_reboot',
    'smtp_timeout',
    'list_media_timeout',
    'list_media_timeout_email',
    'list_media_timeout_telegram',
    'list_media_max_parallel',
    'zip_timeout',
    'timelapse_timeout',
    'add_remove_cameras',
    'password_hook',
    'server_name',
    'normal_session_expiry_hours',
)

# shown only as whether they are set
SECRETS = frozenset({'motion_control_authentication'})

MASK = '*****'

# on/off options: meyectl keeps a value such as "1" as a number, so it is shown
# as true or false here, as the API describes them
SWITCHES = frozenset(
    {
        'log_to_file',
        'motion_control_localhost',
        'motion_restart_on_errors',
        'smb_shares',
        'enable_reboot',
        'add_remove_cameras',
    }
)

# the names meyectl takes for log_level, besides a number
_LOG_LEVELS = {
    logging.DEBUG: 'debug',
    logging.INFO: 'info',
    logging.WARNING: 'warning',
    logging.ERROR: 'error',
    logging.CRITICAL: 'critical',
    100: 'quiet',
}


def current_settings() -> dict:
    result = {}
    for name in OPTIONS:
        value = getattr(settings, name.upper())
        if name in SECRETS:
            value = MASK if value else ''

        elif name in SWITCHES:
            value = bool(value)

        elif name == 'log_level':
            value = _LOG_LEVELS.get(value, value)

        result[name] = value

    return result


class SettingsHandler(BaseHandler):
    @BaseHandler.auth(admin=True)
    def get(self) -> None:
        self.finish_json(current_settings())
