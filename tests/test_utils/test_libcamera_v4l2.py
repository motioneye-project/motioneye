import fcntl
import os
import struct
import subprocess
import sys
import unittest
from shutil import rmtree
from tempfile import mkdtemp
from typing import ClassVar
from unittest.mock import patch

from motioneye import settings, utils
from motioneye.controls import v4l2ctl


class LibcameraV4l2EnvTest(unittest.TestCase):
    """motion and v4l2-ctl get libcamera's V4L2 layer preloaded, as with libcamerify."""

    def setUp(self):
        self.tmp = mkdtemp()
        self.addCleanup(rmtree, self.tmp)
        self.v4l2_compat = os.path.join(self.tmp, 'v4l2-compat.so')
        open(self.v4l2_compat, 'w').close()

        for patcher in (
            patch.dict(os.environ, clear=False),
            patch.object(utils, '_libcamera_v4l2_missing_reported', False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        os.environ.pop('LD_PRELOAD', None)

    def _env(self, path):
        with patch.object(settings, 'LIBCAMERA_V4L2', path):
            return utils.libcamera_v4l2_env()

    def test_not_set_inherits_motioneyes_environment(self):
        self.assertIsNone(self._env(None))

    def test_set_preloads_it_and_keeps_the_rest(self):
        os.environ['SOME_VARIABLE'] = 'kept'

        env = self._env(self.v4l2_compat)

        self.assertEqual(self.v4l2_compat, env['LD_PRELOAD'])
        self.assertEqual('kept', env['SOME_VARIABLE'])
        self.assertNotIn('LD_PRELOAD', os.environ)

    def test_added_to_other_preloaded_libraries(self):
        os.environ['LD_PRELOAD'] = '/usr/lib/a.so:/usr/lib/b.so'

        env = self._env(self.v4l2_compat)

        self.assertEqual(
            f'/usr/lib/a.so /usr/lib/b.so {self.v4l2_compat}', env['LD_PRELOAD']
        )

    def test_not_twice_when_motioneye_runs_under_libcamerify(self):
        preloaded = '/usr/libexec/aarch64-linux-gnu/libcamera/v4l2-compat.so'
        os.environ['LD_PRELOAD'] = preloaded

        self.assertEqual(preloaded, self._env(self.v4l2_compat)['LD_PRELOAD'])

    def test_a_missing_file_is_reported_once(self):
        missing = os.path.join(self.tmp, 'missing.so')
        with self.assertLogs(level='ERROR') as logs:
            self.assertIsNone(self._env(missing))
            self.assertIsNone(self._env(missing))

        self.assertEqual(
            [f'ERROR:root:libcamera_v4l2: {missing} not found, starting without it'],
            logs.output,
        )


class V4l2CtlEnvTest(unittest.TestCase):
    """The camera detection sees the cameras the way motion does."""

    def test_every_v4l2_ctl_call_gets_the_environment(self):
        env = {'LD_PRELOAD': '/v4l2-compat.so'}
        with (
            patch.object(utils, 'libcamera_v4l2_env', return_value=env),
            patch.object(utils, 'call_subprocess', return_value='') as call,
        ):
            v4l2ctl.list_devices()
            v4l2ctl._resolutions_cache.clear()
            v4l2ctl.list_resolutions('/dev/video0')
            v4l2ctl._ctrls_cache.clear()
            v4l2ctl.list_ctrls('/dev/video0')

        commands = [c.args[0] for c in call.call_args_list]
        self.assertEqual(3, len(commands))
        for c in call.call_args_list:
            with self.subTest(command=c.args[0]):
                self.assertIs(env, c.kwargs['env'])
                # libcamera logs to stderr, which must not end up in the parsed output
                self.assertEqual(subprocess.PIPE, c.kwargs['stderr'])


class V4l2CtlErrorTest(unittest.TestCase):
    """A failing v4l2-ctl call logs why and keeps what it printed before."""

    def setUp(self):
        v4l2ctl._ctrls_cache.clear()

    def test_list_devices_keeps_the_output_of_a_failed_call(self):
        error = subprocess.CalledProcessError(
            1,
            ['v4l2-ctl', '--list-devices'],
            output='USB Camera (usb-1):\n\t/dev/video0\n',
            stderr='Cannot open device /dev/video1\n',
        )
        with (
            patch.object(utils, 'call_subprocess', side_effect=error),
            patch.object(v4l2ctl, 'find_persistent_device', side_effect=lambda d: d),
            self.assertLogs(level='DEBUG') as logs,
        ):
            devices = v4l2ctl.list_devices()

        self.assertEqual([('/dev/video0', '/dev/video0', 'USB Camera')], devices)
        self.assertIn(
            'DEBUG:root:v4l2-ctl error: Cannot open device /dev/video1', logs.output
        )

    def test_list_devices_logs_a_missing_v4l2_ctl(self):
        error = FileNotFoundError(2, 'No such file or directory', 'v4l2-ctl')
        with (
            patch.object(utils, 'call_subprocess', side_effect=error),
            self.assertLogs(level='DEBUG') as logs,
        ):
            self.assertEqual([], v4l2ctl.list_devices())

        self.assertIn(f'DEBUG:root:v4l2-ctl error: {error}', logs.output)

    def test_list_ctrls_keeps_the_output_of_a_failed_call(self):
        error = subprocess.CalledProcessError(
            1,
            ['v4l2-ctl', '-d', '/dev/video0', '--list-ctrls'],
            output='                     brightness 0x00980900 (int)    : '
            'min=0 max=255 step=1 default=128 value=128\n',
            stderr='VIDIOC_QUERYCTRL: failed: Input/output error\n',
        )
        with (
            patch.object(utils, 'call_subprocess', side_effect=error),
            self.assertLogs(level='ERROR') as logs,
        ):
            controls = v4l2ctl.list_ctrls('/dev/video0')

        self.assertIn('brightness', controls)
        self.assertEqual(
            [
                (
                    'ERROR:root:failed to list controls of device "/dev/video0": '
                    'VIDIOC_QUERYCTRL: failed: Input/output error'
                )
            ],
            logs.output,
        )

    def test_list_resolutions_logs_why_it_failed(self):
        v4l2ctl._resolutions_cache.clear()
        error = OSError('v4l2-ctl not found')
        with (
            patch.object(utils, 'call_subprocess', side_effect=error),
            self.assertLogs(level='ERROR') as logs,
        ):
            v4l2ctl.list_resolutions('/dev/video0')

        self.assertEqual(
            [
                (
                    'ERROR:root:failed to list resolutions of device "/dev/video0": '
                    'v4l2-ctl not found'
                )
            ],
            logs.output,
        )


class V4l2CtlResolutionsTest(unittest.TestCase):
    """The resolutions come from the sizes that v4l2-ctl lists."""

    OUTPUT = (
        'ioctl: VIDIOC_ENUM_FMT\n'
        '\tType: Video Capture\n'
        '\n'
        "\t[0]: 'YUYV' (YUYV 4:2:2)\n"
        '\t\tSize: Discrete 640x480\n'
        '\t\t\tInterval: Discrete 0.033s (30.000 fps)\n'
        '\t\tSize: Discrete 1280x720\n'
        '\t\tSize: Discrete 160x120\n'
        '\t\tSize: Discrete 32x32\n'
        "\t[1]: 'MJPG' (Motion-JPEG, compressed)\n"
        '\t\tSize: Discrete 1280x720\n'
        '\t\tSize: Discrete 1918x1080\n'
        "\t[2]: 'YU12' (Planar YUV 4:2:0)\n"
        '\t\tSize: Stepwise 16x16 - 2592x1944 with step 2/2\n'
    )

    def setUp(self):
        v4l2ctl._resolutions_cache.clear()
        self.addCleanup(v4l2ctl._resolutions_cache.clear)

    def _list(self, output, device='/dev/video0'):
        with patch.object(utils, 'call_subprocess', return_value=output) as call:
            return v4l2ctl.list_resolutions(device), call

    def test_lists_the_valid_sizes_once_and_in_order(self):
        # 32x32 is too small and 1918x1080 not a multiple of 8
        resolutions, _ = self._list(self.OUTPUT)

        self.assertEqual([(160, 120), (640, 480), (1280, 720)], resolutions)

    def test_the_range_of_a_stepwise_size_is_left_out(self):
        resolutions, _ = self._list(
            '\t\tSize: Stepwise 16x16 - 2592x1944 with step 2/2\n'
        )
        v4l2ctl._resolutions_cache.clear()
        common, _ = self._list('')

        # nothing found, so the common resolutions are offered
        self.assertNotIn((2592, 1944), resolutions)
        self.assertEqual(common, resolutions)

    def test_the_device_is_one_argument_without_a_shell(self):
        device = '/dev/v4l/by-id/usb-Cam $(x)'
        _, call = self._list(self.OUTPUT, device=device)

        self.assertEqual(
            ['v4l2-ctl', '-d', device, '--list-formats-ext'], call.call_args.args[0]
        )
        self.assertFalse(call.call_args.kwargs.get('shell', False))

    def test_a_failing_v4l2_ctl_is_logged(self):
        # v4l2-ctl's own exit status is no longer ignored, as only grep's had to be
        call_subprocess = utils.call_subprocess

        def fail(cmd, **kwargs):
            return call_subprocess(['sh', '-c', 'exit 1'], **kwargs)

        with (
            patch.object(utils, 'call_subprocess', side_effect=fail),
            self.assertLogs(level='ERROR') as logs,
        ):
            resolutions = v4l2ctl.list_resolutions('/dev/video0')

        self.assertIn(
            'failed to list resolutions of device "/dev/video0"', logs.output[0]
        )
        v4l2ctl._resolutions_cache.clear()
        self.assertEqual(self._list('')[0], resolutions)


class V4l2CtlResolutionsBeforeMotionTest(unittest.TestCase):
    """Through libcamera's V4L2 layer, a camera that motion uses lists no sizes, so
    the ones read before motion started are offered."""

    BUSY = ''  # what v4l2-ctl prints then
    FREE = '\t\tSize: Discrete 640x480\n\t\tSize: Discrete 1280x720\n'

    def setUp(self):
        for cache in (v4l2ctl._resolutions_cache, v4l2ctl._resolutions_before_motion):
            cache.clear()
            self.addCleanup(cache.clear)

    def _call(self, function, *args, output):
        with patch.object(utils, 'call_subprocess', return_value=output):
            return function(*args)

    def _read_before_motion(self):
        self._call(
            v4l2ctl.read_resolutions_before_motion, ['/dev/video0'], output=self.FREE
        )

    def test_a_camera_in_use_gets_the_resolutions_read_before(self):
        self._read_before_motion()

        resolutions = self._call(
            v4l2ctl.list_resolutions, '/dev/video0', output=self.BUSY
        )

        self.assertEqual([(640, 480), (1280, 720)], resolutions)

    def test_they_are_kept_when_the_devices_are_listed_again(self):
        self._read_before_motion()
        self._call(v4l2ctl.list_devices, output=self.BUSY)

        resolutions = self._call(
            v4l2ctl.list_resolutions, '/dev/video0', output=self.BUSY
        )

        self.assertEqual([(640, 480), (1280, 720)], resolutions)

    def test_reading_them_replaces_a_cached_common_list(self):
        common = self._call(v4l2ctl.list_resolutions, '/dev/video0', output=self.BUSY)

        self._read_before_motion()
        resolutions = self._call(
            v4l2ctl.list_resolutions, '/dev/video0', output=self.BUSY
        )

        self.assertNotEqual(common, resolutions)
        self.assertEqual([(640, 480), (1280, 720)], resolutions)

    def test_sizes_listed_now_come_first(self):
        self._read_before_motion()

        resolutions = self._call(
            v4l2ctl.list_resolutions,
            '/dev/video0',
            output='\t\tSize: Discrete 320x240\n',
        )

        self.assertEqual([(320, 240)], resolutions)

    def test_a_camera_without_sizes_keeps_the_common_list(self):
        self._call(
            v4l2ctl.read_resolutions_before_motion, ['/dev/video0'], output=self.BUSY
        )
        common = self._call(v4l2ctl.list_resolutions, '/dev/video1', output=self.BUSY)

        resolutions = self._call(
            v4l2ctl.list_resolutions, '/dev/video0', output=self.BUSY
        )

        self.assertEqual(common, resolutions)


_CAPTURE = 0x00000001  # V4L2_CAP_VIDEO_CAPTURE
_CAPTURE_MPLANE = 0x00001000
_OUTPUT_MPLANE = 0x00002000
_META_CAPTURE = 0x00800000
_DEVICE_CAPS = 0x80000000


def _querycap(caps, device_caps):
    # what VIDIOC_QUERYCAP answers: driver, card, bus_info, version, the caps
    return struct.pack('=16s32s32sIII12x', b'uvcvideo', b'', b'', 0, caps, device_caps)


class V4l2CtlCaptureDevicesTest(unittest.TestCase):
    """Only the device nodes that capture video are offered (#2969)."""

    LIST = (
        'USB Camera: USB Camera (usb-0000:01:00.0-1.2):\n'
        '\t/dev/video0\n\t/dev/video1\n\t/dev/media0\n\n'
        'pispbe (platform:1000880000.pisp_be):\n'
        '\t/dev/video20\n\t/dev/video31\n\n'
    )
    CAPS: ClassVar[dict[str, int]] = {
        '/dev/video0': _CAPTURE,
        '/dev/video1': _META_CAPTURE,
        '/dev/video20': _OUTPUT_MPLANE,
        '/dev/video31': _CAPTURE_MPLANE,
    }

    def _devices(self, caps, listed=LIST):
        with (
            patch.object(utils, 'call_subprocess', return_value=listed),
            patch.object(v4l2ctl, '_device_caps', side_effect=caps) as asked,
            patch.object(v4l2ctl, 'find_persistent_device', side_effect=lambda d: d),
            patch.object(sys, 'platform', 'linux'),
        ):
            devices = v4l2ctl.list_devices()

        return devices, [c.args[0] for c in asked.call_args_list]

    def test_only_capture_nodes_are_listed(self):
        devices, asked = self._devices(self.CAPS.get)

        self.assertEqual(
            [('/dev/video0', '/dev/video0', 'USB Camera: USB Camera')], devices
        )
        self.assertNotIn('/dev/media0', asked)  # a media controller is not asked

    def test_a_node_that_cannot_be_asked_is_offered(self):
        def caps(device):
            raise PermissionError(13, 'Permission denied')

        devices, _ = self._devices(caps)

        self.assertEqual(
            ['/dev/video0', '/dev/video1', '/dev/video20', '/dev/video31'],
            [d[0] for d in devices],
        )

    def test_the_nodes_of_a_libcamera_camera_are_offered_without_asking(self):
        # through libcamera's V4L2 layer, as listed on a Raspberry Pi 5
        listed = (
            '/base/axi/pcie@1000120000/rp1/i (libcamera:0):\n'
            '\t/dev/video0\n\t/dev/video1\n\n'
            'rp1-cfe (platform:1f00110000.csi):\n\t/dev/video7\n\t/dev/media0\n\n'
        )

        devices, asked = self._devices({'/dev/video7': _META_CAPTURE}.get, listed)

        self.assertEqual(['/dev/video0', '/dev/video1'], [d[0] for d in devices])
        self.assertEqual(['/dev/video7'], asked)

    def test_the_device_caps_of_the_node_are_read(self):
        def ioctl(fd, request, arg):
            self.assertEqual(0x80685600, request)  # VIDIOC_QUERYCAP
            return _querycap(_DEVICE_CAPS | _CAPTURE | _META_CAPTURE, _META_CAPTURE)

        with (
            patch.object(os, 'open', return_value=42) as opened,
            patch.object(os, 'close') as closed,
            patch.object(fcntl, 'ioctl', side_effect=ioctl),
        ):
            caps = v4l2ctl._device_caps('/dev/video1')

        self.assertEqual(_META_CAPTURE, caps)  # the node's own, not the device's
        self.assertEqual('/dev/video1', opened.call_args.args[0])
        closed.assert_called_once_with(42)

    def test_a_driver_without_device_caps_gives_its_capabilities(self):
        with (
            patch.object(os, 'open', return_value=42),
            patch.object(os, 'close'),
            patch.object(fcntl, 'ioctl', return_value=_querycap(_CAPTURE, 0)),
        ):
            self.assertEqual(_CAPTURE, v4l2ctl._device_caps('/dev/video0'))


if __name__ == '__main__':
    unittest.main()
