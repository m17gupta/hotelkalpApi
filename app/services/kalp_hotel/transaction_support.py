"""Read-only deployment checks for Hotel operations that require atomic writes.

Sessions alone are insufficient: standalone MongoDB also supports sessions.
No test writes, server reconfiguration, or sequential transaction fallback occur.
Metadata is checked afresh before dependent writes; failures remain fail-closed.
"""
import asyncio
from fastapi import HTTPException


UNSUPPORTED = (
    'This database cannot safely save grouped reservations or new paid invoices. '
    'An administrator must provide a transaction-capable database deployment. '
    'Existing records remain available.'
)
UNKNOWN = (
    'Database transaction support could not be verified. Grouped reservations '
    'and new payments before invoice issuance are temporarily unavailable. '
    'Refresh or ask an administrator to check the database connection and capabilities.'
)


def result(status, reason=''):
    return {'status': status, 'supported': status == 'supported', 'reason': reason}


def topology_support(hello):
    if not isinstance(hello, dict) or hello.get('ok') != 1:
        return result('unknown', UNKNOWN)
    replica = isinstance(hello.get('setName'), str) and bool(hello['setName'])
    sharded = hello.get('msg') == 'isdbgrid'
    wire = hello.get('maxWireVersion')
    if not isinstance(wire, int) or isinstance(wire, bool):
        return result('unknown', UNKNOWN)
    if not replica and not sharded:
        return result('unknown', UNKNOWN) if hello.get('msg') else result('unsupported', UNSUPPORTED)
    if wire < (8 if sharded else 7) or hello.get('logicalSessionTimeoutMinutes') is None or hello.get('readOnly') is True:
        return result('unsupported', UNSUPPORTED)
    if not sharded and hello.get('isWritablePrimary', hello.get('ismaster')) is not True:
        return result('unknown', UNKNOWN)
    return result('supported')


async def _inspect(db):
    hello = await db.client.admin.command('hello', maxTimeMS=2000)
    support = topology_support(hello)
    if not support['supported']:
        return support
    # A modern binary can still use an older FCV. Missing permission/metadata
    # is unknown, never an assumption that the deployment supports transactions.
    metadata = await db.client.admin.command({'getParameter': 1, 'featureCompatibilityVersion': 1}, maxTimeMS=2000)
    fcv = metadata.get('featureCompatibilityVersion')
    if not isinstance(fcv, dict) or fcv.get('targetVersion') or fcv.get('previousVersion'):
        return result('unknown', UNKNOWN)
    try:
        version = tuple(int(part) for part in fcv['version'].split('.')[:2])
    except (KeyError, TypeError, AttributeError, ValueError):
        return result('unknown', UNKNOWN)
    if len(version) != 2:
        return result('unknown', UNKNOWN)
    if version < ((4, 2) if hello.get('msg') == 'isdbgrid' else (4, 0)):
        return result('unsupported', UNSUPPORTED)
    return support


async def transaction_support(db):
    try:
        return await asyncio.wait_for(_inspect(db), timeout=5)
    except Exception:
        # Never expose server addresses, credentials or raw driver errors.
        return result('unknown', UNKNOWN)


async def require_transactions(db):
    support = await transaction_support(db)
    if not support['supported']:
        raise HTTPException(503, support['reason'])
    return support
