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

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from motioneye import settings


def parse_options(parser, args):
    parser.add_argument(
        '--no-verify',
        dest='verify',
        action='store_false',
        help="do not check the server's TLS certificate",
    )
    parser.add_argument('method', help='the HTTP method to use')
    parser.add_argument('url', help='the URL for the request')

    return parser.parse_args(args)


def main(parser, args):
    from motioneye import meyectl, utils

    options = parse_options(parser, args)

    meyectl.configure_logging('webhook')
    meyectl.configure_tornado()

    logging.debug('hello!')
    logging.debug(f'method = {options.method}')
    logging.debug(f'url = {options.url}')
    logging.debug(f'verify = {options.verify}')

    # some endpoints reject requests without a User-Agent with HTTP 403
    headers = {'User-Agent': 'motionEye'}
    parts = urllib.parse.urlparse(options.url)
    url = options.url
    data = None
    method = None  # GET
    # POST or PUT (#852), and a letter for how the query is sent: kept in the
    # URL (none), or as the body, as a form (f), json (j) or plain text (t)
    match = re.fullmatch(r'(POST|PUT)([fjt]?)', options.method)
    if match:
        method, body = match.groups()

        if body == '':
            headers['Content-Type'] = 'text/plain'
            data = b''

        elif body == 'f':  # form url-encoded
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            data = parts.query.encode()
            url = options.url.split('?')[0]

        elif body == 'j':  # json
            headers['Content-Type'] = 'application/json'
            data = urllib.parse.parse_qs(parts.query)
            data = {k: v[0] for (k, v) in list(data.items())}
            data = json.dumps(data).encode()
            url = options.url.split('?')[0]

        else:  # plain text, e.g. a state for openHAB's REST API
            headers['Content-Type'] = 'text/plain; charset=utf-8'
            # motionEye saves a space in the URL as "+", so "+" is a space here,
            # as for the json variant; a literal plus is typed as %2B
            data = urllib.parse.unquote_plus(parts.query).encode()
            url = options.url.split('?')[0]

    request = urllib.request.Request(url, data, headers=headers, method=method)
    try:
        utils.urlopen(
            request, timeout=settings.REMOTE_REQUEST_TIMEOUT, verify=options.verify
        )
        logging.debug('webhook successfully called')

    except Exception as e:
        logging.error(f'failed to call webhook: {e}')

    logging.debug('bye!')
