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

import fcntl
import logging
import os.path
import re
import stat
import struct
import subprocess
import sys

from motioneye import utils

_resolutions_cache: dict = {}
# kept when the device list is read again, as motion still uses the cameras then
_resolutions_before_motion: dict = {}
_ctrls_cache: dict = {}

_DEV_V4L_BY_ID = '/dev/v4l/by-id/'

# struct v4l2_capability (104 bytes): driver[16], card[32], bus_info[32], version,
# capabilities, device_caps, reserved[3]; VIDIOC_QUERYCAP = _IOR('V', 0, it)
_VIDIOC_QUERYCAP = 0x80685600
_V4L2_CAP_VIDEO_CAPTURE = 0x00000001
_V4L2_CAP_DEVICE_CAPS = 0x80000000


def find_v4l2_ctl():
    try:
        return utils.call_subprocess(['which', 'v4l2-ctl'])

    except subprocess.CalledProcessError:  # not found
        return None


def list_devices():
    global _resolutions_cache, _ctrls_cache

    logging.debug('listing V4L2 devices')
    output = ''

    try:
        output = utils.call_subprocess(
            ['v4l2-ctl', '--list-devices'],
            stderr=subprocess.PIPE,
            env=utils.libcamera_v4l2_env(),
        )

    except subprocess.CalledProcessError as e:
        logging.debug(f'v4l2-ctl error: {(e.stderr or "").strip()}')
        output = e.stdout or ''  # keep what it listed before failing

    except Exception as e:
        logging.debug(f'v4l2-ctl error: {e}')

    name = None
    bus = ''
    devices = []
    output = utils.make_str(output)
    for line in output.split('\n'):
        if line.startswith('\t'):
            device = line.strip()
            if not _is_capture_device(device, bus):
                logging.debug(f'skipping {name}: {device}, which captures no video')
                continue

            persistent_device = find_persistent_device(device)
            devices.append((device, persistent_device, name))

            logging.debug(f'found device {name}: {device}, {persistent_device}')

        else:
            name = line.split('(')[0].strip()
            bus = line.rsplit('(', 1)[-1].split(')')[0] if '(' in line else ''

    # clear the cache
    _resolutions_cache = {}
    _ctrls_cache = {}

    return devices


def _is_capture_device(device, bus):
    # e.g. a webcam's metadata node, a codec or an ISP node, or a media
    # controller, none of which motion can capture from (#2969)
    if not device.startswith('/dev/video'):
        return False

    # libcamera's V4L2 layer offers its camera as a capture device on each of the
    # camera's nodes, so these are not asked
    if bus.startswith('libcamera:'):
        return True

    if not sys.platform.startswith('linux'):
        return True  # the ioctl below is numbered as on Linux

    try:
        caps = _device_caps(device)

    except OSError as e:
        logging.debug(f'could not tell what {device} can do: {e}')
        return True  # offered as before

    return bool(caps & _V4L2_CAP_VIDEO_CAPTURE)


def _device_caps(device):
    # the capabilities of the node itself ("Device Caps" of v4l2-ctl --info), asked
    # here: a v4l2-ctl for each node took about a second with libcamera's layer
    fd = os.open(device, os.O_RDWR | os.O_NONBLOCK)
    try:
        answer = fcntl.ioctl(fd, _VIDIOC_QUERYCAP, bytes(104))

    finally:
        os.close(fd)

    caps, device_caps = struct.unpack_from('=II', answer, 84)
    return device_caps if caps & _V4L2_CAP_DEVICE_CAPS else caps


def list_resolutions(device):
    from motioneye import motionctl

    device = utils.make_str(device)

    if device in _resolutions_cache:
        return _resolutions_cache[device]

    resolutions = _read_resolutions(device)
    if not resolutions and device in _resolutions_before_motion:
        logging.debug(
            f'using the resolutions of device {device} read before motion started'
        )
        resolutions = _resolutions_before_motion[device]

    if not resolutions:
        logging.debug(f'no resolutions found for device {device}, using common values')

        # no resolution returned by v4l2-ctl call, add common default resolutions
        resolutions = utils.COMMON_RESOLUTIONS
        resolutions = [r for r in resolutions if motionctl.resolution_is_valid(*r)]
        resolutions = sorted(resolutions, key=lambda r: (r[0], r[1]))

    _resolutions_cache[device] = resolutions

    return resolutions


def read_resolutions_before_motion(devices):
    """Reads the resolutions of the cameras while motion is stopped: libcamera's V4L2
    layer cannot list them while motion uses a camera, so they are offered then
    instead of a common list."""

    for device in devices:
        device = utils.make_str(device)
        _resolutions_cache.pop(device, None)
        resolutions = _read_resolutions(device)
        if resolutions:
            _resolutions_before_motion[device] = resolutions


def _read_resolutions(device):
    # the valid resolutions that v4l2-ctl lists for the device, in order
    from motioneye import motionctl

    logging.debug(f'listing resolutions of device {device}...')

    resolutions = set()
    output = ''
    cmd = ['v4l2-ctl', '-d', device, '--list-formats-ext']
    logging.debug(f'running command "{" ".join(cmd)}"')

    try:
        output = utils.call_subprocess(
            cmd,
            stderr=subprocess.PIPE,
            env=utils.libcamera_v4l2_env(),
        )

    except Exception as e:
        logging.error(f'failed to list resolutions of device "{device}": {e}')

    output = utils.make_str(output)

    # the sizes listed, except for the ranges of a stepwise size
    pairs = [
        pair
        for line in output.split('\n')
        if 'stepwise' not in line.lower()
        for pair in re.findall(r'[0-9]+x[0-9]+', line)
    ]

    for pair in pairs:
        width, height = pair.split('x')
        width = int(width)
        height = int(height)

        if (width, height) in resolutions:
            continue  # duplicate resolution

        if width < 96 or height < 96:  # some reasonable minimal values
            continue

        if not motionctl.resolution_is_valid(width, height):
            continue

        resolutions.add((width, height))

        logging.debug(f'found resolution {width}x{height} for device {device}')

    return sorted(resolutions, key=lambda r: (r[0], r[1]))


def device_present(device):
    device = utils.make_str(device)

    try:
        st = os.stat(device)
        return stat.S_ISCHR(st.st_mode)

    except Exception:
        return False


def find_persistent_device(device):
    device = utils.make_str(device)

    try:
        devs_by_id = os.listdir(_DEV_V4L_BY_ID)

    except OSError:
        return device

    for p in devs_by_id:
        p = os.path.join(_DEV_V4L_BY_ID, p)
        if os.path.realpath(p) == device:
            return p

    return device


def list_ctrls(device):
    device = utils.make_str(device)

    if device in _ctrls_cache:
        return _ctrls_cache[device]

    output = ''
    cmd = ['v4l2-ctl', '-d', device, '--list-ctrls']
    logging.debug(f'running command "{" ".join(cmd)}"')

    try:
        output = utils.call_subprocess(
            cmd, stderr=subprocess.PIPE, env=utils.libcamera_v4l2_env()
        )

    except subprocess.CalledProcessError as e:
        logging.error(
            f'failed to list controls of device "{device}": {(e.stderr or "").strip()}'
        )
        output = e.stdout or ''  # keep what it listed before failing

    except Exception as e:
        logging.error(f'failed to list controls of device "{device}": {e}')

    controls = {}
    logging.debug(f'command output: "{output}"')
    output = utils.make_str(output)
    for line in output.split('\n'):
        if not line:
            continue

        match = re.match(r'^\s*(\w+)\s+([a-f0-9x\s]+)?\((\w+)\)\s*:\s*(.+)\s*', line)
        if not match:
            continue

        control, id_hex, ctrl_type, properties = match.groups()
        properties = dict(
            [v.split('=', 1) for v in properties.split(' ') if v.count('=')]
        )
        if ctrl_type == 'bool':
            # v4l2-ctl --list-ctrls gives no min/max for bool controls, so set them here
            properties.setdefault('min', '0')
            properties.setdefault('max', '1')

        # Motion matches controls by ID. We use ID because the driver's raw
        # name doesn't always match the name v4l2-ctl gives (e.g. driver:
        # "White Balance, Automatic" vs. v4l2-ctl: "white_balance_automatic")
        if id_hex:
            try:
                properties['control_id'] = f'ID{int(id_hex, 16):08d}'
            except ValueError:
                logging.warning(
                    f'could not parse v4l2 control id "{id_hex}" for "{control}"'
                )

        controls[control] = properties

    # don't cache an empty result, the cache has no expiry
    if controls:
        _ctrls_cache[device] = controls

    return controls
