"""Authorization headers for tests that never go stale.

A header dict built at import time (`ADMIN = {"Authorization": "Bearer " + token}`)
carries a token minted at collection. Access tokens live
ACCESS_TOKEN_EXPIRE_MINUTES (30), so in a slow full run the tests that execute
more than 30 minutes after collection get 401s. `BearerHeaders` is a read-only
mapping that mints its token when used and re-mints it before it can expire, so
a module-level constant is safe:

    ADMIN = BearerHeaders("admin")
    client.get(url, headers=ADMIN)
    client.get(url, headers={**ADMIN, "X-Extra": "1"})
"""
import time
from collections.abc import Mapping

from app.core.security import create_access_token

# Re-mint well inside the 30-minute access-token lifetime.
_MAX_AGE_SECONDS = 5 * 60


class BearerHeaders(Mapping):
    def __init__(self, username, **claims):
        self._claims = {"sub": username, "tv": 0, **claims}
        self._token = None
        self._minted = 0.0

    def _current(self):
        if self._token is None or time.monotonic() - self._minted > _MAX_AGE_SECONDS:
            self._token = create_access_token(dict(self._claims))
            self._minted = time.monotonic()
        return self._token

    def __getitem__(self, key):
        if key != "Authorization":
            raise KeyError(key)
        return "Bearer " + self._current()

    def __iter__(self):
        return iter(("Authorization",))

    def __len__(self):
        return 1

    def __repr__(self):
        return f"BearerHeaders({self._claims['sub']!r})"
