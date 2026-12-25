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

import json
import logging
from base64 import b64decode
from secrets import token_hex
from time import time

from tornado.concurrent import Future
from tornado.web import HTTPError, RequestHandler, StaticFileHandler

from motioneye import VERSION, apikeys, config, remote, template, utils
from motioneye.settings import NORMAL_SESSION_EXPIRY_HOURS
from motioneye.utils.authstate import verify_hmac_signature

__all__ = ('BaseHandler', 'ManifestHandler', 'NotFoundHandler', 'StaticHandler')

# Session expiry: 24 hours
_SESSION_EXPIRY_SECONDS: int = 86400

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self' http: https:; object-src 'none'; base-uri 'none'"
)

# In-memory session store for browser session authentication
# Format: session_id -> {'user': role, 'expires': timestamp}
_session_store: dict = {}


def session_expiry_seconds(user_type: str) -> int:
    if user_type == 'normal':
        return max(1, NORMAL_SESSION_EXPIRY_HOURS) * 3600
    return _SESSION_EXPIRY_SECONDS


def get_session_id(handler: RequestHandler):
    """Return the session id from the signed "user" cookie.

    Tornado rejects signed cookies older than 31 days by default, while the
    surveillance user session can last longer, so the cookie is accepted as
    long as the longest session lasts; the session store still checks the
    lifetime of each user type.
    """
    max_age_days = (
        max(session_expiry_seconds('admin'), session_expiry_seconds('normal')) / 86400
    )
    return handler.get_signed_cookie('user', max_age_days=max_age_days)


def create_session(user_type):
    """Create a secure session id with expiry."""
    session_id = token_hex(32)
    _session_store[session_id] = {
        'user': user_type,
        'expires': time() + session_expiry_seconds(user_type),
    }
    return session_id


def validate_session(session_id):
    """Validate a session id and return associated user type."""
    entry = _session_store.get(session_id)
    if not entry:
        return None
    if time() > entry['expires']:
        del _session_store[session_id]
        return None
    return entry['user']


def invalidate_session(session_id):
    """Invalidate a specific session."""
    _session_store.pop(session_id, None)


def invalidate_user_sessions(user_type):
    """Invalidate all sessions for a user type."""
    to_delete = [sid for sid, v in _session_store.items() if v.get('user') == user_type]
    for sid in to_delete:
        del _session_store[sid]


def _done() -> Future[None]:
    # nothing left to send: done, as the Future of Tornado's finish() would be
    done: Future[None] = Future()
    done.set_result(None)
    return done


# asks search engines to index and follow nothing that motionEye answers, errors
# included (#1244); unlike a robots.txt, this also takes indexed pages out
_ROBOTS_TAG = 'noindex, nofollow'


class BaseHandler(RequestHandler):
    # set once the request has been authenticated with an API key
    api_key_used: bool = False

    def get_all_arguments(self) -> dict:
        keys = list(self.request.arguments.keys())
        arguments = {key: self.get_argument(key) for key in keys}

        for key in self.request.files:
            files = self.request.files[key]
            if len(files) > 1:
                arguments[key] = files

            elif len(files) > 0:
                arguments[key] = files[0]

            else:
                continue

        # consider the json passed in body as well
        data = self.get_json()
        if data and isinstance(data, dict):
            arguments.update(data)

        return arguments

    def get_json(self):
        if not hasattr(self, '_json'):
            data = None
            # a request without a body has no JSON, whatever its Content-Type
            if self.request.body and self.request.headers.get(
                'Content-Type', ''
            ).startswith('application/json'):
                try:
                    data = json.loads(self.request.body)
                except ValueError:
                    raise HTTPError(400, 'invalid json body') from None

            self._json = data

        return self._json

    def get_argument(self, name, default=None, strip=True):
        def_ = {}
        argument = RequestHandler.get_argument(self, name, default=def_)
        if argument is def_:
            # try to find it in json body
            data = self.get_json()
            if data:
                argument = data.get(name, def_)

            if argument is def_:
                argument = default

        return argument

    def set_default_headers(self) -> None:
        self.set_header('X-Content-Type-Options', 'nosniff')
        self.set_header('X-Robots-Tag', _ROBOTS_TAG)

    def finish(self, chunk: str | bytes | dict | None = None) -> Future[None]:
        if not self._finished:
            return super().finish(chunk=chunk)

        logging.debug('Already finished')
        return _done()

    def render(self, template_name, content_type='text/html', **context):
        self.set_header('Content-Type', content_type)
        self.set_header('Content-Security-Policy', _CSP)

        context.setdefault('version', VERSION)

        content = template.render(template_name, **context)
        self.finish(content)

    def refuse_navigation(self) -> None:
        # the session cookie is SameSite=Lax, so it comes along when another site
        # links here: such a navigation asks for text/html, motionEye's own requests
        # do not, and a hub's neither; to HTTPS and localhost, browsers also
        # say so in Sec-Fetch-*
        headers = self.request.headers
        site = headers.get('Sec-Fetch-Site')
        if (
            headers.get('Sec-Fetch-Mode') == 'navigate'
            or (site is not None and site != 'same-origin')
            or 'text/html' in headers.get('Accept', '')
        ):
            raise HTTPError(403, 'this cannot be started by opening a link')

    def finish_json(self, data=None) -> None:
        if data is None:
            data = {}
        self.set_header('Content-Type', 'application/json')
        self.finish(json.dumps(data))

    def get_api_key(self) -> str | None:
        """Return the API key sent with the request, if any.

        Bearer is the usual way. The password of HTTP basic auth is accepted
        too, for clients that can send nothing else, such as the still image
        URL of a generic camera in Home Assistant; the user name is ignored.
        """

        header = self.request.headers.get('Authorization')
        if not isinstance(header, str):
            return None

        scheme, _, value = header.partition(' ')
        scheme = scheme.lower()
        value = value.strip()

        # Only keys count: a bearer token meant for something else, such as a
        # proxy in front of motionEye, leaves the request to its session.
        if scheme == 'bearer' and value.startswith(apikeys.TOKEN_PREFIX):
            return value

        if scheme == 'basic' and value:
            try:
                password = b64decode(value).decode('utf-8').partition(':')[2]

            except (ValueError, UnicodeDecodeError):
                return None

            if password.startswith(apikeys.TOKEN_PREFIX):
                return password

        return None

    def get_current_user(self):
        # Check for API key authentication (scripts and integrations). A key
        # that is sent but not valid is a failed login, with no fallback to
        # whatever cookie came with it.
        api_key = self.get_api_key()
        if api_key is not None:
            self.api_key_used = True
            return apikeys.verify(api_key)

        # Check for session-based authentication (via secure cookie)
        session_id = get_session_id(self)
        if session_id:
            try:
                session_id = (
                    session_id.decode() if isinstance(session_id, bytes) else session_id
                )
            except Exception:
                session_id = None

            if session_id:
                session_user = validate_session(session_id)
                if session_user in ['admin', 'normal']:
                    return session_user

        # Check for HMAC-based authentication (for remote requests)
        hmac_signature = self.request.headers.get('X-HMAC-Signature')
        timestamp = self.request.headers.get('X-Timestamp')
        nonce = self.request.headers.get('X-Nonce')

        if hmac_signature and timestamp and nonce:
            try:
                timestamp_int = int(timestamp)
                # Check timestamp is within 10 minutes
                if abs(time() - timestamp_int) > 600:  # 10 minutes
                    return None

                main_config = config.get_main()
                client_secret = main_config.get('@client_secret')
                if not client_secret:
                    return None

                # Reconstruct the request for signature verification
                method = self.request.method
                uri = self.request.uri
                body = self.request.body if self.request.body else None

                if verify_hmac_signature(
                    client_secret, method, uri, timestamp, nonce, hmac_signature, body
                ):
                    # HMAC auth is stateless - return 'peer' user type with no session
                    return 'peer'

            except (ValueError, TypeError):
                return None

        return None

    def _handle_request_exception(self, exception) -> None:
        try:
            if isinstance(exception, HTTPError):
                logging.error(str(exception))
                self.set_status(exception.status_code)
                self.finish_json(
                    {
                        'error': exception.log_message
                        or getattr(exception, 'reason', None)
                        or str(exception)
                    }
                )

            else:
                logging.exception(str(exception))
                self.set_status(500)
                self.finish_json({'error': 'internal server error'})

        except RuntimeError:
            pass  # nevermind

    def finish_failed_fetch(self, msg: str, code: int | None) -> None:
        """Answer that a file of a remote camera could not be fetched: 404 when its
        motionEye says that it is not there, 502 for anything else."""

        self.set_status(404 if code == 404 else 502)
        self.finish_json({'error': msg})

    async def remote_download_name(self, camera_config, camera_id, filename) -> str:
        """The name a movie or picture of a remote camera is downloaded as through this
        hub: after the camera, the folders and the file, as on the camera's own motionEye.

        This hub knows the remote camera's address but not its name: the name comes
        from the camera's motionEye, see remote.get_camera_name(). When it was never
        found out, the name starts with "Camera" and the number that the camera has
        on this hub.

        The camera is not asked when it is another hub that fetches the file through
        this one: that hub gives the file a name itself and does not use this one."""
        name = ''
        if self.current_user != 'peer':
            name = await remote.get_camera_name(camera_config)
        if name == '':
            name = f'Camera{camera_id}'

        return utils.download_name(name, filename)

    @staticmethod
    def peer_allowed():
        def decorator(func):
            func._peer_allowed = True
            return func

        return decorator

    @staticmethod
    def auth(admin=False, prompt=True, api_key=True):
        """Let only signed-in users through, only the admin with admin=True,
        and no API key with api_key=False."""

        def decorator(func):
            def wrapper(self, *args, **kwargs):
                _admin = self.get_argument('_admin', None) == 'true'

                user = self.current_user

                if user == 'peer':
                    if not getattr(func, '_peer_allowed', False):
                        self.set_header('Content-Type', 'application/json')
                        self.set_status(403)
                        self.finish_json({'error': 'unauthorized'})
                        # handlers await the methods they call
                        return _done()
                    return func(self, *args, **kwargs)

                if (user is None) or (user != 'admin' and (admin or _admin)):
                    self.set_header('Content-Type', 'application/json')
                    self.set_status(403)

                    self.finish_json({'error': 'unauthorized', 'prompt': prompt})
                    return _done()

                if not api_key and self.api_key_used:
                    self.set_status(403)
                    return self.finish_json(
                        {'error': 'this cannot be done with an API key'}
                    )

                return func(self, *args, **kwargs)

            return wrapper

        return decorator

    def get(self, *args, **kwargs):
        raise HTTPError(400, 'method not allowed')

    def post(self, *args, **kwargs):
        raise HTTPError(400, 'method not allowed')

    def head(self, *args, **kwargs):
        self.finish()


class NotFoundHandler(BaseHandler):
    def get(self, *args, **kwargs) -> None:
        raise HTTPError(404, 'not found')

    post = head = get


class StaticHandler(StaticFileHandler):
    # the files under /static/, which Tornado serves without BaseHandler
    def set_default_headers(self) -> None:
        self.set_header('X-Robots-Tag', _ROBOTS_TAG)


class ManifestHandler(BaseHandler):
    def get(self) -> None:
        self.set_header('Content-Type', 'application/manifest+json')
        self.set_header('Cache-Control', 'max-age=2592000')  # 30 days
        self.render('manifest.json')
