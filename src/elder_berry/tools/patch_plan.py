"""PatchPlan -- geplante Kontaktänderung: Vorher/Nachher und neue vCard (F16)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PatchPlan:
    """Geplante Änderung: was die Bestätigung zeigt und was geschrieben wird."""

    label: str
    before: str
    after: str
    new_vcard: str = ""
    """Komplette neue vCard (nur Nextcloud-Pfad)."""

    @property
    def unchanged(self) -> bool:
        return self.before == self.after
