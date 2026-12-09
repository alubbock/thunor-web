"""
Read uploaded HDF5 files in a short-lived child process

A malformed file can make the HDF5 library exhaust memory, loop or crash, which
this confines to a single upload. It is not a sandbox: the child runs as the
same user as the web application.
"""

import logging
import os
import pathlib
import subprocess
import sys
import tempfile

from django.conf import settings
from thunor.io import PlateFileParseException, _read_hdf_unstacked

from . import hdf_reader_child

logger = logging.getLogger(__name__)

CHILD_SCRIPT = hdf_reader_child.__file__

HDF_UNREADABLE_MESSAGE = (
    'This HDF5 file could not be read. It may be damaged, or saved by an older '
    'version of Thunor, which is no longer accepted for security reasons. If it '
    'was downloaded from Thunor Web, download it again. Otherwise, ask whoever '
    'supplied it, or your Thunor Web administrator, to convert it to the Thunor '
    '2.0 format.'
)
HDF_TIME_LIMIT_MESSAGE = (
    'Reading this HDF5 file took too long, so it was stopped. The file may be '
    'damaged. If it is a large dataset, ask your Thunor Web administrator to '
    'raise the time limit.'
)
HDF_SERVER_ERROR_MESSAGE = (
    'This HDF5 file could not be processed because of a problem with the '
    'server. Please contact your Thunor Web administrator.'
)
HDF_MEMORY_LIMIT_MESSAGE = (
    'Reading this HDF5 file needed too much memory, so it was stopped. The file '
    'may be damaged. If it is a large dataset, ask your Thunor Web '
    'administrator to raise the memory limit.'
)


def _python_executable():
    # sys.executable is the uwsgi binary when running under uWSGI
    return os.path.join(sys.exec_prefix, 'bin', 'python3')


def _child_environment():
    # Application secrets are not passed on. Single threaded maths libraries
    # keep the address space used independent of the number of CPUs.
    environment = {'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'}
    for name in ('PATH', 'LD_LIBRARY_PATH'):
        if name in os.environ:
            environment[name] = os.environ[name]
    return environment


def _run_child(source, destination, log):
    time_limit = settings.THUNOR_HDF_TIME_LIMIT_SECONDS
    command = [
        _python_executable(),
        # Isolated mode also keeps this directory, which contains a pandas.py,
        # off the module search path
        '-I',
        CHILD_SCRIPT,
        str(source),
        str(destination),
        str(settings.THUNOR_HDF_MEMORY_LIMIT_MB),
        str(time_limit),
    ]
    with log.open('wb') as stderr:
        try:
            return subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                env=_child_environment(),
                cwd=source.parent,
                timeout=time_limit,
            ).returncode
        except subprocess.TimeoutExpired:
            logger.warning('HDF5 read exceeded %s seconds', time_limit)
            raise PlateFileParseException(HDF_TIME_LIMIT_MESSAGE)
        except OSError as e:
            logger.error('Could not start HDF5 reader: %s', e)
            raise PlateFileParseException(HDF_SERVER_ERROR_MESSAGE) from e


def _tail(path, size=2000):
    with path.open('rb') as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - size))
        return f.read().decode(errors='replace')


def read_hdf_upload(uploaded_file):
    """
    Read an uploaded Thunor HDF5 file, with doses unstacked

    The uploaded file is only ever opened by a child process. This process reads
    the copy which the child writes.
    """
    with tempfile.TemporaryDirectory() as directory:
        directory = pathlib.Path(directory)
        source = directory / 'upload.h5'
        destination = directory / 'rewritten.h5'
        log = directory / 'stderr.log'

        with source.open('wb') as f:
            for chunk in uploaded_file.chunks():
                f.write(chunk)

        returncode = _run_child(source, destination, log)

        if returncode == 0:
            return _read_hdf_unstacked(destination)

        if returncode == hdf_reader_child.EXIT_OUT_OF_MEMORY:
            logger.warning('HDF5 read exceeded the memory limit')
            raise PlateFileParseException(HDF_MEMORY_LIMIT_MESSAGE)
        # A negative status means the child was killed by a signal, which a
        # damaged file can cause. Any other status is a fault in the setup,
        # such as an interpreter without thunor installed.
        if returncode == hdf_reader_child.EXIT_UNREADABLE or returncode < 0:
            logger.warning('HDF5 read failed (%s): %s', returncode, _tail(log))
            raise PlateFileParseException(HDF_UNREADABLE_MESSAGE)
        logger.error('HDF5 reader failed (%s): %s', returncode, _tail(log))
        raise PlateFileParseException(HDF_SERVER_ERROR_MESSAGE)
