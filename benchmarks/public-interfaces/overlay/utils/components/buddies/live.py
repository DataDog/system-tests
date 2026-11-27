"""Live handles of the buddies: HTTP requests. Use them in setup methods only."""

from utils.components.weblog.live import Session as Buddy

python: Buddy
nodejs: Buddy
java: Buddy
ruby: Buddy
golang: Buddy

__all__ = ["Buddy", "golang", "java", "nodejs", "python", "ruby"]
