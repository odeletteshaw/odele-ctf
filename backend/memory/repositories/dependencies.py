from .base import Repository


class Dependencies(Repository):
    def downstream(self, provider: str, *, copies_only: bool = False):
        """Internal invalidation only. Never return cross-scope IDs to the caller."""
        self.require_object(provider)
        return self.db.execute("""WITH RECURSIVE affected(id) AS (
            SELECT ? UNION
            SELECT d.consumer_id FROM context_dependencies d JOIN affected a ON d.provider_id=a.id
            WHERE ?=0 OR d.kind='derived_from'
        ) SELECT id,scope_id FROM affected JOIN memory_objects ON object_id=id
          WHERE id<>? ORDER BY id""", (provider, copies_only, provider)).fetchall()

    def link(self, consumer: str, provider: str, kind: str) -> None:
        if any(self.require_object(oid)["state"] != "active" for oid in (consumer, provider)):
            raise ValueError("inactive dependency endpoint")
        self.db.execute("INSERT INTO context_dependencies VALUES(?,?,?) ON CONFLICT DO NOTHING",
                        (consumer, provider, kind))

    def affected(self, provider: str) -> tuple[str, ...]:
        self.require_object(provider)
        rows = self.db.execute("""WITH RECURSIVE affected(id) AS (
            SELECT ? UNION
            SELECT d.consumer_id FROM context_dependencies d JOIN affected a ON d.provider_id=a.id
            JOIN memory_objects o ON o.object_id=d.consumer_id WHERE o.scope_id=?
        ) SELECT id FROM affected WHERE id<>? ORDER BY id""", (provider, self.scope, provider))
        return tuple(r[0] for r in rows)
