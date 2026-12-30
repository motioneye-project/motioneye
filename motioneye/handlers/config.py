# Copyright (c) 2020 Vlsarro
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

import asyncio
import json
import logging
import ssl
from datetime import datetime
from socket import gethostname
from urllib.parse import urlparse

from tornado.web import HTTPError

from motioneye import (
    config,
    mediafiles,
    meyectl,
    migration,
    motionctl,
    remote,
    settings,
    template,
    uploadservices,
    utils,
)
from motioneye.controls import mmalctl, smbctl, v4l2ctl
from motioneye.handlers.base import BaseHandler
from motioneye.utils.mjpeg import test_mjpeg_url
from motioneye.utils.rtmp import test_rtmp_url
from motioneye.utils.rtsp import test_rtsp_url

__all__ = ('ConfigHandler',)

# the settings that each test of a local camera reads, without a default
_TEST_FIELDS = {
    'upload_service': ['service'],
    'email': [
        'smtp_server',
        'smtp_port',
        'smtp_account',
        'smtp_password',
        'from',
        'addresses',
    ],
    'telegram': ['api', 'chatid'],
    'network_share': [
        'server',
        'share',
        'smb_ver',
        'username',
        'password',
        'root_directory',
    ],
}


class ConfigHandler(BaseHandler):
    # fields visible to the normal/surveillance user
    # the handler and the service of the upload service test waiting for its result
    _upload_service_test_info: 'tuple[ConfigHandler, str] | None' = None

    _NON_ADMIN_CAMERA_FIELDS = frozenset(
        {
            'id',
            'name',
            'enabled',
            'proto',
            'actions',
            'streaming_framerate',
            'streaming_server_resize',
            'url',  # only for simple mjpeg cameras
        }
    )

    def _sanitize_camera_on_usertype(self, camera: dict) -> dict:
        if self.current_user in ['admin', 'peer']:
            return camera

        return {
            key: value
            for key, value in camera.items()
            if key in self._NON_ADMIN_CAMERA_FIELDS
        }

    async def get(self, camera_id=None, op=None) -> None:
        config.invalidate_monitor_commands()

        if camera_id is not None:
            camera_id = int(camera_id)

        if op == 'get':
            await self.get_config(camera_id)
            return

        if op == 'list':
            await self.list()
            return

        if op == 'backup':
            self.backup()
            return

        if op == 'authorize':
            await self.authorize(camera_id)
            return

        raise HTTPError(400, 'unknown operation')

    async def post(self, camera_id=None, op=None) -> None:
        if camera_id is not None:
            camera_id = int(camera_id)

        if op == 'set':
            await self.set_config(camera_id)
            return

        if op == 'add':
            await self.add_camera()
            return

        if op == 'rem':
            self.rem_camera(camera_id)
            return

        if op == 'restore':
            self.restore()
            return

        if op == 'list':
            await self.list()
            return

        if op == 'credentials':
            await self.set_credentials(camera_id)
            return

        if op == 'test':
            await self.test(camera_id)
            return

        raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth(admin=True)
    async def set_credentials(self, camera_id) -> None:
        if camera_id not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        try:
            data = json.loads(self.request.body)
        except Exception as e:
            logging.error(f'could not decode json: {e}')
            raise HTTPError(400, 'invalid json body')

        url = data.get('url')
        if not url:
            raise HTTPError(400, 'url is required')

        local_config = config.get_camera(camera_id)

        if utils.is_remote_camera(local_config):
            parsed = urlparse(url)
            local_config['@scheme'] = parsed.scheme or 'http'
            local_config['@host'] = parsed.hostname or ''
            local_config['@port'] = str(parsed.port) if parsed.port is not None else ''
            local_config['@path'] = parsed.path or '/'
            if data.get('remote_secret'):
                local_config['@remote_secret'] = data['remote_secret']
            if data.get('remote_verify') is not None:
                local_config['@remote_verify'] = utils.verify_setting(
                    data['remote_verify']
                )
            config.set_camera(camera_id, local_config)
            self.finish_json()
            return

        if utils.is_simple_mjpeg_camera(local_config):
            local_config['@url'] = url
            config.set_camera(camera_id, local_config)
            self.finish_json()
            return

        if utils.is_net_camera(local_config):
            local_config['netcam_url'] = url

            username = data.get('username') or ''
            password = data.get('password') or ''
            if 'username' in data or 'password' in data:
                local_config['netcam_userpass'] = config.make_netcam_userpass(
                    url, username, password, camera_id
                )

            config.set_camera(camera_id, local_config)
            motionctl.stop()
            motionctl.start()
            self.finish_json()
            return

        raise HTTPError(400, 'unsupported camera type for credential update')

    @BaseHandler.auth(admin=True)
    @BaseHandler.peer_allowed()
    async def get_config(self, camera_id) -> None:
        if camera_id:
            logging.debug(f'getting config for camera {camera_id}')

            if camera_id not in config.get_camera_ids():
                raise HTTPError(404, 'no such camera')

            local_config = config.get_camera(camera_id)
            if utils.is_local_motion_camera(local_config):
                ui_config = config.motion_camera_dict_to_ui(local_config)

                self.finish_json(ui_config)
                return

            if utils.is_remote_camera(local_config):
                resp = await remote.get_config(local_config)
                if resp.error:
                    msg = f'failed to get remote camera config for {remote.pretty_camera_url(local_config)}: {resp.error}'
                    self.finish_json(
                        {
                            'error': msg,
                            'connection_failed': True,
                            'connection_url': remote.pretty_camera_url(
                                local_config, camera=False
                            ),
                            'remote_verify': local_config.get('@remote_verify', True),
                        }
                    )
                    return

                for key, value in list(local_config.items()):
                    if key == '@remote_secret':
                        continue
                    resp.remote_ui_config[key.replace('@', '')] = value

                # replace the real device url with the remote camera path
                resp.remote_ui_config['device_url'] = remote.pretty_camera_url(
                    local_config
                )
                self.finish_json(resp.remote_ui_config)
                return

            # assuming simple mjpeg camera
            ui_config = config.simple_mjpeg_camera_dict_to_ui(local_config)

            self.finish_json(ui_config)
            return

        if self.current_user != 'admin':
            raise HTTPError(403, 'access denied to read the main config')

        logging.debug('getting main config')

        ui_config = config.main_dict_to_ui(config.get_main())

        # The client secret signs requests as a peer for as long as it stays
        # unchanged, so a key could keep access after its removal.
        if self.api_key_used:
            ui_config.pop('_client_secret', None)

        self.finish_json(ui_config)

    @BaseHandler.auth(admin=True)
    @BaseHandler.peer_allowed()
    async def set_config(self, camera_id) -> None:
        try:
            ui_config = json.loads(self.request.body)

        except Exception as e:
            logging.error(f'could not decode json: {e}')

            raise

        camera_ids = config.get_camera_ids()

        async def set_camera_config(camera_id, ui_config, on_finish):
            logging.debug(f'setting config for camera {camera_id}...')

            if camera_id not in camera_ids:
                raise HTTPError(404, 'no such camera')

            local_config = config.get_camera(camera_id)
            if utils.is_local_motion_camera(local_config):
                local_config = config.motion_camera_ui_to_dict(ui_config, local_config)

                config.set_camera(camera_id, local_config)

                on_finish(None, True)  # (no error, motion needs restart)

            elif utils.is_remote_camera(local_config):
                if ui_config.get('connection_failed'):
                    # a placeholder for an unreachable camera, posted back as it
                    # was listed: there is nothing in it to save
                    on_finish(
                        'the remote camera could not be reached, nothing was saved',
                        False,
                    )
                    return

                # update the camera locally
                local_config['@enabled'] = ui_config['enabled']
                if ui_config.get('admin_only') is not None:
                    local_config['@admin_only'] = bool(ui_config.get('admin_only'))
                if ui_config.get('remote_verify') is not None:
                    local_config['@remote_verify'] = utils.verify_setting(
                        ui_config['remote_verify']
                    )
                config.set_camera(camera_id, local_config)

                if 'name' in ui_config:
                    ui_config['enabled'] = True  # never disable the camera remotely
                    ui_config.pop(
                        'admin_only', None
                    )  # local-only setting do not send to remote
                    ui_config.pop('remote_verify', None)
                    result = await remote.set_config(local_config, ui_config)
                    on_finish(result, False)

                else:
                    # when the ui config supplied has only the enabled state
                    # and no useful fields (such as "name"),
                    # the camera was probably disabled due to errors
                    on_finish(None, False)

            else:  # assuming simple mjpeg camera
                local_config = config.simple_mjpeg_camera_ui_to_dict(
                    ui_config, local_config
                )

                config.set_camera(camera_id, local_config)

                on_finish(None, False)  # (no error, motion doesn't need restart)

        def set_main_config(ui_config):
            if self.current_user != 'admin':
                raise HTTPError(403, 'access denied to write the main config')

            old_main_config = config.get_main()
            old_admin_username = old_main_config.get('@admin_username')
            old_normal_username = old_main_config.get('@normal_username')
            old_lang = old_main_config.get('@lang')

            # A key that could set a password could sign in with it and create
            # another key, outliving its own removal. The user names are part of
            # signing in too. The web UI sends both names with every save, so
            # only a change counts.
            if self.api_key_used and (
                ui_config.get('admin_password')
                or ui_config.get('normal_password')
                or ui_config.get('admin_username', old_admin_username)
                != old_admin_username
                or ui_config.get('normal_username', old_normal_username)
                != old_normal_username
            ):
                raise HTTPError(
                    403, 'user names and passwords cannot be changed with an API key'
                )

            logging.debug('setting main config...')

            main_config = config.main_ui_to_dict(ui_config)
            main_config.setdefault('camera', old_main_config.get('camera', []))

            admin_username = main_config.get('@admin_username')
            admin_password = main_config.get('@admin_password')

            normal_username = main_config.get('@normal_username')
            normal_password = main_config.get('@normal_password')
            lang = main_config.get('@lang')

            config.set_main(main_config)

            reload = False
            restart = False

            if lang != old_lang:
                logging.debug('lang changed, reload needed')
                meyectl.load_l10n()
                template._reload_lang()

                reload = True

            if admin_username != old_admin_username or admin_password is not None:
                logging.debug('admin credentials changed, reload needed')

                reload = True

            if normal_username != old_normal_username or normal_password is not None:
                logging.debug('surveillance credentials changed')

            return {'reload': reload, 'restart': restart}

        reload = False  # indicates that browser should reload the page
        restart = [
            False
        ]  # indicates that the local motion instance was modified and needs to be restarted
        error = [None]

        def finish():
            if restart[0]:
                logging.debug('motion needs to be restarted')

                motionctl.stop()

                if settings.SMB_SHARES:
                    logging.debug('updating SMB mounts')
                    _stop, start = smbctl.update_mounts()

                    if start:
                        motionctl.start()

                else:
                    motionctl.start()

            self.finish({'reload': reload, 'error': error[0]})

        if camera_id is not None:
            if camera_id == 0:  # multiple camera configs
                if len(ui_config) > 1:
                    logging.debug('setting multiple configs')

                elif len(ui_config) == 0:
                    logging.warning('no configuration to set')

                    self.finish()
                    return

                so_far = [0]

                def check_finished(e, r):
                    restart[0] = restart[0] or r
                    error[0] = error[0] or e
                    so_far[0] += 1

                    if so_far[0] >= len(ui_config):  # finished
                        finish()

                # make sure main config is handled first
                items = list(ui_config.items())
                items.sort(key=lambda key_cfg: key_cfg[0] != 'main')

                for key, cfg in items:
                    if key == 'main':
                        result = set_main_config(cfg)
                        reload = result['reload'] or reload
                        restart[0] = result['restart'] or restart[0]
                        check_finished(None, False)

                    else:
                        await set_camera_config(int(key), cfg, check_finished)

            else:  # single camera config

                def on_finish(e, r):
                    error[0] = e
                    restart[0] = r
                    finish()

                await set_camera_config(camera_id, ui_config, on_finish)

        else:  # main config
            result = set_main_config(ui_config)
            reload = result['reload']
            restart[0] = result['restart']

        return

    def _handle_list_cameras_response(self, resp: utils.GetCamerasResponse) -> None:
        if resp.error:
            self.finish_json_with_error(resp.error)
            return
        self.finish_json({'cameras': resp.cameras})

    def finish_json_with_error(self, error_msg: str) -> None:
        self.finish_json({'error': error_msg})

    def check_finished(self, cameras: list, length: list) -> bool:
        if len(cameras) == length[0]:
            cameras.sort(key=lambda c: c['id'])
            self.finish_json({'cameras': cameras})
            return True
        return False

    def _handle_get_config_response(
        self,
        camera_id,
        local_config,
        resp: utils.GetConfigResponse,
        cameras: list,
        length: list,
    ) -> bool:
        # admin_only is a local-only flag and is never synced from the remote
        local_config.setdefault('@admin_only', False)
        admin_only = bool(local_config.get('@admin_only', False))

        # do not add this camera to the list if admin-only, but reduce the async counter so listing can finish
        if admin_only and self.current_user not in ['admin', 'peer']:
            length[0] -= 1
            return self.check_finished(cameras, length)

        if resp.error:
            msg = f'Failed to get remote camera configuration for {remote.pretty_camera_url(local_config)}: {resp.error}.'
            entry = {
                'id': camera_id,
                'name': f'Camera {camera_id} - Connection failed',
                'enabled': False,
                'connection_failed': True,
                'connection_error': msg,
                'connection_url': remote.pretty_camera_url(local_config, camera=False),
                'streaming_framerate': 1,
                'framerate': 1,
            }
            if self.current_user in ['admin', 'peer']:
                entry['remote_verify'] = local_config.get('@remote_verify', True)
            cameras.append(entry)

        else:
            resp.remote_ui_config['id'] = camera_id

            if not resp.remote_ui_config.get('enabled') and local_config['@enabled']:
                # if a remote camera is disabled, make sure it's disabled locally as well
                local_config['@enabled'] = False
                config.set_camera(camera_id, local_config)

            elif resp.remote_ui_config.get('enabled') and not local_config['@enabled']:
                # if a remote camera is locally disabled, make sure the remote config says the same thing
                resp.remote_ui_config['enabled'] = False

            for key, value in list(local_config.items()):
                if key == '@remote_secret':
                    continue
                resp.remote_ui_config[key.replace('@', '')] = value

            cameras.append(self._sanitize_camera_on_usertype(resp.remote_ui_config))

        return self.check_finished(cameras, length)

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def list(self) -> None:
        logging.debug('listing cameras')

        proto = self.get_argument('proto', None)
        discovery_in_query = bool(proto and 'proto' in self.request.query_arguments)
        if discovery_in_query:
            # discovery connects to the given address, so a link must not start it
            self.refuse_navigation()
            logging.warning(
                'camera discovery via query string is not recommended because it may expose credentials; '
                'use POST body instead'
            )

        if proto and self.current_user != 'admin':
            self.set_status(403)
            self.finish_json({'error': 'unauthorized'})
            return

        if proto == 'motioneye':  # remote listing
            self._handle_list_cameras_response(
                await remote.list_cameras(self.get_all_arguments())
            )
            return

        if proto == 'netcam':
            scheme = self.get_argument('scheme', 'http')

            if scheme in ['http', 'https', 'mjpeg']:
                resp = await test_mjpeg_url(
                    self.get_all_arguments(), auth_modes=['basic'], allow_jpeg=True
                )
                self._handle_list_cameras_response(resp)
                return

            if scheme in ['rtsp', 'rtsps']:
                resp = await test_rtsp_url(self.get_all_arguments())
                self._handle_list_cameras_response(resp)
                return

            if scheme == 'rtmp':
                resp = test_rtmp_url(self.get_all_arguments())
                self._handle_list_cameras_response(resp)
                return

            self.finish_json_with_error(f'protocol {scheme} not supported')
            return

        if proto == 'mjpeg':
            resp = await test_mjpeg_url(
                self.get_all_arguments(),
                auth_modes=['basic', 'digest'],
                allow_jpeg=False,
            )
            self._handle_list_cameras_response(resp)
            return

        if proto == 'v4l2':
            configured_devices = set()
            for camera_id in config.get_camera_ids():
                data = config.get_camera(camera_id)
                if utils.is_v4l2_camera(data):
                    configured_devices.add(data['videodevice'])

            cameras = [
                {'id': d[1], 'name': d[2]}
                for d in v4l2ctl.list_devices()
                if (d[0] not in configured_devices) and (d[1] not in configured_devices)
            ]

            self.finish_json({'cameras': cameras})
            return

        if proto == 'mmal':
            configured_devices = set()
            for camera_id in config.get_camera_ids():
                data = config.get_camera(camera_id)
                if utils.is_mmal_camera(data):
                    configured_devices.add(data['mmalcam_name'])

            cameras = [
                {'id': d[0], 'name': d[1]}
                for d in mmalctl.list_devices()
                if (d[0] not in configured_devices)
            ]

            self.finish_json({'cameras': cameras})
            return

        # assuming local motionEye camera listing
        cameras = []
        camera_ids = config.get_camera_ids()
        if not config.get_main().get('@enabled'):
            camera_ids = []

        length = [len(camera_ids)]
        remote_cameras = []

        for camera_id in camera_ids:
            local_config = config.get_camera(camera_id)
            if local_config is None:
                continue
            # hide admin-only cameras from non-admin users (local cameras only; remote handled after sync)
            if (
                local_config.get('@admin_only')
                and self.current_user not in ['admin', 'peer']
                and not utils.is_remote_camera(local_config)
            ):
                continue

            if utils.is_local_motion_camera(local_config):
                ui_config = config.motion_camera_dict_to_ui(local_config)
                cameras.append(self._sanitize_camera_on_usertype(ui_config))
                if self.check_finished(cameras, length):
                    return

            elif utils.is_remote_camera(local_config):
                remote_cameras.append((camera_id, local_config))

            else:  # assuming simple mjpeg camera
                ui_config = config.simple_mjpeg_camera_dict_to_ui(local_config)
                cameras.append(self._sanitize_camera_on_usertype(ui_config))
                if self.check_finished(cameras, length):
                    return

        for (camera_id, local_config), config_resp in zip(
            remote_cameras,
            await asyncio.gather(
                *(self._get_remote_config(c) for _, c in remote_cameras)
            ),
        ):
            if self._handle_get_config_response(
                camera_id, local_config, config_resp, cameras, length
            ):
                return

        cameras.sort(key=lambda c: c['id'])
        self.finish_json({'cameras': cameras})

    async def _get_remote_config(self, local_config) -> utils.GetConfigResponse:
        if local_config.get('@enabled') or self.get_argument('force', None) == 'true':
            return await remote.get_config(local_config)

        # don't try to reach the remote if the camera is disabled
        return utils.GetConfigResponse(None, error=True)

    @BaseHandler.auth(admin=True)
    async def add_camera(self) -> None:
        logging.debug('adding new camera')

        try:
            device_details = json.loads(self.request.body)

        except Exception as e:
            logging.error(f'could not decode json: {e}')

            raise

        try:
            camera_config = config.add_camera(device_details)

        except ValueError as e:
            self.finish_json_with_error(str(e))
            return

        # the cameras are read anew from here, and an id may now be another camera's
        mediafiles.forget_cameras()

        if utils.is_local_motion_camera(camera_config):
            motionctl.stop()

            if settings.SMB_SHARES:
                _stop, start = smbctl.update_mounts()

                if start:
                    motionctl.start()

            else:
                motionctl.start()

            ui_config = config.motion_camera_dict_to_ui(camera_config)

            self.finish_json(ui_config)
            return

        if utils.is_remote_camera(camera_config):
            resp = await remote.get_config(camera_config)
            if resp.error:
                self.finish_json_with_error(resp.error)
                return

            for key, value in list(camera_config.items()):
                if key == '@remote_secret':
                    continue
                resp.remote_ui_config[key.replace('@', '')] = value

            self.finish_json(resp.remote_ui_config)
            return

        # assuming simple mjpeg camera
        ui_config = config.simple_mjpeg_camera_dict_to_ui(camera_config)

        self.finish_json(ui_config)

    @BaseHandler.auth(admin=True)
    def rem_camera(self, camera_id) -> None:
        if camera_id not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        logging.debug(f'removing camera {camera_id}')

        local = utils.is_local_motion_camera(config.get_camera(camera_id))
        config.rem_camera(camera_id)
        mediafiles.forget_cameras()  # as when a camera is added

        if local:
            motionctl.stop()
            motionctl.start()

        self.finish_json()

    # A backup carries the password hashes, a normal password that motionEye
    # 0.44 or older saved as plain text, and the API keys; see set_main_config().
    @BaseHandler.auth(admin=True, api_key=False)
    def backup(self) -> None:
        content = config.backup()

        if not content:
            raise RuntimeError('failed to create backup file')

        filename = 'motioneye-config.tar.gz'
        self.set_header('Content-Type', 'application/x-compressed')
        self.set_header('Content-Disposition', 'attachment; filename=' + filename + ';')

        self.finish(content)

    # a backup carries the passwords and the API keys, see backup()
    @BaseHandler.auth(admin=True, api_key=False)
    def restore(self) -> None:
        try:
            content = self.request.files['files'][0]['body']

        except KeyError:
            raise HTTPError(400, 'file attachment required')

        # the restored cameras may reuse ids, even when the restore fails halfway
        mediafiles.forget_cameras()
        result = config.restore(content)
        if result and not result['reboot']:  # a reboot converts them at startup
            migration.migrate_cameras()

        if result:
            self.finish_json({'ok': True, 'reboot': result['reboot']})
            return

        self.finish_json({'ok': False})

    @classmethod
    def _on_test_result(cls, result) -> None:
        upload_service_test_info = getattr(cls, '_upload_service_test_info', None)
        cls._upload_service_test_info = None

        if not upload_service_test_info:
            logging.warning('no pending upload service test request')
            return

        request_handler, service_name = upload_service_test_info

        if result is True:
            logging.info(f'accessing {service_name} succeeded.result {result}')
            request_handler.finish_json()
            return

        logging.warning(f'accessing {service_name} failed: {result}')
        request_handler.finish_json({'error': result})

    @BaseHandler.auth(admin=True)
    @BaseHandler.peer_allowed()
    async def test(self, camera_id) -> None:
        if camera_id not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        what = self.get_argument('what')
        data = self.get_all_arguments()
        camera_config = config.get_camera(camera_id)

        if utils.is_local_motion_camera(camera_config):
            # JSON may hold a list or an object, which are no key to look up
            fields = _TEST_FIELDS.get(what, []) if isinstance(what, str) else []
            missing = [f for f in fields if f not in data]
            if missing:
                self.finish_json_with_error('missing ' + ', '.join(missing))
                return

            if what == 'upload_service':
                service_name = data['service']
                ConfigHandler._upload_service_test_info = (self, service_name)

                result = uploadservices.test_access(
                    camera_id=camera_id, service_name=service_name, data=data
                )
                logging.debug(f'test access {service_name} result {result}')
                if result is True:
                    logging.info(f'accessing {service_name} succeeded.result {result}')
                    self.finish_json()
                    return
                logging.warning(f'accessing {service_name} failed: {result}')
                self.finish_json({'error': result})
                return

            if what == 'email':
                from smtplib import SMTPResponseException

                from motioneye import sendmail

                logging.debug('testing notification email')

                try:
                    subject = sendmail.subjects['motion_start']
                    message = sendmail.messages['motion_start']
                    now = datetime.now().astimezone()
                    format_dict = {
                        'camera': camera_config['camera_name'],
                        'hostname': gethostname(),
                        'moment': now.strftime('%Y-%m-%d %H:%M:%S'),
                        'timezone': now.tzname() or 'local time',
                    }

                    message = message % format_dict
                    subject = subject % format_dict

                    # read as a saved notification reads it, see sendmail.main()
                    tls = data.get('smtp_tls')
                    if tls != 'implicit':
                        tls = str(tls).lower() == 'true'

                    old_timeout = settings.SMTP_TIMEOUT
                    settings.SMTP_TIMEOUT = 10
                    try:
                        sendmail.send_mail(
                            data['smtp_server'],
                            int(data['smtp_port']),
                            data['smtp_account'],
                            data['smtp_password'],
                            tls,
                            data['from'],
                            data['addresses'].split(','),
                            subject=subject,
                            message=message,
                            files=[],
                            verify=utils.verify_setting(data.get('smtp_verify')),
                        )

                    finally:
                        settings.SMTP_TIMEOUT = old_timeout

                    logging.debug('notification email test succeeded')
                    self.finish_json()
                    return

                except Exception as e:
                    if isinstance(e, SMTPResponseException):
                        msg = e.smtp_error
                        if isinstance(msg, bytes):
                            msg = msg.decode(errors='replace')

                    else:
                        msg = str(e)

                    msg_lower: str = msg.lower()
                    if isinstance(e, ssl.SSLCertVerificationError):
                        reason = getattr(e, 'verify_message', e)
                        msg = (
                            f'certificate check failed ({reason}); turn off Verify '
                            'certificate only for a server with a self-signed '
                            'certificate that you trust'
                        )

                    elif 'tls' in msg_lower:
                        msg = 'TLS might be required'

                    elif 'authentication' in msg_lower:
                        msg = 'authentication error'

                    elif 'name or service not known' in msg_lower:
                        msg = 'check SMTP server name'

                    elif 'connection refused' in msg_lower:
                        msg = 'check SMTP port'

                    logging.error(f'notification email test failed: {msg}')
                    self.finish_json({'error': msg})
                    return

            elif what == 'telegram':
                from motioneye import sendtelegram

                logging.debug('testing telegram notification')

                try:
                    message = 'This is a test of motionEye\'s telegram messaging'
                    sendtelegram.send_message(
                        data['api'],
                        str(data['chatid']).strip(),
                        message=message,
                        files=[],
                        retry=False,
                        thread_id=data.get('thread_id'),
                    )

                    self.finish_json()

                    logging.debug('telegram notification test succeeded')

                except Exception as e:
                    logging.exception('telegram notification test failed')
                    msg = str(e)
                    if (
                        isinstance(e, sendtelegram.TelegramError)
                        and e.topic_not_found
                        and str(data.get('thread_id') or '').strip()
                    ):
                        msg += (
                            '. Check the topic ID in this chat. If the topic was '
                            'deleted, select another topic or leave the ID blank '
                            'to send to General'
                        )
                    self.finish_json({'error': msg})

                return

            elif what == 'network_share':
                logging.debug(
                    'testing access to network share //{}/{}'.format(
                        data['server'], data['share']
                    )
                )

                try:
                    smbctl.test_share(
                        data['server'],
                        data['share'],
                        data['smb_ver'],
                        data['username'],
                        data['password'],
                        data['root_directory'],
                    )

                    logging.debug(
                        'access to network share //{}/{} succeeded'.format(
                            data['server'], data['share']
                        )
                    )
                    self.finish_json()
                    return

                except Exception as e:
                    logging.error(
                        'access to network share //{}/{} failed: {}'.format(
                            data['server'], data['share'], e
                        )
                    )
                    self.finish_json({'error': str(e)})
                    return

            else:
                raise HTTPError(400, f'unknown test {what}')

        elif utils.is_remote_camera(camera_config):
            resp = await remote.test(camera_config, data)
            if resp.result is True:
                self.finish_json()
                return
            result = resp.result or resp.error
            self.finish_json_with_error(result)

        else:
            raise HTTPError(400, 'cannot test features on this type of camera')

    @BaseHandler.auth(admin=True)
    async def authorize(self, camera_id) -> None:
        # a new link replaces the pending verifier, so a link must not create one
        self.refuse_navigation()

        service_name = self.get_argument('service')
        if not service_name:
            raise HTTPError(400, 'service_name required')

        if camera_id not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        camera_config = config.get_camera(camera_id)
        if utils.is_remote_camera(camera_config):
            # the remote redeems the key, so it has to create the link with the code
            # verifier it keeps
            url = await remote.get_authorize_url(camera_config, service_name)

        else:
            url = uploadservices.get_authorize_url(service_name)
        if not url:
            raise HTTPError(
                400, f'no authorization url for upload service {service_name}'
            )

        # motionEye's page opens the tab itself, and a hub passes the link on
        self.finish_json({'url': url})
