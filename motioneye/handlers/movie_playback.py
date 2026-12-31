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
import os
from asyncio import Lock, get_running_loop
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir
from time import time

from tornado.web import HTTPError, StaticFileHandler

from motioneye import config, mediafiles, remote, utils
from motioneye.handlers.base import BaseHandler

__all__ = ('MovieDownloadHandler', 'MoviePlaybackHandler')

# prevent concurrent remote fetching and movie cache writes
_remote_movie_cache_locks: dict[str, Lock] = {}


def _write_cache_file(tmpfile: str, data: bytes) -> None:
    # created here, as it may be gone since the start, e.g. by systemd-tmpfiles
    os.makedirs(os.path.dirname(tmpfile), exist_ok=True)
    Path(tmpfile + '.part').write_bytes(data)
    os.replace(tmpfile + '.part', tmpfile)


# support fetching movies with authentication
class MoviePlaybackHandler(StaticFileHandler, BaseHandler):
    tmpdir: str = gettempdir() + '/MotionEye'
    # True for a download, False for playback: only a download tells the browser what
    # to call the file it saves
    names_the_file: bool = False

    @BaseHandler.auth()
    @BaseHandler.peer_allowed()
    async def get(self, camera_id: str, filename: str, include_body=True) -> None:
        camera_id_int = int(camera_id)  # type: ignore[assignment]
        if camera_id_int not in config.get_camera_ids():
            raise HTTPError(404, 'no such camera')

        camera_config: dict = config.get_camera(camera_id_int)
        utils.validate_paths(
            filename,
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
                f'GET access denied to admin-only camera "{camera_id}" for movie download "{filename}"',
            )

        logging.debug(f'downloading movie {filename} of camera {camera_id}')

        if utils.is_local_motion_camera(camera_config):
            self.pretty_filename = utils.download_name(
                camera_config['camera_name'], filename
            )
            filename = mediafiles.get_media_path(camera_config, filename)
            await StaticFileHandler.get(self, filename, include_body=include_body)
            return

        if utils.is_remote_camera(camera_config):
            # we will cache the movie since it takes a while to fetch from the remote camera
            # and we may be going to play it back in the browser, which will fetch the video in chunks
            tmpfile: str = os.path.join(
                self.tmpdir,
                f'{camera_id}_{sha256(filename.encode()).hexdigest()}'
                + os.path.splitext(filename)[1].lower(),
            )
            lock: Lock = _remote_movie_cache_locks.setdefault(tmpfile, Lock())
            async with lock:
                if not os.path.isfile(tmpfile):
                    resp = await remote.get_media_content(
                        camera_config, filename, media_type='movie'
                    )
                    if resp.error:
                        msg: str = (
                            'failed to download movie from '
                            f'{remote.pretty_camera_url(camera_config)}: {resp.error}'
                        )
                        self.finish_json({'error': msg})
                        return

                    await get_running_loop().run_in_executor(
                        None, _write_cache_file, tmpfile, resp.result
                    )

            # cached movie is complete, update the timestamp so it's not flushed
            mtime: float = os.stat(tmpfile).st_mtime
            os.utime(tmpfile, (time(), mtime))
            if self.names_the_file:
                self.pretty_filename = await self.remote_download_name(
                    camera_config, camera_id, filename
                )

            await StaticFileHandler.get(self, tmpfile, include_body=include_body)
            return

        # assuming simple mjpeg camera
        raise HTTPError(400, 'unknown operation')

    async def head(self, camera_id: str, filename: str) -> None:  # type: ignore[override]
        # StaticFileHandler.head() takes a single path, not the camera and the file
        await self.get(camera_id, filename, include_body=False)

    def on_finish(self) -> None:
        # delete any cached file older than an hour
        stale_time: float = time() - (60 * 60)
        try:
            if not os.path.isdir(self.tmpdir):
                return  # nothing cached yet

            for f in os.listdir(self.tmpdir):
                f = os.path.join(self.tmpdir, f)
                if os.path.isfile(f) and os.stat(f).st_atime <= stale_time:
                    os.remove(f)
        except Exception:
            logging.exception('could not delete temp file')

    def get_absolute_path(self, root, path):
        return path

    def validate_absolute_path(self, root, absolute_path):
        # as StaticFileHandler does, else opening the file ends with a 500
        if not os.path.isfile(absolute_path):
            raise HTTPError(404, 'no such movie')

        return absolute_path

    def get_content_type(self):
        return mediafiles.MOVIE_EXT_TYPE_MAPPING.get(
            os.path.splitext(self.absolute_path)[1][1:].lower(),
            'application/octet-stream',
        )


class MovieDownloadHandler(MoviePlaybackHandler):
    names_the_file = True

    def set_extra_headers(self, filename) -> None:
        if self.get_status() in (200, 304):
            self.set_header(
                'Content-Disposition',
                'attachment; filename=' + self.pretty_filename + ';',
            )
            self.set_header('Expires', '0')
