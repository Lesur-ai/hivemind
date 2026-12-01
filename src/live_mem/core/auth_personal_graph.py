"""Personal lazy LONG for a managed agent: refused on the authority store (#1731).

The former provisioning and metadata path resolved the personal binding from
the retired ledger registry. The store has no such path yet, so every entry
point refuses explicitly; retained data is unchanged.
"""
from .control_errors import ControlError


def authority(space):
    raise ControlError('control_authority')


async def provision(bridge, space, meta, settings):
    return None, None, {'status': 'error', 'code': 'auth17_personal_long_unavailable',
        'message': 'Personal LONG provisioning is unavailable; retained data is unchanged.'}


async def put_metadata(space, expected, value):
    """Publish a personal LONG binding: never on the store."""
    raise ControlError('control_authority')
