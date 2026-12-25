from .candidates import Candidates
from .dependencies import Dependencies
from .evidence import Evidence
from .items import Items
from .runs import Runs


class Repositories:
    """Trusted storage primitives. All handles expire together at transaction end."""
    def __init__(self, db, scope: str, operation: str | None):
        self.items = Items(db, scope, operation)
        self.runs = Runs(db, scope, operation)
        self.evidence = Evidence(db, scope, operation)
        self.dependencies = Dependencies(db, scope, operation)
        self.candidates = Candidates(db, scope, operation)
