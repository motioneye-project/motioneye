import unittest

from motioneye.utils.http import MjpegUrl, RtspUrl


class TestRTSP(unittest.TestCase):
    def test_url_construction(self):
        host = '102.170.91.135'
        scheme = 'rtsp'
        user = 'user1324'
        password = 'MyPassword1'
        test_data = {
            '_': '1589083749971',
            'scheme': scheme,
            'host': host,
            'port': '',
            'path': '/',
            'username': user,
            'password': password,
            'proto': 'netcam',
        }
        url_obj = RtspUrl.from_dict(test_data)
        self.assertEqual(host, url_obj.host)
        self.assertEqual(scheme, url_obj.scheme)
        self.assertEqual(user, url_obj.username)
        self.assertEqual(password, url_obj.password)
        self.assertEqual('554', url_obj.port)


class TestMjpeg(unittest.TestCase):
    def test_no_port_in_the_url_unless_one_is_given(self):
        # the dialog sends an empty port for a URL without one; the client then
        # takes the default of the scheme, which is not 80 for https
        camera = {'scheme': 'https', 'host': 'cam.example', 'port': '', 'path': '/v'}
        self.assertEqual('https://cam.example/v', str(MjpegUrl.from_dict(camera)))

        camera['scheme'] = 'http'
        self.assertEqual('http://cam.example/v', str(MjpegUrl.from_dict(camera)))

        camera['port'] = '8080'
        self.assertEqual('http://cam.example:8080/v', str(MjpegUrl.from_dict(camera)))

        self.assertEqual('http://127.0.0.1', str(MjpegUrl.from_dict({})))


if __name__ == '__main__':
    unittest.main()
