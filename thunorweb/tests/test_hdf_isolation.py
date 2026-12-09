import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import h5py
import numpy as np
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from thunor.io import PlateFileParseException

from thunorweb import hdf_reader
from thunorweb.tests.test_hdf import COMBINATION_WELLS, hdf_bytes
from thunorweb.tests.test_uploads import UploadTestCase


def oversized_hdf_bytes():
    """A small file which needs 8 GB of memory to read"""
    buffer = io.BytesIO()
    with h5py.File(buffer, 'w') as hdf:
        hdf.attrs['schema_version'] = 2
        doses = hdf.create_group('doses')
        doses.attrs['index_names'] = np.bytes_(b'[null]')
        doses.attrs['columns'] = np.bytes_(b'[]')
        doses.attrs['multi_index'] = False
        doses.create_dataset('index', shape=(2**30,), dtype='f8', chunks=True)
    return buffer.getvalue()


class ChildScriptMixin:
    def replace_child(self, code):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        script = pathlib.Path(directory.name) / 'child.py'
        script.write_text(code)
        patcher = mock.patch.object(hdf_reader, 'CHILD_SCRIPT', str(script))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestHdfReader(ChildScriptMixin, SimpleTestCase):
    def assert_read_fails(self, content, message):
        with self.assertLogs('thunorweb.hdf_reader', 'WARNING'):
            with self.assertRaisesMessage(PlateFileParseException, message):
                hdf_reader.read_hdf_upload(ContentFile(content))

    def test_read(self):
        df_data = hdf_reader.read_hdf_upload(ContentFile(hdf_bytes(COMBINATION_WELLS)))

        self.assertIn('drug2', df_data.doses.index.names)

    @override_settings(THUNOR_HDF_TIME_LIMIT_SECONDS=1)
    def test_time_limit(self):
        self.replace_child('import time\ntime.sleep(60)')

        self.assert_read_fails(b'', hdf_reader.HDF_TIME_LIMIT_MESSAGE)

    @unittest.skipUnless(sys.platform == 'linux', 'Memory limit is Linux only')
    @override_settings(THUNOR_HDF_MEMORY_LIMIT_MB=2048)
    def test_memory_limit(self):
        self.assert_read_fails(
            oversized_hdf_bytes(), hdf_reader.HDF_MEMORY_LIMIT_MESSAGE
        )

    def test_child_killed(self):
        self.replace_child('import os, signal\nos.kill(os.getpid(), signal.SIGKILL)')

        self.assert_read_fails(b'', hdf_reader.HDF_UNREADABLE_MESSAGE)

    def test_child_crashes(self):
        self.replace_child('import os\nos.abort()')

        self.assert_read_fails(b'', hdf_reader.HDF_UNREADABLE_MESSAGE)

    def test_child_cannot_run(self):
        self.replace_child('raise ImportError("thunor")')

        with self.assertLogs('thunorweb.hdf_reader', 'ERROR'):
            with self.assertRaisesMessage(
                PlateFileParseException, hdf_reader.HDF_SERVER_ERROR_MESSAGE
            ):
                hdf_reader.read_hdf_upload(ContentFile(b''))

    def test_child_cannot_start(self):
        with mock.patch.object(hdf_reader.subprocess, 'run', side_effect=OSError):
            with self.assertLogs('thunorweb.hdf_reader', 'ERROR'):
                with self.assertRaisesMessage(
                    PlateFileParseException, hdf_reader.HDF_SERVER_ERROR_MESSAGE
                ):
                    hdf_reader.read_hdf_upload(ContentFile(b''))

    def test_secrets_are_not_passed_to_child(self):
        self.replace_child(
            'import os, sys\nsys.exit("DJANGO_SECRET_KEY" in os.environ)'
        )

        with mock.patch.dict(os.environ, DJANGO_SECRET_KEY='secret'):
            with mock.patch.object(hdf_reader, '_read_hdf_unstacked') as read:
                hdf_reader.read_hdf_upload(ContentFile(b''))

        read.assert_called_once()


class TestHdfUploadChildFailure(ChildScriptMixin, UploadTestCase):
    def test_upload_reports_error(self):
        self.replace_child('import os\nos.abort()')

        with self.assertLogs('thunorweb.hdf_reader', 'WARNING'):
            self.assert_rejected('data.h5', b'', hdf_reader.HDF_UNREADABLE_MESSAGE)
