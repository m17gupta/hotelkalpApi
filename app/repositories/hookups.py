"""SQL boundary for atomic publication, slug ownership, audit and event receipts."""
from sqlalchemy import select, update
from app.db.hookup_models import Hookup, HookupRevision, HookupSlug, HookupCommand, HookupEvent


class HookupRepository:
    def __init__(self, db): self.db = db

    def for_business(self, tenant_id):
        return self.db.scalar(select(Hookup).where(Hookup.tenant_id == tenant_id))

    def revision(self, identity):
        return self.db.get(HookupRevision, identity) if identity else None

    def advance(self, head, expected, **changes):
        result = self.db.execute(update(Hookup).where(Hookup.id == head.id, Hookup.version == expected)
                                 .values(version=expected + 1, **changes))
        return result.rowcount == 1

    def public_head(self, identity): return self.db.get(Hookup, identity)

    def slug(self, path): return self.db.get(HookupSlug, path)

    def command(self, key): return self.db.get(HookupCommand, key)

    def event(self, key): return self.db.get(HookupEvent, key)
