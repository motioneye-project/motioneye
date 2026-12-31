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

from __future__ import annotations

import logging
from asyncio import get_running_loop
from json import loads
from os.path import basename, join, splitext
from pathlib import Path
from re import search, sub
from urllib.parse import quote, unquote

from tornado import gen
from tornado.web import HTTPError

from motioneye import (
    config,
    mediafiles,
    mjpgclient,
    monitor,
    motionctl,
    remote,
    settings,
    utils,
)
from motioneye.handlers.base import BaseHandler

_ZIP_TYPES = {'application/zip': 'zip'}
_MOVIE_TYPES = {v: k for k, v in mediafiles.MOVIE_EXT_TYPE_MAPPING.items()}


def _remote_content_type(result):
    return (result['content_type'] or '').partition(';')[0].strip().lower()


def _remote_download_error(result, types):
    content_type = _remote_content_type(result)
    if content_type in types:
        return None
    if content_type == 'application/json':
        try:
            return loads(result['data']).get('error') or 'unexpected answer'
        except (ValueError, AttributeError):
            return 'unexpected answer'

    return f'unexpected content type {content_type!r}'


def _remote_download_headers(result, types, fallback_stem):
    content_type = _remote_content_type(result)
    match = search(r'filename="?([^";]+)', result['content_disposition'] or '')
    stem = splitext(basename(match.group(1).strip() if match else ''))[0]
    stem = sub('[^a-zA-Z0-9]', '_', stem or fallback_stem)

    return content_type, f'attachment; filename={stem}.{types[content_type]};'


def _timelapse_number(value: str | None, name: str) -> int:
    # a whole number of 1 or more: an interval of 0 would divide by zero while
    # the movie is made, after the request has already been answered
    try:
        number = int(value or '')

    except ValueError:
        number = 0

    if number < 1:
        raise HTTPError(400, f'{name} must be a whole number of 1 or more')

    return number


__all__ = ('PictureHandler',)


class PictureHandler(BaseHandler):
    def compute_etag(self) -> None:
        return None

    async def get(
        self,
        camera_id: str,
        op,
        filename: str | None = None,
        group: str | None = None,
    ) -> None:
        camera_id_int: int = int(camera_id)  # type: ignore[assignment]
        if camera_id_int not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        if group == '/':  # ungrouped
            group = ''

        camera_config: dict = config.get_camera(camera_id_int)
        utils.validate_paths(
            filename,
            group,
            target_dir=(
                camera_config['target_dir']
                if utils.is_local_motion_camera(camera_config)
                else None
            ),
        )

        # block access to admin-only cameras for non-admin users
        if (
            camera_config.get('@admin_only')
            and self.current_user not in ['admin', 'peer']
            # except local camera frames which imply a login prompt and own admin-only check
            and not (op == 'frame' and utils.is_local_motion_camera(camera_config))
        ):
            raise HTTPError(
                403,
                f'GET access denied to admin-only camera "{camera_id}" for operation "{op}"',
            )

        if op == 'current':
            await self.current(camera_id_int)

        elif op == 'list':
            await self.list(camera_id_int)

        elif op == 'frame':
            await self.frame(camera_id_int)

        elif op == 'download':
            await self.download(camera_id_int, filename)

        elif op == 'preview':
            await self.preview(camera_id_int, filename)

        elif op == 'zipped':
            await self.zipped(camera_id_int, group)

        elif op == 'timelapse':
            await self.timelapse(camera_id_int, group)

        else:
            raise HTTPError(400, 'unknown operation')

    async def post(
        self,
        camera_id: str,
        op,
        filename: str | None = None,
        group: str | None = None,
    ) -> None:
        camera_id_int: int = int(camera_id)  # type: ignore[assignment]
        if camera_id_int not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        if group == '/':  # ungrouped
            group = ''

        camera_config: dict = config.get_camera(camera_id_int)
        utils.validate_paths(
            filename,
            group,
            target_dir=(
                camera_config['target_dir']
                if utils.is_local_motion_camera(camera_config)
                else None
            ),
        )

        # block access to admin-only cameras for non-admin users
        if camera_config.get('@admin_only') and self.current_user not in [
            'admin',
            'peer',
        ]:
            raise HTTPError(
                403,
                f'POST access denied to admin-only camera "{camera_id}" for operation "{op}"',
            )

        if op == 'delete':
            await self.delete(camera_id_int, filename)

        elif op == 'delete_all':
            await self.delete_all(camera_id_int, group)

        else:
            raise HTTPError(400, 'unknown operation')

    async def head(
        self,
        camera_id: str,
        op,
        filename: str | None = None,
        group: str | None = None,
    ) -> None:
        # answer as GET does, without the body, so that e.g. an app checking a
        # picture URL gets its status and content type (#165); Tornado leaves the
        # body out of a HEAD response
        if op in ('current', 'download', 'preview'):
            await self.get(camera_id, op, filename=filename, group=group)
            return

        super().head(camera_id, op, filename=filename, group=group)

    @BaseHandler.auth(prompt=False)
    @BaseHandler.peer_allowed()
    async def current(self, camera_id, retry=0) -> None:
        self.set_header('Content-Type', 'image/jpeg')
        self.set_header('Cache-Control', 'no-store, must-revalidate')
        self.set_header('Pragma', 'no-cache')
        self.set_header('Expires', '0')

        width = self.get_argument('width', None)
        height = self.get_argument('height', None)

        width = width and float(width)
        height = height and float(height)

        camera_id_str = str(camera_id)

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            picture = mediafiles.get_current_picture(
                camera_config, width=width, height=height
            )

            # picture is not available usually when the corresponding internal mjpeg client has been closed;
            # get_current_picture() will make sure to start a client, but a jpeg frame is not available right away;
            # wait at most 5 seconds and retry every 200 ms.
            if not picture and retry < 25:
                await gen.sleep(0.2)
                await self.current(camera_id=camera_id, retry=retry + 1)
                return

            self.set_cookie(
                'motion_detected_' + camera_id_str,
                str(motionctl.is_motion_detected(camera_id)).lower(),
            )
            self.set_cookie(
                'capture_fps_' + camera_id_str, f'{mjpgclient.get_fps(camera_id):.1f}'
            )
            self.set_cookie(
                'monitor_info_' + camera_id_str, monitor.get_monitor_info(camera_id)
            )

            if camera_config.get('@motion_detection_button', False):
                response: utils.GetMotionDetectionResult = (
                    await motionctl.get_motion_detection(camera_id)
                )
                if response.error is None:
                    self.set_cookie(
                        'motion_detection_' + camera_id_str,
                        str(response.enabled).lower(),
                    )

            self.try_finish(picture)
            return

        if utils.is_remote_camera(camera_config):
            resp: utils.GetCurrentPictureResponse = await remote.get_current_picture(
                camera_config, width=width, height=height
            )
            if resp.error:
                self.try_finish(None)
                return

            self.set_cookie(
                'motion_detected_' + camera_id_str, str(resp.motion_detected).lower()
            )
            self.set_cookie('capture_fps_' + camera_id_str, f'{resp.capture_fps:.1f}')
            self.set_cookie(
                'monitor_info_' + camera_id_str,
                quote(unquote(resp.monitor_info or ''), safe=''),
            )

            if resp.motion_detection is not None:
                self.set_cookie(
                    'motion_detection_' + camera_id_str,
                    str(resp.motion_detection).lower(),
                )

            self.try_finish(resp.picture)
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def list(self, camera_id) -> None:
        logging.debug(f'listing pictures for camera {camera_id}')

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            # Get with_stat parameter from query string, default to True
            # Only 'false' is treated as false, everything else is true
            with_stat = self.get_argument('with_stat', 'true').lower() != 'false'

            media_list = await mediafiles.list_media(
                camera_config,
                media_type='picture',
                prefix=self.get_argument('prefix', None),
                with_stat=with_stat,
            )
            if media_list is None:
                self.finish_json({'error': 'failed to get movies list'})
                return

            self.finish_json(
                {'mediaList': media_list, 'cameraName': camera_config['camera_name']}
            )
            return

        if utils.is_remote_camera(camera_config):
            resp = await remote.list_media(
                camera_config,
                media_type='picture',
                prefix=self.get_argument('prefix', None),
            )
            if resp.error:
                self.finish_json(
                    {
                        'error': f'failed to get picture list for {remote.pretty_camera_url(camera_config)}: {resp.error}'
                    }
                )
                return

            self.finish_json(resp.media_list)
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    async def frame(self, camera_id) -> None:
        self.set_header('Cache-Control', 'private, no-store, must-revalidate')

        camera_config = config.get_camera(camera_id)

        if (
            utils.is_local_motion_camera(camera_config)
            or utils.is_simple_mjpeg_camera(camera_config)
            or self.get_argument('title', None) is not None
        ):
            self.render(
                'main.html',
                frame=True,
                camera_id=camera_id,
                camera_config=camera_config,
                title=self.get_argument('title', camera_config.get('camera_name', '')),
                current_user=self.current_user,
                static_path='../../../static/',
            )
            return

        if utils.is_remote_camera(camera_config):
            resp = await remote.get_config(camera_config)
            if resp.error:
                self.render(
                    'main.html',
                    frame=True,
                    camera_id=camera_id,
                    camera_config=camera_config,
                    title=self.get_argument('title', ''),
                    current_user=self.current_user,
                    static_path='../../../static/',
                )
                return

            try:
                stream_maxrate = int(
                    resp.remote_ui_config.get('streaming_framerate') or 0
                )

            except (TypeError, ValueError):
                stream_maxrate = 0

            remote_config = {
                'camera_name': str(resp.remote_ui_config.get('name') or ''),
                'stream_maxrate': stream_maxrate,
                '@webcam_server_resize': bool(
                    resp.remote_ui_config.get('streaming_server_resize')
                ),
                '@proto': 'motioneye',
            }

            self.render(
                'main.html',
                frame=True,
                camera_id=camera_id,
                camera_config=remote_config,
                title=self.get_argument('title', remote_config['camera_name']),
                current_user=self.current_user,
                static_path='../../../static/',
            )
            return

        return

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def download(self, camera_id, filename) -> None:
        logging.debug(f'downloading picture {filename} of camera {camera_id}')

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            content = mediafiles.get_media_content(camera_config, filename)
            if content is None:  # the file is gone or could not be read
                raise HTTPError(404, 'no such picture')

            pretty_filename = utils.download_name(
                camera_config['camera_name'], filename
            )
            self.set_header('Content-Type', 'image/jpeg')
            self.set_header(
                'Content-Disposition', 'attachment; filename=' + pretty_filename + ';'
            )

            self.finish(content)
            return

        if utils.is_remote_camera(camera_config):
            resp = await remote.get_media_content(
                camera_config, filename=filename, media_type='picture'
            )
            if resp.error:
                self.finish_json(
                    {
                        'error': f'failed to download picture from {remote.pretty_camera_url(camera_config)}: {resp.error}'
                    }
                )
                return

            pretty_filename = await self.remote_download_name(
                camera_config, camera_id, filename
            )
            self.set_header('Content-Type', 'image/jpeg')
            self.set_header(
                'Content-Disposition', 'attachment; filename=' + pretty_filename + ';'
            )

            self.finish(resp.result)
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def preview(self, camera_id, filename) -> None:
        logging.debug(f'previewing picture {filename} of camera {camera_id}')

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            content = mediafiles.get_media_preview(
                camera_config,
                filename,
                'picture',
                width=self.get_argument('width', None),
                height=self.get_argument('height', None),
            )

        elif utils.is_remote_camera(camera_config):
            resp = await remote.get_media_preview(
                camera_config,
                filename,
                'picture',
                width=self.get_argument('width', None),
                height=self.get_argument('height', None),
            )
            content = resp.result

        else:  # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

        if content:
            self.set_header('Content-Type', 'image/jpeg')

        else:
            self.set_header('Content-Type', 'image/svg+xml')
            content = await get_running_loop().run_in_executor(
                None,
                Path(join(settings.STATIC_PATH, 'img', 'no-preview.svg')).read_bytes,
            )

        self.finish(content)

    @BaseHandler.auth(admin=True)
    @BaseHandler.peer_allowed()
    async def delete(self, camera_id, filename) -> None:
        logging.debug(f'deleting picture {filename} of camera {camera_id}')

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            try:
                mediafiles.del_media_content(camera_config, filename, 'picture')
                self.finish_json()
                return

            except HTTPError:
                raise

            except Exception as e:
                self.finish_json({'error': str(e)})
                return

        elif utils.is_remote_camera(camera_config):
            resp = await remote.del_media_content(
                camera_config, filename=filename, media_type='picture'
            )
            if resp.error:
                self.finish_json(
                    {
                        'error': f'failed to delete picture from {remote.pretty_camera_url(camera_config)}: {resp.error}'
                    }
                )
                return

            self.finish_json()

        else:  # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def zipped(self, camera_id, group) -> None:
        key = self.get_argument('key', None)
        camera_config = config.get_camera(camera_id)

        if key:
            logging.debug(
                f'serving zip file for group "{group}" of camera {camera_id} with key {key}'
            )

            if utils.is_local_motion_camera(camera_config):
                data = mediafiles.get_prepared_cache(camera_id, key)
                if not data:
                    logging.error(f'prepared cache data for key "{key}" does not exist')
                    raise HTTPError(404, 'no such key')

                pretty_filename = camera_config['camera_name'] + '_' + group
                pretty_filename = sub('[^a-zA-Z0-9]', '_', pretty_filename)

                self.set_header('Content-Type', 'application/zip')
                self.set_header(
                    'Content-Disposition',
                    'attachment; filename=' + pretty_filename + '.zip;',
                )
                self.finish(data)
                return

            if utils.is_remote_camera(camera_config):
                resp = await remote.get_zipped_content(
                    camera_config, media_type='picture', key=key, group=group
                )
                error = resp.error or _remote_download_error(resp.result, _ZIP_TYPES)
                if error:
                    msg = (
                        'failed to download zip file from '
                        f'{remote.pretty_camera_url(camera_config)}: {error}'
                    )
                    self.finish_json({'error': msg})
                    return

                content_type, content_disposition = _remote_download_headers(
                    resp.result, _ZIP_TYPES, f'Camera{camera_id}_{group}'
                )
                self.set_header('Content-Type', content_type)
                self.set_header('Content-Disposition', content_disposition)
                self.finish(resp.result['data'])
                return

            # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

        # prepare
        self.refuse_navigation()

        logging.debug(f'preparing zip file for group "{group}" of camera {camera_id}')

        if utils.is_local_motion_camera(camera_config):
            data = await mediafiles.get_zipped_content(
                camera_config, media_type='picture', group=group
            )
            if data is None:
                self.finish_json({'error': 'failed to create zip file'})
                return

            if not data:  # refused for its size, the log has the figures
                self.finish_json({'error': 'not enough free memory to zip these files'})
                return

            key = mediafiles.set_prepared_cache(camera_id, data)
            logging.debug(
                f'prepared zip file for group "{group or "ungrouped"}" of camera {camera_id} with key {key}'
            )
            self.finish_json({'key': key})
            return

        if utils.is_remote_camera(camera_config):
            resp = await remote.make_zipped_content(
                camera_config, media_type='picture', group=group
            )
            if resp.error:
                self.finish_json(
                    {
                        'error': f'failed to make zip file at {remote.pretty_camera_url(camera_config)}: {resp.error}'
                    }
                )
                return

            self.finish_json({'key': resp.result['key']})
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def timelapse(self, camera_id, group) -> None:
        key = self.get_argument('key', None)
        check = self.get_argument('check', False)
        camera_config = config.get_camera(camera_id)

        if key:  # download
            logging.debug(
                f'serving timelapse movie for group "{group or "ungrouped"}" of camera {camera_id} with key {key}'
            )

            if utils.is_local_motion_camera(camera_config):
                data = mediafiles.get_prepared_cache(camera_id, key)
                if data is None:
                    logging.error(f'prepared cache data for key "{key}" does not exist')
                    raise HTTPError(404, 'no such key')

                pretty_filename = camera_config['camera_name'] + '_' + group
                pretty_filename = sub('[^a-zA-Z0-9]', '_', pretty_filename)
                filename_ext = mediafiles.FFMPEG_EXT_MAPPING.get(
                    camera_config['movie_codec'], 'avi'
                )
                pretty_filename += '.' + filename_ext

                self.set_header(
                    'Content-Type',
                    mediafiles.MOVIE_EXT_TYPE_MAPPING.get(
                        filename_ext, 'video/x-msvideo'
                    ),
                )
                self.set_header(
                    'Content-Disposition',
                    'attachment; filename=' + pretty_filename + ';',
                )
                self.finish(data)
                return

            if utils.is_remote_camera(camera_config):
                resp = await remote.get_timelapse_movie(camera_config, key, group=group)
                error = resp.error or _remote_download_error(resp.result, _MOVIE_TYPES)
                if error:
                    msg = (
                        'failed to download timelapse movie from '
                        f'{remote.pretty_camera_url(camera_config)}: {error}'
                    )
                    self.finish_json({'error': msg})
                    return

                content_type, content_disposition = _remote_download_headers(
                    resp.result, _MOVIE_TYPES, f'Camera{camera_id}_{group}'
                )
                self.set_header('Content-Type', content_type)
                self.set_header('Content-Disposition', content_disposition)
                self.finish(resp.result['data'])
                return

            # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

        if check:
            logging.debug(
                f'checking timelapse movie status for group "{group or "ungrouped"}" of camera {camera_id}'
            )

            if utils.is_local_motion_camera(camera_config):
                status = mediafiles.check_timelapse_movie(camera_id)
                if status['progress'] == -1 and status['data']:
                    key = mediafiles.set_prepared_cache(camera_id, status['data'])
                    logging.debug(
                        f'prepared timelapse movie for group "{group or "ungrouped"}" of camera {camera_id} with key {key}'
                    )
                    self.finish_json({'key': key, 'progress': -1})
                    return

                self.finish_json(status)
                return

            if utils.is_remote_camera(camera_config):
                resp = await remote.check_timelapse_movie(camera_config, group=group)
                if resp.error:
                    msg = (
                        'failed to check timelapse movie progress at '
                        f'{remote.pretty_camera_url(camera_config)}: {resp.error}'
                    )
                    self.finish_json({'error': msg})
                    return

                if resp.result.get('progress') == -1 and resp.result.get('key'):
                    self.finish_json({'key': resp.result['key'], 'progress': -1})
                    return

                self.finish_json(resp.result)
                return

            # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

        # start timelapse
        self.refuse_navigation()

        interval = _timelapse_number(self.get_argument('interval', None), 'interval')
        framerate = _timelapse_number(self.get_argument('framerate', None), 'framerate')

        logging.debug(
            f'preparing timelapse movie for group "{group or "ungrouped"}" '
            f'of camera {camera_id} with rate {framerate}/{interval}'
        )

        if utils.is_local_motion_camera(camera_config):
            # one timelapse at a time, of whichever camera
            status = mediafiles.check_timelapse_movie()
            if status['progress'] != -1:
                if mediafiles.check_timelapse_movie(camera_id)['progress'] == -1:
                    self.finish_json(
                        {'error': 'a timelapse movie of another camera is being made'}
                    )
                    return

                self.finish_json(
                    {'progress': status['progress']}
                )  # timelapse already active
                return

            mediafiles.make_timelapse_movie(
                camera_config, framerate, interval, group=group
            )
            self.finish_json({'progress': -1})
            return

        if utils.is_remote_camera(camera_config):
            check_timelapse_resp = await remote.check_timelapse_movie(
                camera_config, group=group
            )
            if check_timelapse_resp.error:
                msg = (
                    'failed to make timelapse movie at '
                    f'{remote.pretty_camera_url(camera_config)}: {check_timelapse_resp.error}'
                )
                self.finish_json({'error': msg})
                return

            if check_timelapse_resp.result.get('progress') != -1:
                # timelapse already active
                self.finish_json(
                    {'progress': check_timelapse_resp.result.get('progress')}
                )
                return

            make_timelapse_resp = await remote.make_timelapse_movie(
                camera_config, framerate, interval, group=group
            )
            if make_timelapse_resp.error:
                msg = (
                    'failed to make timelapse movie at '
                    f'{remote.pretty_camera_url(camera_config)}: {make_timelapse_resp.error}'
                )
                self.finish_json({'error': msg})
                return

            self.finish_json({'progress': -1})
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    @BaseHandler.auth(admin=True)
    @BaseHandler.peer_allowed()
    async def delete_all(self, camera_id, group) -> None:
        logging.debug(
            f'deleting picture group "{group or "ungrouped"}" of camera {camera_id}'
        )

        camera_config = config.get_camera(camera_id)
        if utils.is_local_motion_camera(camera_config):
            try:
                mediafiles.del_media_group(camera_config, group, 'picture')
                self.finish_json()
                return

            except Exception as e:
                self.finish_json({'error': str(e)})
                return

        elif utils.is_remote_camera(camera_config):
            resp = await remote.del_media_group(
                camera_config, group=group, media_type='picture'
            )
            if resp.error:
                msg = (
                    'failed to delete picture group at '
                    f'{remote.pretty_camera_url(camera_config)}: {resp.error}'
                )
                self.finish_json({'error': msg})
                return

            self.finish_json()

        else:  # assuming simple mjpeg camera
            raise HTTPError(400, 'unknown operation')

    def try_finish(self, content) -> None:
        try:
            self.finish(content)
            return

        except OSError as e:
            logging.warning(f'could not write response: {e}')

            return
