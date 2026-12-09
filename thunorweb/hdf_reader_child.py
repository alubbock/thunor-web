"""
Rewrite an uploaded Thunor HDF5 file, within memory and time limits

Run as a script in a new interpreter by thunorweb.hdf_reader. It must not
depend on Django or the database.
"""

import os
import resource
import signal
import sys

from thunor.io import _read_hdf_unstacked, write_hdf

EXIT_UNREADABLE = 3
EXIT_OUT_OF_MEMORY = 4


def _limit_memory(megabytes):
    # macOS does not enforce address space limits
    if megabytes and sys.platform == 'linux':
        limit = megabytes * 1024**2
        _, hard_limit = resource.getrlimit(resource.RLIMIT_AS)
        if hard_limit != resource.RLIM_INFINITY:
            limit = min(limit, hard_limit)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard_limit))


def main(source, destination, memory_limit_mb, time_limit_seconds):
    # Backstop in case the parent dies before it can enforce the time limit
    signal.alarm(int(time_limit_seconds) + 10)
    _limit_memory(int(memory_limit_mb))
    try:
        write_hdf(_read_hdf_unstacked(source), destination)
    except MemoryError:
        os._exit(EXIT_OUT_OF_MEMORY)
    except Exception as e:
        print(e, file=sys.stderr)
        sys.exit(EXIT_UNREADABLE)


if __name__ == '__main__':
    main(*sys.argv[1:])
