from __future__ import annotations

import unittest

from motioneye import utils


class DownloadNameTest(unittest.TestCase):
    """What a downloaded movie or picture is called on the user's computer.

    The name is made of the camera's name, the folders and the file name. By default a
    recording is stored as <date>/<time>, so without the folder the date is missing."""

    def assert_names(self, camera_name, names):
        for path, name in names.items():
            with self.subTest(path=path):
                self.assertEqual(name, utils.download_name(camera_name, path))

    def test_the_folders_go_between_the_camera_and_the_file_name(self):
        self.assert_names(
            'Camera1',
            {
                '2026-12-13/10-20-30.mp4': 'Camera1_2026-12-13_10-20-30.mp4',
                '2026-12-13/10-20-30.jpg': 'Camera1_2026-12-13_10-20-30.jpg',
                '2026/12/13/11-00-00.mp4': 'Camera1_2026_12_13_11-00-00.mp4',
                '12-00-00.mp4': 'Camera1_12-00-00.mp4',
                './2026-12-13//10-20-30.mp4': 'Camera1_2026-12-13_10-20-30.mp4',
            },
        )

    def test_a_date_that_the_file_name_has_already_is_not_written_twice(self):
        self.assert_names(
            'Camera1',
            {
                '2026-12-13/2026-12-13_10-20-30.mp4': 'Camera1_2026-12-13_10-20-30.mp4',
                '2026-12-13/2026-12-13 10-20-30.mp4': 'Camera1_2026-12-13 10-20-30.mp4',
                '2026/12/13/2026-12-13_10-20-30.mp4': 'Camera1_2026-12-13_10-20-30.mp4',
                # the date does not have to come first in the file name
                '2026-12-13/clip_2026-12-13_1.mp4': 'Camera1_clip_2026-12-13_1.mp4',
            },
        )

    def test_folders_stay_when_the_file_name_does_not_really_say_the_same(self):
        self.assert_names(
            'Camera1',
            {
                '2026/12/12/12-00-00.mp4': 'Camera1_2026_12_12_12-00-00.mp4',
                # the date is written in another way in the file name
                '2026-12-13/20261213-1020.mp4': 'Camera1_2026-12-13_20261213-1020.mp4',
                # the folder has a letter more than the file name
                'é2026-12-13/2026-12-13_1.mp4': 'Camera1_é2026-12-13_2026-12-13_1.mp4',
                # "mp4" is a folder here, not only the file's ending
                '2026-12-13/mp4/2026-12-13.mp4': 'Camera1_2026-12-13_mp4_2026-12-13.mp4',
            },
        )

    def test_short_folders_always_stay(self):
        # shorter than a date: the same digits can be in the file name by chance, as
        # when the day is also the hour (12), and the folder must not go missing
        self.assert_names(
            'Camera1',
            {
                '12/12-00-00.mp4': 'Camera1_12_12-00-00.mp4',
                '12-13/12-13-45.mp4': 'Camera1_12-13_12-13-45.mp4',
                '2026-12/2026-12-13_10.mp4': 'Camera1_2026-12_2026-12-13_10.mp4',
                'Cam/Camera_10-20-30.mp4': 'Camera1_Cam_Camera_10-20-30.mp4',
            },
        )

    def test_a_folder_named_after_the_camera_is_not_repeated(self):
        self.assert_names(
            'Front Door',
            {
                'Front Door/2026-12-13/10-20-30.mp4': 'Front Door_2026-12-13_10-20-30.mp4',
                'Front Door/10-20-30.mp4': 'Front Door_10-20-30.mp4',
                'Front Door/2026-12-13/2026-12-13_1.mp4': 'Front Door_2026-12-13_1.mp4',
                'Front/Door/10-20-30.mp4': 'Front Door_Front_Door_10-20-30.mp4',
            },
        )

    def test_the_name_fits_a_header(self):
        # the name is sent in an HTTP header; with a character that a header cannot
        # hold, the web server (Tornado) refuses to send it and the download fails
        self.assert_names(
            'Camera1',
            {
                'Вход/10-20-30.mp4': 'Camera1______10-20-30.mp4',
                'Gärten/10-20-30.mp4': 'Camera1_Gärten_10-20-30.mp4',
                'a\tb/10\r\n20.mp4': 'Camera1_a_b_10__20.mp4',
            },
        )

    def test_the_name_cannot_end_early_or_add_something_to_the_header(self):
        # in the header a ";" ends the name, and what follows would be read as more
        # settings for the download, e.g. another name
        self.assert_names(
            'a.exe; x="y"',
            {'2026-12-13/10-20-30.mp4': 'a.exe_ x=_y__2026-12-13_10-20-30.mp4'},
        )
        self.assert_names('Camera1', {'a;b/c"d\\e.mp4': 'Camera1_a_b_c_d_e.mp4'})

    def test_a_comma_does_not_stop_the_download(self):
        # Chrome and Edge take a comma in the header for the end of it, and refuse
        # the download ("multiple Content-Disposition headers")
        self.assert_names(
            'Camera1',
            {
                'Yard, back/10-20-30.mp4': 'Camera1_Yard_ back_10-20-30.mp4',
                '2026-12-13/a,b.mp4': 'Camera1_2026-12-13_a_b.mp4',
            },
        )


if __name__ == '__main__':
    unittest.main()
