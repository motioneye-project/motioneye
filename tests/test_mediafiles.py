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

import asyncio
import multiprocessing
import os
import struct
import unittest
import weakref
from datetime import datetime
from errno import EMFILE
from io import BytesIO, StringIO
from multiprocessing.connection import Connection
from multiprocessing.reduction import ForkingPickler
from pathlib import Path
from shutil import rmtree
from signal import SIG_IGN, SIGKILL, SIGTERM, signal
from tempfile import TemporaryDirectory, mkdtemp
from time import sleep, time
from typing import ClassVar
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from tornado.testing import AsyncTestCase, gen_test
from tornado.web import HTTPError

from motioneye import mediafiles
from motioneye.mediafiles import _list_media_files


class TestMediaFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Create a temporary directory structure for testing."""
        cls.test_dir = mkdtemp()

        # Create some subdirectories (like date-based groups)
        # Also create nested subdirectories to test recursion
        date1 = os.path.join(cls.test_dir, '2024-01-01')
        date2 = os.path.join(cls.test_dir, '2024-01-02')
        nested1 = os.path.join(cls.test_dir, 'level1_dir')
        nested2 = os.path.join(nested1, 'level2_dir')
        nested3 = os.path.join(nested2, 'level3_dir')
        os.makedirs(date1)
        os.makedirs(date2)
        os.makedirs(nested3)

        # Create movie files at various levels
        cls.movie_files = [
            os.path.join(cls.test_dir, 'root_movie1.mp4'),
            os.path.join(cls.test_dir, 'root_movie2.avi'),
            os.path.join(date1, 'movie3.mp4'),
            os.path.join(date1, 'movie4.mkv'),
            os.path.join(date2, 'movie5.mp4'),
            os.path.join(nested1, 'level1_movie.mp4'),
            os.path.join(nested2, 'level2_movie.mp4'),
            os.path.join(nested3, 'level3_movie.mp4'),
        ]

        # Create picture files at various levels
        cls.picture_files = [
            os.path.join(cls.test_dir, 'root_picture1.jpg'),
            os.path.join(date1, 'picture2.jpg'),
            os.path.join(date2, 'picture3.jpg'),
            os.path.join(nested1, 'level1_picture.jpg'),
        ]

        # Create files that should be ignored
        cls.ignored_files = [
            os.path.join(cls.test_dir, '.hidden'),
            os.path.join(cls.test_dir, 'lastsnap.jpg'),
            os.path.join(date1, '.dotfile'),
        ]

        # Create non-media files that should also be ignored
        cls.non_media_files = [
            os.path.join(cls.test_dir, 'readme.txt'),
            os.path.join(cls.test_dir, 'debug.log'),
            os.path.join(date1, 'notes.txt'),
            os.path.join(nested1, 'config.log'),
            os.path.join(nested2, 'info.txt'),
        ]

        all_files = (
            cls.movie_files
            + cls.picture_files
            + cls.ignored_files
            + cls.non_media_files
        )
        for f in all_files:
            Path(f).touch()

    @classmethod
    def tearDownClass(cls):
        """Clean up temporary files and directories."""
        if os.path.exists(cls.test_dir):
            rmtree(cls.test_dir)

    def test_list_media_files_recursive_all_files(self):
        """Test that _list_media_files returns all regular files recursively when no sub_path is given."""
        # Pass all extensions to find all files
        all_exts = ['.mp4', '.avi', '.mkv', '.jpg']
        result = _list_media_files(self.test_dir, all_exts)

        # Extract just the file paths from the result tuples
        result_paths = sorted([path for path, st in result])

        # Should find all non-ignored files
        expected_files = sorted(self.movie_files + self.picture_files)
        self.assertEqual(result_paths, expected_files)

    def test_list_media_files_return_structure(self):
        """Test that _list_media_files returns tuples with (path, stat)."""
        all_exts = ['.mp4', '.avi', '.mkv', '.jpg']

        # Test default behavior (with_stat=True by default)
        result = _list_media_files(self.test_dir, all_exts)
        for item in result:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            path, st = item
            self.assertTrue(os.path.isfile(path))
            self.assertIsNotNone(st)
            self.assertTrue(hasattr(st, 'st_mtime'))  # Check it's a stat object
            self.assertTrue(hasattr(st, 'st_size'))

        # Test with_stat=False
        result_no_stat = _list_media_files(self.test_dir, all_exts, with_stat=False)
        for item in result_no_stat:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            path, st = item
            self.assertTrue(os.path.isfile(path))
            self.assertIsNone(st)  # stat should be None when with_stat=False

    def test_list_media_files_filter_by_movie_extensions(self):
        """Test listing movie files with correct extensions."""
        movie_exts = ['.mp4', '.avi', '.mkv']
        result = _list_media_files(self.test_dir, movie_exts)

        # Extract just the file paths
        result_paths = sorted([path for path, st in result])

        # Should find only movie files
        expected_files = sorted(self.movie_files)
        self.assertEqual(result_paths, expected_files)

    def test_list_media_files_filter_by_picture_extensions(self):
        """Test listing picture files with correct extensions."""
        picture_exts = ['.jpg']
        result = _list_media_files(self.test_dir, picture_exts)

        # Extract just the file paths
        result_paths = sorted([path for path, st in result])

        # Should find only picture files
        expected_files = sorted(self.picture_files)
        self.assertEqual(result_paths, expected_files)

    def test_list_media_files_non_recursive_with_sub_path(self):
        """Test listing media files with a sub_path (non-recursive)."""
        movie_exts = ['.mp4', '.avi', '.mkv']
        # Test with a specific date sub_path
        result = _list_media_files(self.test_dir, movie_exts, sub_path='2024-01-01')

        result_paths = sorted([path for path, st in result])

        # Should only find files in the 2024-01-01 directory (not in subdirectories of it)
        expected_files = sorted(
            [f for f in self.movie_files if os.path.dirname(f).endswith('2024-01-01')]
        )
        self.assertEqual(result_paths, expected_files)

    def test_list_media_files_ungrouped_sub_path(self):
        """Test listing media files with 'ungrouped' sub_path."""
        movie_exts = ['.mp4', '.avi', '.mkv']
        # 'ungrouped' should translate to empty string sub_path
        result = _list_media_files(self.test_dir, movie_exts, sub_path='ungrouped')

        result_paths = sorted([path for path, st in result])

        # Should find files in the root directory only (not in subdirectories)
        expected_files = sorted(
            [f for f in self.movie_files if os.path.dirname(f) == self.test_dir]
        )
        self.assertEqual(result_paths, expected_files)

    def test_list_media_files_nonexistent_sub_path(self):
        """Test listing media files with a non-existent sub_path."""
        movie_exts = ['.mp4', '.avi', '.mkv']
        result = _list_media_files(self.test_dir, movie_exts, sub_path='nonexistent')

        # Should return empty list
        self.assertEqual(len(result), 0)

    def test_list_media_files_empty_directory(self):
        """Test _list_media_files on an empty directory."""
        # Create a new empty directory for this test
        empty_dir = mkdtemp()
        try:
            all_exts = ['.mp4', '.avi', '.mkv', '.jpg']
            result = _list_media_files(empty_dir, all_exts)
            self.assertEqual(len(result), 0)
        finally:
            rmtree(empty_dir)

    def test_list_media_files_performance_with_many_files(self):
        """Test that the optimized version can handle many files efficiently."""
        # Create a temporary directory for this test
        perf_test_dir = mkdtemp()
        try:
            num_files = 1000
            for i in range(num_files):
                Path(os.path.join(perf_test_dir, f'movie{i}.mp4')).touch()

            # Measure time to list all files
            start_time = time()
            result = _list_media_files(perf_test_dir, ['.mp4'])
            elapsed_time = time() - start_time

            # Should find all files
            self.assertEqual(len(result), num_files)

            # Should complete in reasonable time (< 1 second for 1000 files)
            # This is a loose check - the real benefit is seen with tens of thousands of files
            self.assertLess(elapsed_time, 1.0)
        finally:
            rmtree(perf_test_dir)

    def test_list_media_files_deep_recursion(self):
        """Test that _list_media_files recurses into deeply nested subdirectories."""
        # List all movie files recursively with stat
        result = _list_media_files(self.test_dir, ['.mp4', '.avi', '.mkv'])
        result_paths = sorted([path for path, st in result])
        expected_files = sorted(self.movie_files)
        self.assertEqual(result_paths, expected_files)

        # Test that with_stat parameter is propagated during recursion
        result_no_stat = _list_media_files(
            self.test_dir, ['.mp4', '.avi', '.mkv'], with_stat=False
        )
        self.assertGreater(len(result_no_stat), 0)
        # All should have None as stat when with_stat=False
        for path, st in result_no_stat:
            self.assertIsNone(st)

    def test_list_media_files_no_recursion_with_sub_path_filter(self):
        """Test that _list_media_files does not recurse when sub_path is provided."""
        # List files in level1_dir with sub_path filter (should not recurse into level2_dir)
        result = _list_media_files(
            self.test_dir, ['.mp4', '.avi', '.mkv', '.jpg'], sub_path='level1_dir'
        )
        result_paths = sorted([path for path, st in result])

        # Should find only files directly in level1_dir, not in nested subdirectories
        expected_files = sorted(
            [
                f
                for f in self.movie_files + self.picture_files
                if os.path.basename(os.path.dirname(f)) == 'level1_dir'
            ]
        )
        self.assertEqual(result_paths, expected_files)

        # Test with_stat=False works correctly with sub_path
        result_no_stat = _list_media_files(
            self.test_dir,
            ['.mp4', '.avi', '.mkv'],
            sub_path='2024-01-01',
            with_stat=False,
        )
        self.assertGreater(len(result_no_stat), 0)
        for path, st in result_no_stat:
            self.assertIsNone(st)
            self.assertIn('2024-01-01', path)

        # Should find only files directly in level1_dir, not in nested subdirectories
        expected_files = sorted(
            [
                f
                for f in self.movie_files + self.picture_files
                if os.path.basename(os.path.dirname(f)) == 'level1_dir'
            ]
        )
        self.assertEqual(result_paths, expected_files)


class TestMediaFilesPathValidation(unittest.TestCase):
    """Tests verifying that path validation (traversal, absolute, dir escape) is enforced in mediafiles functions."""

    @classmethod
    def setUpClass(cls):
        cls._target_dir = mkdtemp()
        cls._outside_dir = mkdtemp()
        os.symlink(cls._outside_dir, os.path.join(cls._target_dir, 'escape'))
        cls._camera_config = {
            'target_dir': cls._target_dir,
            'framerate': 2,
            'pre_capture': 2,
        }

    @classmethod
    def tearDownClass(cls):
        rmtree(cls._target_dir, ignore_errors=True)
        rmtree(cls._outside_dir, ignore_errors=True)

    # Traversal inputs: each contains '..' as a path component.
    _FILENAME_TRAVERSALS: ClassVar[list[str]] = [
        '../etc/passwd',
        '../../etc/passwd',
        'subdir/../../../etc/passwd',
        '../secret.jpg',
    ]
    _SUBDIR_TRAVERSALS: ClassVar[list[str]] = [
        '..',
        '../group',
        'subdir/..',
        'subdir/../../other',
    ]

    # Absolute path inputs: each starts with '/'.
    _FILENAME_ABSOLUTES: ClassVar[list[str]] = ['/etc/passwd', '/mnt/secret.jpg']
    _SUBDIR_ABSOLUTES: ClassVar[list[str]] = ['/etc', '/root/.ssh', '/var/log']

    # Camera dir escape inputs: use the 'escape' symlink.
    _FILENAME_ESCAPES: ClassVar[list[str]] = [
        'escape/secret.jpg',
        'escape/subdir/file.mp4',
    ]
    _SUBDIR_ESCAPES: ClassVar[list[str]] = ['escape', 'escape/subdir']

    def _assert_raises_traversal(self, fn, *args, **kwargs):
        with self.assertRaises(Exception) as ctx:
            fn(*args, **kwargs)
        self.assertIn('Path traversal', str(ctx.exception))

    def _assert_raises_absolute_path(self, fn, *args, **kwargs):
        with self.assertRaises(Exception) as ctx:
            fn(*args, **kwargs)
        self.assertIn('Absolute path', str(ctx.exception))

    def _assert_raises_dir_escape(self, fn, *args, **kwargs):
        with self.assertRaises(Exception) as ctx:
            fn(*args, **kwargs)
        self.assertIn('escapes camera directory', str(ctx.exception))

    # --- make_movie_preview ---

    def test_make_movie_preview_rejects_traversal(self):
        for path in self._FILENAME_TRAVERSALS:
            with self.subTest(path=path):
                self._assert_raises_traversal(
                    mediafiles.make_movie_preview, self._camera_config, path
                )

    def test_make_movie_preview_rejects_absolute_path(self):
        for path in self._FILENAME_ABSOLUTES:
            with self.subTest(path=path):
                self._assert_raises_absolute_path(
                    mediafiles.make_movie_preview, self._camera_config, path
                )

    def test_make_movie_preview_reconstructs_absolute_path(self):
        # a valid relative path is joined back onto target_dir for ffmpeg
        rel_path = 'group/movie.mp4'
        expected_full = os.path.join(self._camera_config['target_dir'], rel_path)
        captured = {}

        def fake_call_subprocess(cmd, **kwargs):
            captured['cmd'] = cmd
            return ''

        with (
            patch('motioneye.mediafiles.get_movie_duration_seconds', return_value=10.0),
            patch('motioneye.utils.call_subprocess', side_effect=fake_call_subprocess),
        ):
            # the thumbnail is never actually written, so it returns None, but
            # the ffmpeg command must reference the reconstructed absolute path
            mediafiles.make_movie_preview(self._camera_config, rel_path)

        self.assertIn('cmd', captured)
        self.assertIn(expected_full, ' '.join(captured['cmd']))

    def test_make_movie_preview_rejects_dir_escape(self):
        for path in self._FILENAME_ESCAPES:
            with self.subTest(path=path):
                self._assert_raises_dir_escape(
                    mediafiles.make_movie_preview, self._camera_config, path
                )

    # --- list_media ---

    def test_list_media_rejects_traversal(self):
        for prefix in self._SUBDIR_TRAVERSALS:
            with self.subTest(prefix=prefix):
                self._assert_raises_traversal(
                    mediafiles.list_media,
                    self._camera_config,
                    'picture',
                    prefix=prefix,
                )

    def test_list_media_rejects_absolute_path(self):
        for prefix in self._SUBDIR_ABSOLUTES:
            with self.subTest(prefix=prefix):
                self._assert_raises_absolute_path(
                    mediafiles.list_media,
                    self._camera_config,
                    'picture',
                    prefix=prefix,
                )

    def test_list_media_rejects_dir_escape(self):
        for prefix in self._SUBDIR_ESCAPES:
            with self.subTest(prefix=prefix):
                self._assert_raises_dir_escape(
                    mediafiles.list_media,
                    self._camera_config,
                    'picture',
                    prefix=prefix,
                )

    # --- get_media_path ---

    def test_get_media_path_rejects_traversal(self):
        for path in self._FILENAME_TRAVERSALS:
            with self.subTest(path=path):
                self._assert_raises_traversal(
                    mediafiles.get_media_path, self._camera_config, path
                )

    def test_get_media_path_rejects_absolute_path(self):
        for path in self._FILENAME_ABSOLUTES:
            with self.subTest(path=path):
                self._assert_raises_absolute_path(
                    mediafiles.get_media_path, self._camera_config, path
                )

    def test_get_media_path_rejects_dir_escape(self):
        for path in self._FILENAME_ESCAPES:
            with self.subTest(path=path):
                self._assert_raises_dir_escape(
                    mediafiles.get_media_path, self._camera_config, path
                )

    # --- get_media_content ---

    def test_get_media_content_rejects_traversal(self):
        for path in self._FILENAME_TRAVERSALS:
            with self.subTest(path=path):
                self._assert_raises_traversal(
                    mediafiles.get_media_content,
                    self._camera_config,
                    path,
                )

    def test_get_media_content_rejects_absolute_path(self):
        for path in self._FILENAME_ABSOLUTES:
            with self.subTest(path=path):
                self._assert_raises_absolute_path(
                    mediafiles.get_media_content,
                    self._camera_config,
                    path,
                )

    def test_get_media_content_rejects_dir_escape(self):
        for path in self._FILENAME_ESCAPES:
            with self.subTest(path=path):
                self._assert_raises_dir_escape(
                    mediafiles.get_media_content,
                    self._camera_config,
                    path,
                )

    # --- get_zipped_content ---

    def test_get_zipped_content_rejects_traversal(self):
        for group in self._SUBDIR_TRAVERSALS:
            with self.subTest(group=group):
                self._assert_raises_traversal(
                    mediafiles.get_zipped_content,
                    self._camera_config,
                    'picture',
                    group,
                )

    def test_get_zipped_content_rejects_absolute_path(self):
        for group in self._SUBDIR_ABSOLUTES:
            with self.subTest(group=group):
                self._assert_raises_absolute_path(
                    mediafiles.get_zipped_content,
                    self._camera_config,
                    'picture',
                    group,
                )

    def test_get_zipped_content_rejects_dir_escape(self):
        for group in self._SUBDIR_ESCAPES:
            with self.subTest(group=group):
                self._assert_raises_dir_escape(
                    mediafiles.get_zipped_content,
                    self._camera_config,
                    'picture',
                    group,
                )

    # --- make_timelapse_movie ---

    def test_make_timelapse_movie_rejects_traversal(self):
        for group in self._SUBDIR_TRAVERSALS:
            with self.subTest(group=group):
                self._assert_raises_traversal(
                    mediafiles.make_timelapse_movie,
                    self._camera_config,
                    2,
                    1,
                    group,
                )

    def test_make_timelapse_movie_rejects_absolute_path(self):
        for group in self._SUBDIR_ABSOLUTES:
            with self.subTest(group=group):
                self._assert_raises_absolute_path(
                    mediafiles.make_timelapse_movie,
                    self._camera_config,
                    2,
                    1,
                    group,
                )

    def test_make_timelapse_movie_rejects_dir_escape(self):
        for group in self._SUBDIR_ESCAPES:
            with self.subTest(group=group):
                self._assert_raises_dir_escape(
                    mediafiles.make_timelapse_movie,
                    self._camera_config,
                    2,
                    1,
                    group,
                )

    # --- get_media_preview ---

    def test_get_media_preview_rejects_traversal(self):
        for path in self._FILENAME_TRAVERSALS:
            with self.subTest(path=path):
                self._assert_raises_traversal(
                    mediafiles.get_media_preview,
                    self._camera_config,
                    path,
                    'picture',
                    None,
                    None,
                )

    def test_get_media_preview_rejects_absolute_path(self):
        for path in self._FILENAME_ABSOLUTES:
            with self.subTest(path=path):
                self._assert_raises_absolute_path(
                    mediafiles.get_media_preview,
                    self._camera_config,
                    path,
                    'picture',
                    None,
                    None,
                )

    def test_get_media_preview_rejects_dir_escape(self):
        for path in self._FILENAME_ESCAPES:
            with self.subTest(path=path):
                self._assert_raises_dir_escape(
                    mediafiles.get_media_preview,
                    self._camera_config,
                    path,
                    'picture',
                    None,
                    None,
                )

    # --- del_media_content ---

    def test_del_media_content_rejects_traversal(self):
        for path in self._FILENAME_TRAVERSALS:
            with self.subTest(path=path):
                self._assert_raises_traversal(
                    mediafiles.del_media_content,
                    self._camera_config,
                    path,
                )

    def test_del_media_content_rejects_absolute_path(self):
        for path in self._FILENAME_ABSOLUTES:
            with self.subTest(path=path):
                self._assert_raises_absolute_path(
                    mediafiles.del_media_content,
                    self._camera_config,
                    path,
                )

    def test_del_media_content_rejects_dir_escape(self):
        for path in self._FILENAME_ESCAPES:
            with self.subTest(path=path):
                self._assert_raises_dir_escape(
                    mediafiles.del_media_content,
                    self._camera_config,
                    path,
                )

    # --- del_media_group ---

    def test_del_media_group_rejects_traversal(self):
        for group in self._SUBDIR_TRAVERSALS:
            with self.subTest(group=group):
                self._assert_raises_traversal(
                    mediafiles.del_media_group,
                    self._camera_config,
                    group,
                    'picture',
                )

    def test_del_media_group_rejects_absolute_path(self):
        for group in self._SUBDIR_ABSOLUTES:
            with self.subTest(group=group):
                self._assert_raises_absolute_path(
                    mediafiles.del_media_group,
                    self._camera_config,
                    group,
                    'picture',
                )

    def test_del_media_group_rejects_dir_escape(self):
        for group in self._SUBDIR_ESCAPES:
            with self.subTest(group=group):
                self._assert_raises_dir_escape(
                    mediafiles.del_media_group,
                    self._camera_config,
                    group,
                    'picture',
                )


class TestMediaExtensionValidation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target_dir = tmp.name
        self.camera_config = {'target_dir': self.target_dir}

    def _file(self, name, data=b'data'):
        path = Path(self.target_dir, name)
        path.write_bytes(data)
        return path

    def test_validate_media_ext_accepts_the_matching_extensions(self):
        accepted = [
            ('a.jpg', 'picture'),
            ('A.JPG', 'picture'),
            ('2024-01-01/a.jpg', 'picture'),
            ('a.MP4', 'movie'),
            ('a.jpg', 'media'),
            ('a.mp4', 'media'),
            ('a.jpg',),
        ] + [(f'a{ext}', 'movie') for ext in mediafiles._MOVIE_EXTS]
        for args in accepted:
            with self.subTest(args=args):
                mediafiles.validate_media_ext(*args)

    def test_validate_media_ext_rejects_other_extensions(self):
        rejected = [
            ('a.mp4', 'picture'),
            ('a.png', 'picture'),
            ('a.jpg.html', 'picture'),
            ('a.jpg.thumb', 'picture'),
            ('jpg', 'picture'),
            ('', 'picture'),
            ('a.jpg', 'movie'),
            ('a.mp4.thumb', 'movie'),
            ('a.txt', 'movie'),
            ('a.webp', 'media'),
            ('a.thumb', 'media'),
            ('a.webp',),
            ('motion.conf',),
        ]
        for args in rejected:
            with self.subTest(args=args):
                with self.assertRaises(HTTPError) as error:
                    mediafiles.validate_media_ext(*args)

                self.assertEqual(403, error.exception.status_code)
                self.assertEqual('Unsupported file type', error.exception.reason)

    def test_validate_media_ext_names_the_media_type_in_the_message(self):
        for media_type in ('picture', 'movie', 'media'):
            with self.subTest(media_type=media_type):
                with self.assertRaises(HTTPError) as error:
                    mediafiles.validate_media_ext('a.txt', media_type)

                self.assertEqual(
                    f'"a.txt" is not a {media_type} file', error.exception.log_message
                )

    def test_file_functions_refuse_the_wrong_type_and_leave_the_files(self):
        photo = self._file('photo.jpg')
        clip = self._file('clip.mp4')
        note = self._file('note.txt')
        config = self.camera_config
        calls = [
            (mediafiles.get_media_content, (config, 'note.txt')),
            (mediafiles.get_media_content, (config, 'clip.mp4')),
            (mediafiles.get_media_path, (config, 'note.txt')),
            (mediafiles.get_media_path, (config, 'photo.jpg')),
            (mediafiles.get_media_preview, (config, 'note.txt', 'picture')),
            (mediafiles.get_media_preview, (config, 'clip.mp4', 'picture')),
            (mediafiles.get_media_preview, (config, 'photo.jpg', 'movie')),
            (mediafiles.del_media_content, (config, 'note.txt')),
            (mediafiles.del_media_content, (config, 'clip.mp4', 'picture')),
            (mediafiles.del_media_content, (config, 'photo.jpg', 'movie')),
        ]
        for function, args in calls:
            with self.subTest(function=function.__name__, args=args[1:]):
                with self.assertRaises(HTTPError) as error:
                    function(*args)

                self.assertEqual(403, error.exception.status_code)

        for path in (photo, clip, note):
            self.assertEqual(b'data', path.read_bytes())

    def test_file_functions_serve_the_matching_type(self):
        self._file('photo.jpg', b'jpeg data')
        clip = self._file('clip.MP4')

        self.assertEqual(
            b'jpeg data', mediafiles.get_media_content(self.camera_config, 'photo.jpg')
        )
        self.assertEqual(
            b'jpeg data',
            mediafiles.get_media_preview(self.camera_config, 'photo.jpg', 'picture'),
        )
        self.assertEqual(
            str(clip), mediafiles.get_media_path(self.camera_config, 'clip.MP4')
        )

    def test_del_media_content_deletes_the_matching_type(self):
        photo = self._file('photo.jpg')
        clip = self._file('clip.mp4')
        other = self._file('other.jpg')

        mediafiles.del_media_content(self.camera_config, 'photo.jpg', 'picture')
        mediafiles.del_media_content(self.camera_config, 'clip.mp4', 'movie')

        self.assertFalse(photo.exists())
        self.assertFalse(clip.exists())
        self.assertTrue(other.exists())

    def test_del_media_content_without_a_type_accepts_pictures_and_movies(self):
        photo = self._file('photo.jpg')
        clip = self._file('clip.mkv')

        mediafiles.del_media_content(self.camera_config, 'photo.jpg')
        mediafiles.del_media_content(self.camera_config, 'clip.mkv')

        self.assertFalse(photo.exists())
        self.assertFalse(clip.exists())


class TestTimelapseMovie(AsyncTestCase):
    """A timelapse that fails to start must not block the next one (#1081)."""

    def setUp(self):
        super().setUp()
        self.target_dir = mkdtemp()
        self.addCleanup(rmtree, self.target_dir, ignore_errors=True)
        media_path = patch.object(mediafiles.settings, 'MEDIA_PATH', self.target_dir)
        media_path.start()
        self.addCleanup(media_path.stop)
        state = patch.multiple(
            mediafiles,
            _timelapse_process=None,
            _timelapse_data=None,
            _timelapse_camera_id=None,
        )
        state.start()
        self.addCleanup(state.stop)

    def _camera_config(self, camera_id):
        return {
            '@id': camera_id,
            'target_dir': self.target_dir,
            'movie_codec': 'mp4:h264',
        }

    @gen_test(timeout=30)
    async def test_ffmpeg_that_cannot_start_ends_the_timelapse(self):
        group = os.path.join(self.target_dir, '2024-01-01')
        os.mkdir(group)
        for i in range(5):
            path = os.path.join(group, f'{i}.jpg')
            Path(path).touch()
            os.utime(path, (1000 + i * 10, 1000 + i * 10))

        camera_config = self._camera_config(1)
        no_ffmpeg = patch.object(
            mediafiles.subprocess, 'Popen', side_effect=FileNotFoundError('ffmpeg')
        )
        with no_ffmpeg as ffmpeg, self.assertLogs(level='ERROR'):
            mediafiles.make_timelapse_movie(camera_config, 20, 10, '2024-01-01')
            for _ in range(100):
                await asyncio.sleep(0.1)
                if mediafiles.check_timelapse_movie()['progress'] == -1:
                    break

        self.assertEqual(
            {'progress': -1, 'data': None}, mediafiles.check_timelapse_movie()
        )
        # the movie is made under a name that cannot be guessed
        movie = os.path.basename(ffmpeg.call_args.args[0][-1])
        self.assertRegex(movie, r'^\.[0-9a-f]{32}\.')

    def test_a_new_timelapse_drops_the_previous_movie_and_takes_the_slot(self):
        mediafiles._timelapse_camera_id = 2
        mediafiles._timelapse_data = b'movie of camera 2'
        listing = MagicMock(spec=['start', 'is_alive', 'pid', 'progress'])
        listing.is_alive.return_value = True

        with (
            patch.object(mediafiles.multiprocessing, 'Process', return_value=listing),
            patch.object(mediafiles, 'IOLoop'),  # no polling after the first look
        ):
            mediafiles.make_timelapse_movie(self._camera_config(1), 20, 10, '')

        self.assertIsNone(mediafiles._timelapse_data)
        self.assertEqual(
            {'progress': -1, 'data': None}, mediafiles.check_timelapse_movie(2)
        )
        self.assertEqual(
            {'progress': 0, 'data': None}, mediafiles.check_timelapse_movie(1)
        )

    def test_a_start_that_fails_leaves_no_movie_to_the_new_camera(self):
        # the previous movie goes before the slot changes camera
        mediafiles._timelapse_camera_id = 2
        mediafiles._timelapse_data = b'movie of camera 2'
        no_pipe = patch.object(
            mediafiles.multiprocessing,
            'Pipe',
            side_effect=OSError(EMFILE, 'Too many open files'),
        )

        with no_pipe, self.assertRaises(OSError):
            mediafiles.make_timelapse_movie(self._camera_config(1), 20, 10, '')

        self.assertEqual(
            {'progress': -1, 'data': None}, mediafiles.check_timelapse_movie(1)
        )


class TestPreparedFilesPerCamera(AsyncTestCase):
    """Prepared files and the timelapse belong to the camera they were made for."""

    def setUp(self):
        super().setUp()
        state = patch.multiple(
            mediafiles,
            _prepared_files={},
            _timelapse_process=None,
            _timelapse_data=None,
            _timelapse_camera_id=None,
        )
        state.start()
        self.addCleanup(state.stop)

    def test_a_key_is_random_and_only_good_for_its_camera(self):
        key = mediafiles.set_prepared_cache(2, b'zip')

        self.assertRegex(key, '^[0-9a-f]{64}$')
        self.assertNotEqual(key, mediafiles.set_prepared_cache(2, b'zip'))
        self.assertIsNone(mediafiles.get_prepared_cache(1, key))
        self.assertEqual(b'zip', mediafiles.get_prepared_cache(2, key))
        self.assertIsNone(mediafiles.get_prepared_cache(2, key))  # used up

    def test_a_run_ending_after_the_cameras_are_forgotten_goes_to_no_camera(self):
        running = MagicMock(spec=['poll', 'progress'])
        running.poll.return_value = None
        running.progress = 0.5
        mediafiles._timelapse_process = running
        mediafiles._timelapse_camera_id = 2
        mediafiles._prepared_files[(1, 'key')] = b'zip'

        mediafiles.forget_cameras()
        # then the run ends, as _poll_movie_process ends it
        mediafiles._timelapse_process = None
        mediafiles._timelapse_data = b'movie of the removed camera'

        self.assertEqual({}, mediafiles._prepared_files)
        self.assertEqual(
            {'progress': -1, 'data': None}, mediafiles.check_timelapse_movie(2)
        )


def _ends_without_a_zip(pipe, target_dir, exts, sub_path):
    os._exit(1)  # as when killed


def _never_ends(pipe, target_dir, exts, sub_path):
    signal(SIGTERM, SIG_IGN)  # the server's processes catch it and go on
    sleep(60)


def _ends_well_without_a_zip(pipe, target_dir, exts, sub_path):
    pipe.close()  # as when the zip was refused for its size


def _sends_half_a_zip(pipe, target_dir, exts, sub_path):
    os.write(pipe.fileno(), b'half')
    os.kill(os.getpid(), SIGKILL)  # killed while the zip goes out


# what the two zip processes below wait for; not an event: setting one waits
# for a zip process that was killed while it waited
_zip_goes_on = None


def _sends_a_zip_when_told(pipe, target_dir, exts, sub_path):
    if not _zip_goes_on.acquire(timeout=10):
        os._exit(1)

    os.write(pipe.fileno(), b'zip')
    pipe.close()


def _sends_a_zip_in_two_parts(pipe, target_dir, exts, sub_path):
    os.write(pipe.fileno(), b'first')
    if not _zip_goes_on.acquire(timeout=10):
        os._exit(1)

    os.write(pipe.fileno(), b', second')
    pipe.close()


class TestZip(AsyncTestCase):
    def setUp(self):
        super().setUp()
        self.media_path = mkdtemp()
        self.addCleanup(rmtree, self.media_path, ignore_errors=True)
        media_path = patch.object(mediafiles.settings, 'MEDIA_PATH', self.media_path)
        media_path.start()
        self.addCleanup(media_path.stop)

    def _camera_dir(self, name):
        target_dir = mkdtemp()
        self.addCleanup(rmtree, target_dir, ignore_errors=True)
        os.mkdir(os.path.join(target_dir, 'g'))
        Path(target_dir, 'g', name).write_bytes(name.encode())
        return target_dir

    def _zip(self, target_dir, memory=None):
        # the files of the zip, nothing (b'') if it was refused, or None if it failed
        parent_pipe, child_pipe = multiprocessing.Pipe(duplex=False)
        self.addCleanup(parent_pipe.close)
        try:
            with patch.object(mediafiles, '_memory_available', return_value=memory):
                mediafiles._do_zip(
                    child_pipe, target_dir, mediafiles._PICTURE_EXTS, 'g'
                )

        except SystemExit as e:
            self.assertEqual(1, e.code)
            return None

        finally:
            self.assertTrue(child_pipe.closed)

        with open(parent_pipe.fileno(), 'rb', closefd=False) as f:
            data = f.read()

        if not data:  # refused for its size
            return data

        self.assertEqual(b'PK', data[:2])  # the zip as it is, with nothing around it
        with ZipFile(BytesIO(data)) as f:
            return {name: f.read(name) for name in f.namelist()}

    def test_zips_made_at_the_same_time_do_not_share_a_file(self):
        mine, other = self._camera_dir('mine.jpg'), self._camera_dir('other.jpg')
        zips = {}
        write = ZipFile.write

        def write_while_another_zip_is_made(zip_file, *args, **kwargs):
            if not zips:
                self.assertEqual([], os.listdir(self.media_path))  # no name to find
                zips['other'] = None
                zips['other'] = self._zip(other)

            return write(zip_file, *args, **kwargs)

        with patch.object(ZipFile, 'write', write_while_another_zip_is_made):
            zips['mine'] = self._zip(mine)

        self.assertEqual({'g/mine.jpg': b'mine.jpg'}, zips['mine'])
        self.assertEqual({'g/other.jpg': b'other.jpg'}, zips['other'])
        self.assertEqual([], os.listdir(self.media_path))  # and nothing left behind

    def test_a_zip_that_cannot_fit_twice_in_the_free_memory_is_refused(self):
        target_dir = self._camera_dir('12345.jpg')  # 9 bytes

        self.assertEqual({'g/12345.jpg': b'12345.jpg'}, self._zip(target_dir, 18))
        with self.assertLogs(level='ERROR'):
            # it ends well with no zip, and not badly: so that the user is told why
            self.assertEqual(b'', self._zip(target_dir, 17))

    def test_a_zip_that_cannot_be_made_ends_badly(self):
        with (
            patch.object(ZipFile, 'write', side_effect=OSError('no memory')),
            self.assertLogs(level='ERROR'),
        ):
            # and not well, as a refused one: the user is told that it failed
            self.assertIsNone(self._zip(self._camera_dir('a.jpg')))

    def test_a_zip_that_cannot_go_out_ends_badly(self):
        parent_pipe, child_pipe = multiprocessing.Pipe(duplex=False)
        parent_pipe.close()  # nobody takes the zip

        with (
            patch.object(mediafiles, '_memory_available', return_value=None),
            self.assertLogs(level='ERROR'),
            self.assertRaises(SystemExit) as ended,
        ):
            mediafiles._do_zip(
                child_pipe, self._camera_dir('a.jpg'), mediafiles._PICTURE_EXTS, 'g'
            )

        self.assertEqual(1, ended.exception.code)
        self.assertTrue(child_pipe.closed)

    def test_a_signal_while_the_zip_goes_out_does_not_cut_it_short(self):
        target_dir = self._camera_dir('a.jpg')
        # more than a pipe holds, so the zip process waits to be read
        big = os.urandom(300_000)
        Path(target_dir, 'g', 'big.jpg').write_bytes(big)
        # the server's processes catch SIGTERM and go on: their write ends early
        self.addCleanup(signal, SIGTERM, signal(SIGTERM, lambda *args: None))
        fork = multiprocessing.get_context('fork')  # the zip process needs the handler
        parent_pipe, child_pipe = fork.Pipe(duplex=False)
        self.addCleanup(parent_pipe.close)
        process = fork.Process(
            target=mediafiles._do_zip,
            args=(child_pipe, target_dir, mediafiles._PICTURE_EXTS, 'g'),
        )
        process.start()
        self.addCleanup(process.kill)
        child_pipe.close()

        data = b''
        while chunk := os.read(parent_pipe.fileno(), 4096):
            data += chunk
            os.kill(process.pid, SIGTERM)

        process.join(10)
        self.assertEqual(0, process.exitcode)  # ended well: it is all of the zip
        with ZipFile(BytesIO(data)) as f:
            self.assertEqual(big, f.read('g/big.jpg'))

    @staticmethod
    def _files(files):
        def read(path, *args):
            if files.get(path) is None:
                raise FileNotFoundError(path)

            if isinstance(files[path], Exception):
                raise files[path]

            return StringIO(files[path])

        return patch.object(mediafiles, 'open', read, create=True)

    def test_the_free_memory_counts_swap_on_disk_but_not_zram(self):
        meminfo = 'MemTotal:  400 kB\nMemAvailable:  100 kB\nSwapFree:  90 kB\n'
        swaps = (
            'Filename  Type  Size  Used  Priority\n'
            '/dev/zram0  partition  50  10  100\n'
            '/var/swap  file  70  20  -2\n'
        )
        files = {'/proc/meminfo': meminfo, '/proc/swaps': swaps}

        with self._files(files):
            self.assertEqual(150 * 1024, mediafiles._memory_available())

            files['/proc/swaps'] = None
            self.assertEqual(100 * 1024, mediafiles._memory_available())

            for unknown in ('MemTotal:  400 kB\n', None):  # then nothing is refused
                files['/proc/meminfo'] = unknown
                self.assertIsNone(mediafiles._memory_available())

    def test_the_free_memory_is_at_most_what_a_memory_limit_leaves(self):
        machine = 1000 * 1024 + 100 * 1024  # available, and free swap on disk

        def available(cgroup, groups):
            files = {
                '/proc/meminfo': 'MemAvailable:  1000 kB\n',
                '/proc/swaps': 'Filename Type Size Used Priority\n/swap file 100 0 -2\n',
                '/proc/self/cgroup': cgroup,
            }
            for path, group in groups.items():
                for name, text in group.items():
                    files[f'/sys/fs/cgroup{path}/memory.{name}'] = text

            with self._files(files):
                return mediafiles._memory_available()

        service = '0::/system.slice/motioneye.service\n'
        limited = {
            'max': '500000\n',
            'current': '300000\n',
            'stat': 'anon 200000\nactive_file 50000\ninactive_file 30000\n'
            'slab_reclaimable 20000\n',
        }
        # the caches do not count as used, and the swap on disk is room as well
        self.assertEqual(
            300000 + 102400,
            available(service, {'/system.slice/motioneye.service': limited}),
        )

        for swap, room in (
            ('0', 0),
            ('50000', 30000),
            ('500000', 102400),  # more than the machine has
            ('max', 102400),
        ):
            with self.subTest(swap_limit=swap):
                group = dict(limited, **{'swap.max': swap, 'swap.current': '20000'})
                self.assertEqual(
                    300000 + room,
                    available(service, {'/system.slice/motioneye.service': group}),
                )

        with self.subTest('the limit of a group above counts as well'):
            above = dict(limited, max='250000', current='200000')
            groups = {
                '/system.slice/motioneye.service': limited,
                '/system.slice': above,
            }
            self.assertEqual(150000 + 102400, available(service, groups))

        with self.subTest('the swap limit of a group above counts as well'):
            groups = {
                '/system.slice/motioneye.service': limited,
                '/system.slice': {'swap.max': '0', 'swap.current': '0'},
            }
            self.assertEqual(300000, available(service, groups))

        with self.subTest('a container sees its limit at the top'):
            top = dict(limited, max='300000', current='100000')
            self.assertEqual(300000 + 102400, available('0::/\n', {'': top}))

        with self.subTest('more in use than the limit allows'):
            group = dict(limited, max='100000')
            self.assertEqual(
                102400, available(service, {'/system.slice/motioneye.service': group})
            )

        # no limit, or one that can't be read: the machine's figure, as without all this
        for name, cgroup, group in (
            ('no limit', service, dict(limited, max='max\n')),
            ('no figures', service, {'max': '500000'}),
            ('garbage', service, dict(limited, current='?')),
            ('no cache figures', service, dict(limited, stat='anon 200000\n')),
            ('cgroup v1', '5:memory:/system.slice/motioneye.service\n', limited),
            ('unknown', None, limited),
            ('not UTF-8', UnicodeDecodeError('utf-8', b'\xe9', 0, 1, 'bad'), limited),
        ):
            with self.subTest(name):
                groups = {'/system.slice/motioneye.service': group}
                self.assertEqual(machine, available(cgroup, groups))

        with self.subTest('a group outside of what this process sees'):
            outside = '/../system.slice/motioneye.service'
            self.assertEqual(machine, available(f'0::{outside}\n', {outside: limited}))

    @gen_test(timeout=30)
    async def test_a_refused_zip_comes_back_as_nothing(self):
        camera_config = {'target_dir': self._camera_dir('a.jpg')}

        fork = multiprocessing.get_context('fork')  # the zip process needs the patch
        with (
            patch.object(mediafiles, 'multiprocessing', fork),
            patch.object(mediafiles, '_memory_available', return_value=1),
        ):
            data = await mediafiles.get_zipped_content(camera_config, 'picture', 'g')

        self.assertEqual(b'', data)  # and not None, which is a zip that failed

    @gen_test(timeout=30)
    async def test_the_zip_comes_back_from_its_process(self):
        target_dir = self._camera_dir('a.jpg')
        # more than a pipe holds: it comes in several parts
        big = os.urandom(300_000)
        Path(target_dir, 'g', 'big.jpg').write_bytes(big)

        # forked, as the server does
        fork = multiprocessing.get_context('fork')
        with patch.object(mediafiles, 'multiprocessing', fork):
            zipped = mediafiles.get_zipped_content(
                {'target_dir': target_dir}, 'picture', 'g'
            )

        data = await zipped
        self.assertEqual(b'PK', data[:2])  # the zip as it is, with nothing around it
        with ZipFile(BytesIO(data)) as f:
            self.assertEqual(['g/a.jpg', 'g/big.jpg'], sorted(f.namelist()))
            self.assertEqual(big, f.read('g/big.jpg'))

        # and goes with its request, not with some later garbage collection
        gone = weakref.ref(zipped)
        del zipped
        await asyncio.sleep(0)  # lets the step that woke this test finish
        self.assertIsNone(gone())

    @gen_test(timeout=30)
    async def test_a_look_at_the_pipe_before_the_zip_comes_does_not_wait(self):
        global _zip_goes_on
        fork = multiprocessing.get_context('fork')  # the zip process needs it
        _zip_goes_on = fork.Semaphore(0)
        add_handler = self.io_loop.add_handler
        handlers = []

        def recorded(fd, handler, events):
            handlers.append((fd, handler))
            add_handler(fd, handler, events)

        with (
            patch.object(mediafiles, 'multiprocessing', fork),
            patch.object(mediafiles, '_do_zip', _sends_a_zip_when_told),
            patch.object(self.io_loop, 'add_handler', recorded),
        ):
            zipped = mediafiles.get_zipped_content(
                {'target_dir': self._camera_dir('a.jpg')}, 'picture', 'g'
            )

        fd, handler = handlers[0]
        # waiting here would be for the zip process, which waits for what comes next
        handler(fd, self.io_loop.READ)
        _zip_goes_on.release()
        self.assertEqual(b'zip', await zipped)

    @gen_test(timeout=30)
    async def test_the_server_goes_on_while_a_zip_comes_in(self):
        global _zip_goes_on
        fork = multiprocessing.get_context('fork')  # the zip process needs it
        _zip_goes_on = fork.Semaphore(0)
        read = os.read

        def read_and_tell_when_the_server_goes_on(fd, size):
            chunk = read(fd, size)
            if chunk == b'first':
                # runs only if the server isn't held up until the rest has come
                self.io_loop.add_callback(_zip_goes_on.release)

            return chunk

        with (
            patch.object(mediafiles, 'multiprocessing', fork),
            patch.object(mediafiles, '_do_zip', _sends_a_zip_in_two_parts),
            patch.object(mediafiles.os, 'read', read_and_tell_when_the_server_goes_on),
        ):
            data = await mediafiles.get_zipped_content(
                {'target_dir': self._camera_dir('a.jpg')}, 'picture', 'g'
            )

        self.assertEqual(b'first, second', data)

    @gen_test(timeout=10)  # not the ZIP_TIMEOUT of 500 s
    async def test_a_zip_process_that_dies_is_noticed_at_once(self):
        camera_config = {'target_dir': self._camera_dir('a.jpg')}

        with (
            patch.object(mediafiles, '_do_zip', _ends_without_a_zip),
            self.assertLogs(level='ERROR'),
        ):
            data = await mediafiles.get_zipped_content(camera_config, 'picture', 'g')

        self.assertIsNone(data)

    @gen_test(timeout=20)
    async def test_a_zip_that_takes_too_long_is_stopped(self):
        camera_config = {'target_dir': self._camera_dir('a.jpg')}
        new_process = multiprocessing.Process
        processes = []
        # whatever the outcome: a zip process left behind would hold up the end of the test run
        self.addCleanup(lambda: [process.kill() for process in processes])

        def recorded(*args, **kwargs):
            processes.append(new_process(*args, **kwargs))
            return processes[-1]

        with (
            patch.object(mediafiles, '_do_zip', _never_ends),
            patch.object(mediafiles.multiprocessing, 'Process', recorded),
            patch.object(mediafiles.settings, 'ZIP_TIMEOUT', 1),
            self.assertLogs(level='ERROR'),
        ):
            data = await mediafiles.get_zipped_content(camera_config, 'picture', 'g')

        self.assertIsNone(data)
        processes[0].join(10)
        self.assertEqual(-SIGKILL, processes[0].exitcode)  # SIGTERM didn't end it

    @gen_test(timeout=10)
    async def test_a_zip_that_arrives_in_part_is_no_zip(self):
        camera_config = {'target_dir': self._camera_dir('a.jpg')}

        with (
            patch.object(mediafiles, '_do_zip', _sends_half_a_zip),
            self.assertLogs(level='ERROR') as logs,
        ):
            data = await mediafiles.get_zipped_content(camera_config, 'picture', 'g')

        self.assertIsNone(data)
        self.assertIn('zip process ended with code -9', logs.output[0])

    @gen_test(timeout=30)
    async def test_a_zip_that_cannot_be_made_is_not_taken_for_a_refused_one(self):
        fork = multiprocessing.get_context('fork')  # the zip process needs the patch
        with (
            patch.object(mediafiles, 'multiprocessing', fork),
            patch.object(ZipFile, 'write', side_effect=OSError('no memory')),
            self.assertLogs(level='ERROR'),
        ):
            data = await mediafiles.get_zipped_content(
                {'target_dir': self._camera_dir('a.jpg')}, 'picture', 'g'
            )

        self.assertIsNone(data)  # and not b'', which is a zip refused for its size

    @gen_test(timeout=10)
    async def test_a_zip_process_that_ends_well_with_nothing_has_said_why(self):
        camera_config = {'target_dir': self._camera_dir('a.jpg')}

        with (
            patch.object(mediafiles, '_do_zip', _ends_well_without_a_zip),
            patch.object(mediafiles.logging, 'error') as error,
        ):
            data = await mediafiles.get_zipped_content(camera_config, 'picture', 'g')

        self.assertEqual(b'', data)
        error.assert_not_called()  # the refusal: no second line for it

    @gen_test(timeout=30)
    async def test_a_zip_that_cannot_be_taken_in_ends_its_process(self):
        target_dir = self._camera_dir('a.jpg')
        # more than a pipe holds, so the zip process waits to be read
        Path(target_dir, 'g', 'big.jpg').write_bytes(os.urandom(300_000))
        fork = multiprocessing.get_context('fork')  # forked, as the server does
        new_process = fork.Process
        processes = []
        # whatever the outcome: a zip process left behind would hold up the end of the test run
        self.addCleanup(lambda: [process.kill() for process in processes])

        def recorded(*args, **kwargs):
            processes.append(new_process(*args, **kwargs))
            return processes[-1]

        with (
            patch.object(mediafiles, 'multiprocessing', fork),
            patch.object(fork, 'Process', recorded),
            patch.object(mediafiles.os, 'read', side_effect=MemoryError),
            self.assertLogs(level='ERROR') as logs,
        ):
            data = await mediafiles.get_zipped_content(
                {'target_dir': target_dir}, 'picture', 'g'
            )

        self.assertIsNone(data)
        # once, and not at every look at the pipe from then on
        self.assertEqual(1, len(logs.output))
        self.assertIn('failed to receive the zip data', logs.output[0])
        processes[0].join(10)
        self.assertEqual(-SIGKILL, processes[0].exitcode)


class TestRemoveOlderFiles(unittest.TestCase):
    _CLOUD_INFO: ClassVar[dict] = {
        'camera_id': 1,
        'service_name': 'test',
        'cloud_dir': '/cloud',
    }

    def setUp(self):
        # in a parent directory, to check that it is kept as well
        self.parent_dir = mkdtemp()
        self.target_dir = os.path.join(self.parent_dir, 'Camera1')
        os.mkdir(self.target_dir)
        self.now = time()
        self.moment = datetime.fromtimestamp(self.now - 3 * 86400)

    def tearDown(self):
        rmtree(self.parent_dir, ignore_errors=True)

    def _file(self, rel_path, age_days):
        path = os.path.join(self.target_dir, rel_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).touch()
        mtime = self.now - age_days * 86400
        os.utime(path, (mtime, mtime))

    def _remove(self, exts, cloud_info=None):
        with patch('motioneye.mediafiles.uploadservices.clean_cloud') as clean_cloud:
            mediafiles._remove_older_files(
                self.target_dir, self.moment, cloud_info or {}, exts
            )

        return clean_cloud

    def _files(self):
        return sorted(
            os.path.relpath(os.path.join(root, name), self.target_dir)
            for root, _dirs, names in os.walk(self.target_dir)
            for name in names
        )

    def test_removes_old_files_and_keeps_new_ones(self):
        self._file('2024-01-01/old.jpg', 4)
        self._file('2024-01-01/new.jpg', 2)

        self._remove(['.jpg'])

        self.assertEqual(self._files(), [os.path.join('2024-01-01', 'new.jpg')])

    def test_removes_emptied_folders_but_not_the_target_dir(self):
        self._file('old0.jpg', 4)
        self._file('2024-01-01/old1.jpg', 5)
        self._file('2024-01-02/old2.jpg', 4)
        # a is already gone when its turn comes: removing a/b takes it along
        self._file('a/old4.jpg', 4)
        self._file('a/b/old3.jpg', 4)

        self._remove(['.jpg'])

        self.assertEqual(self._files(), [])
        self.assertEqual(os.listdir(self.target_dir), [])
        self.assertEqual(os.listdir(self.parent_dir), ['Camera1'])

    def test_removes_left_over_thumbs(self):
        # a movie preview made later than the movie keeps a newer timestamp
        self._file('2024-01-01/old.mp4', 4)
        self._file('2024-01-01/old.mp4.thumb', 2)

        self._remove(['.mp4', '.thumb'])

        self.assertEqual(self._files(), [])

    def test_keeps_folders_with_other_files(self):
        self._file('2024-01-01/old.jpg', 4)
        self._file('2024-01-01/notes.txt', 4)
        self._file('2024-01-02/old.jpg', 4)
        self._file('2024-01-02/old.mp4', 4)
        self._file('2024-01-02/new.mp4.thumb', 2)

        self._remove(['.jpg'])

        self.assertEqual(
            self._files(),
            [
                os.path.join('2024-01-01', 'notes.txt'),
                os.path.join('2024-01-02', 'new.mp4.thumb'),
                os.path.join('2024-01-02', 'old.mp4'),
            ],
        )

    def test_checks_subfolders_before_their_parent(self):
        # each day folder holds only a thumb once its emptied subfolder is gone;
        # several of them, so a wrong order does not pass by chance
        for day in range(1, 7):
            self._file(f'2024-01-0{day}/old.mp4', 4)
            self._file(f'2024-01-0{day}/new.mp4.thumb', 2)
            self._file(f'2024-01-0{day}/12/old.mp4', 4)

        self._remove(['.mp4', '.thumb'])

        self.assertEqual(self._files(), [])

    def test_cleans_cloud_only_when_a_folder_was_removed(self):
        self._file('2024-01-01/old.jpg', 4)
        self._file('2024-01-01/new.jpg', 2)
        clean_cloud = self._remove(['.jpg'], self._CLOUD_INFO)
        clean_cloud.assert_not_called()

        self._file('2024-01-02/old.jpg', 4)
        clean_cloud = self._remove(['.jpg'], self._CLOUD_INFO)
        clean_cloud.assert_called_once_with(self.target_dir, {}, self._CLOUD_INFO)

    def test_goes_on_after_a_file_it_cannot_check(self):
        self._file('2024-01-01/bad.jpg', 5)
        self._file('2024-01-01/old.jpg', 4)
        self._file('2024-01-02/old.jpg', 4)
        bad = os.stat(os.path.join(self.target_dir, '2024-01-01', 'bad.jpg')).st_mtime

        def fromtimestamp(t):
            if t == bad:
                raise OverflowError('timestamp out of range for platform time_t')

            return datetime.fromtimestamp(t)

        with patch('motioneye.mediafiles.datetime') as mock_datetime:
            mock_datetime.fromtimestamp.side_effect = fromtimestamp
            with self.assertLogs(level='ERROR'):
                self._remove(['.jpg'])

        self.assertEqual(self._files(), [os.path.join('2024-01-01', 'bad.jpg')])

    def test_goes_on_after_a_folder_it_cannot_list(self):
        # the deeper folder is checked first
        self._file('a/2024-01-01/old.jpg', 4)
        self._file('2024-01-02/old.jpg', 4)
        locked = os.path.join(self.target_dir, 'a', '2024-01-01')
        listdir = os.listdir

        def locked_listdir(path):
            if path == locked:
                raise PermissionError(13, 'Permission denied', path)

            return listdir(path)

        with (
            self.assertLogs(level='ERROR'),
            patch('motioneye.mediafiles.os.listdir', side_effect=locked_listdir),
        ):
            self._remove(['.jpg'])

        self.assertEqual(sorted(os.listdir(self.target_dir)), ['a'])
        self.assertTrue(os.path.isdir(locked))

    def test_lists_each_folder_once(self):
        # a day folder can hold 17,280 stills at a 5 s snapshot interval
        for i in range(200):
            self._file(f'2024-01-01/old{i}.jpg', 4)
        self._file('2024-01-01/new.jpg', 2)

        with patch('motioneye.mediafiles.os.listdir', wraps=os.listdir) as listdir:
            self._remove(['.jpg'])

        self.assertEqual(
            [c.args[0] for c in listdir.call_args_list],
            [os.path.join(self.target_dir, '2024-01-01')],
        )
        self.assertEqual(self._files(), [os.path.join('2024-01-01', 'new.jpg')])


class TestDelMedia(unittest.TestCase):
    def setUp(self):
        # in a parent directory, to check that it is kept as well
        self.parent_dir = mkdtemp()
        self.target_dir = os.path.join(self.parent_dir, 'Camera1')
        os.mkdir(self.target_dir)
        self.camera_config = {'target_dir': self.target_dir}

    def tearDown(self):
        rmtree(self.parent_dir, ignore_errors=True)

    def _file(self, rel_path):
        path = os.path.join(self.target_dir, rel_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).touch()

    def _assert_only_target_dir_left(self):
        self.assertEqual(os.listdir(self.parent_dir), ['Camera1'])
        self.assertEqual(os.listdir(self.target_dir), [])

    def test_del_media_content_removes_emptied_folders_but_not_the_target_dir(self):
        self._file('a/2024-01-01/old.mp4')
        self._file('a/2024-01-01/old.mp4.thumb')

        mediafiles.del_media_content(self.camera_config, 'a/2024-01-01/old.mp4')

        self._assert_only_target_dir_left()

    def test_del_media_content_of_a_file_in_the_target_dir(self):
        self._file('old.jpg')

        mediafiles.del_media_content(self.camera_config, 'old.jpg')

        self._assert_only_target_dir_left()

    def test_del_media_content_keeps_folders_with_other_files(self):
        self._file('2024-01-01/old.jpg')
        self._file('2024-01-01/new.jpg')

        mediafiles.del_media_content(self.camera_config, '2024-01-01/old.jpg')

        self.assertEqual(
            os.listdir(os.path.join(self.target_dir, '2024-01-01')), ['new.jpg']
        )

    def test_del_media_group_removes_the_group_but_not_the_target_dir(self):
        self._file('2024-01-01/old1.jpg')
        self._file('2024-01-01/old2.jpg')

        mediafiles.del_media_group(self.camera_config, '2024-01-01', 'picture')

        self._assert_only_target_dir_left()

    def test_del_media_group_of_the_ungrouped_files(self):
        self._file('old1.jpg')
        self._file('old2.jpg')

        mediafiles.del_media_group(self.camera_config, '', 'picture')

        self._assert_only_target_dir_left()

    def test_no_keep_file_is_written(self):
        # it cannot be written again once hidden on some SMB shares (#1810), and an
        # existing one is left alone
        self._file('2024-01-01/old.jpg')
        mediafiles.del_media_content(self.camera_config, '2024-01-01/old.jpg')
        self.assertFalse(os.path.exists(os.path.join(self.target_dir, '.keep')))

        self._file('.keep')
        self._file('2024-01-01/old.jpg')
        with patch('builtins.open', side_effect=PermissionError(13, 'denied')):
            mediafiles.del_media_content(self.camera_config, '2024-01-01/old.jpg')
            mediafiles.del_media_group(self.camera_config, '', 'picture')

        self.assertEqual(os.listdir(self.target_dir), ['.keep'])


class _FakeListingProcess:
    """Stands in for the listing subprocess: it holds the pipe's child end, so it
    runs until the test has it send its chunks and close the pipe."""

    started: ClassVar[list[_FakeListingProcess]] = []
    fail_start = False

    def __init__(self, target, args):
        self.pid = 100000 + len(self.started)
        # a child process would hold its own copy of the pipe's child end; the
        # parent closes its copy right after the start
        self.pipe = Connection(os.dup(args[0].fileno()), readable=False)

    def start(self):
        if self.fail_start:
            raise OSError(12, 'Cannot allocate memory')

        self.started.append(self)

    def join(self):
        pass

    def finish(self, chunks=(), exitcode=0):
        for chunk in chunks:
            self.pipe.send(chunk)
        self.exitcode = exitcode
        self.pipe.close()

    def die_in_a_message(self):
        # the length of a message of 100 bytes, of which only 3 follow
        os.write(self.pipe.fileno(), struct.pack('!i', 100) + b'abc')
        self.finish(exitcode=-9)


class ListMediaParallelTest(AsyncTestCase):
    """At most LIST_MEDIA_MAX_PARALLEL listings run at a time; the others wait."""

    def setUp(self):
        super().setUp()
        self.camera_config = {'target_dir': mkdtemp()}
        self.addCleanup(rmtree, self.camera_config['target_dir'])
        _FakeListingProcess.started = []
        _FakeListingProcess.fail_start = False
        mediafiles._listings_waiting.clear()
        self.kill = MagicMock()
        for target, name, value in (
            (mediafiles.multiprocessing, 'Process', _FakeListingProcess),
            (mediafiles.settings, 'LIST_MEDIA_MAX_PARALLEL', 2),
            (mediafiles.settings, 'LIST_MEDIA_TIMEOUT', 120),
            (mediafiles, '_listings_running', 0),
            (mediafiles.os, 'kill', self.kill),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        # end the listings a test left running, so their pipes close in order
        for process in _FakeListingProcess.started:
            if not process.pipe.closed:
                process.finish()
        self.io_loop.run_sync(lambda: asyncio.sleep(0.05))
        super().tearDown()

    def list(self):
        return mediafiles.list_media(self.camera_config, 'picture')

    @gen_test
    async def test_only_the_limit_runs_at_once_and_the_others_follow(self):
        futures = [self.list() for _ in range(5)]
        started = _FakeListingProcess.started

        self.assertEqual(2, len(started))
        self.assertFalse(any(f.done() for f in futures))

        started[0].finish()
        await asyncio.sleep(0.1)  # the pipe is read as soon as it closes
        self.assertEqual([], futures[0].result())
        self.assertEqual(3, len(started))

        started[1].finish([[{'path': '/a'}, {'path': '/b'}], [{'path': '/c'}]])
        started[2].finish()
        await asyncio.sleep(0.1)
        self.assertEqual(5, len(started))
        self.assertEqual(
            [{'path': '/a'}, {'path': '/b'}, {'path': '/c'}], futures[1].result()
        )
        self.assertTrue(all(f.done() for f in futures[:3]))
        self.assertFalse(any(f.done() for f in futures[3:]))

        started[3].finish()
        started[4].finish()
        await asyncio.sleep(0.1)
        self.assertTrue(all(f.done() for f in futures))
        self.assertEqual(0, mediafiles._listings_running)
        self.assertEqual(0, len(mediafiles._listings_waiting))

    @gen_test
    async def test_a_child_that_died_answers_none_not_a_partial_list(self):
        fut = self.list()
        _FakeListingProcess.started[0].finish([[{'path': '/a'}]], exitcode=-9)
        await asyncio.sleep(0.1)

        self.assertIsNone(fut.result())
        self.assertEqual(0, mediafiles._listings_running)

    @gen_test
    async def test_a_child_that_died_in_a_message_answers_none(self):
        fut = self.list()
        with self.assertLogs(level='ERROR') as logs:
            _FakeListingProcess.started[0].die_in_a_message()
            await asyncio.sleep(0.1)

        # the exit code only, no exception from the pipe's handler
        self.assertEqual(
            ['media listing process ended with code -9'],
            [record.getMessage() for record in logs.records],
        )
        self.assertIsNone(fut.result())
        self.assertEqual(0, mediafiles._listings_running)

    @gen_test
    async def test_a_timeout_frees_the_slot(self):
        with patch.object(mediafiles.settings, 'LIST_MEDIA_TIMEOUT', 0.1):
            futures = [self.list() for _ in range(2)]
            self.assertFalse(any(f.done() for f in futures))
            await asyncio.sleep(0.3)

        # both were killed and answered None, and both slots are free again
        self.assertEqual([None, None], [f.result() for f in futures])
        self.assertEqual(2, self.kill.call_count)
        self.assertEqual(0, mediafiles._listings_running)

        self.list()
        self.assertEqual(3, len(_FakeListingProcess.started))
        self.assertEqual(1, mediafiles._listings_running)

    @gen_test
    async def test_waiting_longer_than_the_timeout_answers_none(self):
        # both slots taken by listings that never finish, so the one queued here
        # can only be answered by giving up
        mediafiles._listings_running = 2
        with patch.object(mediafiles.settings, 'LIST_MEDIA_TIMEOUT', 0.3):
            fut = self.list()
            self.assertEqual(1, len(mediafiles._listings_waiting))
            self.assertFalse(fut.done())
            await asyncio.sleep(0.5)

        self.assertIsNone(fut.result())
        self.assertEqual(0, len(_FakeListingProcess.started))
        self.assertEqual(0, len(mediafiles._listings_waiting))
        self.assertEqual(2, mediafiles._listings_running)

    @gen_test
    async def test_a_cancelled_listing_does_not_stall_the_queue(self):
        futures = [self.list() for _ in range(3)]
        started = _FakeListingProcess.started
        futures[0].cancel()  # e.g. its caller stopped waiting

        started[0].finish()
        await asyncio.sleep(0.1)  # the pipe is read as soon as it closes

        self.assertEqual(3, len(started))  # the one waiting took the freed slot
        self.assertEqual(2, mediafiles._listings_running)

    @gen_test
    async def test_giving_up_on_a_cancelled_listing_does_not_fail(self):
        mediafiles._listings_running = 2
        with (
            patch.object(mediafiles.settings, 'LIST_MEDIA_TIMEOUT', 0.3),
            self.assertLogs(level='ERROR') as logs,
        ):
            fut = self.list()
            fut.cancel()
            await asyncio.sleep(0.5)

        # the timeout only, no exception from a callback
        self.assertEqual(
            ['timeout waiting for a media listing slot'],
            [record.getMessage() for record in logs.records],
        )
        self.assertEqual(0, len(mediafiles._listings_waiting))

    @gen_test
    async def test_failed_starts_free_the_slot_without_recursing(self):
        _FakeListingProcess.fail_start = True
        futures = [self.list() for _ in range(600)]
        self.assertEqual([None] * 600, await asyncio.gather(*futures))
        self.assertEqual(0, mediafiles._listings_running)
        self.assertEqual(0, len(mediafiles._listings_waiting))

        _FakeListingProcess.fail_start = False
        self.list()
        self.assertEqual(1, len(_FakeListingProcess.started))
        self.assertEqual(1, mediafiles._listings_running)


class ListMediaChunksTest(unittest.TestCase):
    """The listing subprocess sends its entries several a message, and no message
    is bigger than one atomic pipe write."""

    @staticmethod
    def _messages(pipe):
        return [call.args[0] for call in pipe.send_bytes.call_args_list]

    def _list(self, names, message_max):
        # the limit is given, not the PIPE_BUF of where the tests run
        target_dir = mkdtemp()
        self.addCleanup(rmtree, target_dir)
        for name in names:
            Path(target_dir, name).write_bytes(b'x')
        pipe = MagicMock()

        with patch.object(mediafiles, '_LIST_MESSAGE_MAX', message_max):
            mediafiles._do_list_media(pipe, target_dir, ['.jpg'])

        pipe.close.assert_called_once()
        pipe.send.assert_not_called()
        return self._messages(pipe)

    def test_the_entries_come_in_chunks(self):
        names = [f'{i:04d}.jpg' for i in range(450)]
        messages = self._list(names, message_max=1 << 20)  # all of them fit

        chunks = [ForkingPickler.loads(m) for m in messages]
        self.assertEqual([32] * 14 + [2], [len(c) for c in chunks])
        self.assertEqual(
            [f'/{name}' for name in names],
            sorted(e['path'] for c in chunks for e in c),
        )

    def test_a_chunk_too_big_for_one_pipe_write_is_halved(self):
        names = [f'{i:04d}.jpg' for i in range(450)]
        messages = self._list(names, message_max=1000)  # a few entries only

        chunks = [ForkingPickler.loads(m) for m in messages]
        self.assertLessEqual(max(map(len, messages)), 1000)
        self.assertLess(max(map(len, chunks)), 32)
        self.assertGreater(min(map(len, chunks)), 0)
        self.assertEqual(
            [f'/{name}' for name in names],
            sorted(e['path'] for c in chunks for e in c),
        )

    def test_an_entry_too_big_for_one_pipe_write_is_sent_alone(self):
        entries = [{'path': '/' + c * 5000} for c in 'ab']
        pipe = MagicMock()

        mediafiles._send_entries(pipe, entries)

        chunks = [ForkingPickler.loads(m) for m in self._messages(pipe)]
        self.assertEqual([[entries[0]], [entries[1]]], chunks)


if __name__ == '__main__':
    unittest.main()
