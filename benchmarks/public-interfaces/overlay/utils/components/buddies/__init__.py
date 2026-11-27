"""The buddies: weblogs in other languages, used as the other end of distributed traces (crossed
integrations). One per language: `python`, `nodejs`, `java`, `ruby`, `golang`, in both `live` and `record`.
"""

from utils.components.buddies import live, record

__all__ = ["live", "record"]
