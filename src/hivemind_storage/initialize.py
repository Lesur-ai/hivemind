"""Explicitly create one new local object store; never open an existing one."""

import argparse
import os
import sys

from .sqlite import SQLiteObjectStore, StoreError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('core', 'graph'))
    role = parser.parse_args(argv).role
    path, name = (('/data/core/core.db', 'SQLITE_DEPLOYMENT_ID') if role == 'core'
                  else ('/data/graph/graph.db', 'GRAPH_SQLITE_DEPLOYMENT_ID'))
    try:
        store = SQLiteObjectStore(path, deployment_id=os.environ.get(name, ''),
                                  create=True, exclusive_create=True)
        store.close()
    except StoreError as error:
        print(f'local_store_initialization_failed: {error}', file=sys.stderr)
        return 1
    print(f'{role} local object store initialized')
    return 0


if __name__ == '__main__':
    sys.exit(main())
