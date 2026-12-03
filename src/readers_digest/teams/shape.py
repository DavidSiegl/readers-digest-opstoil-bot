"""What teams-probe records of the client's calls: their shape, never their content. No I/O."""

import json
import re
from collections.abc import Callable, Mapping

# The methods that only read. Any other is a write, which the probe lists
# (Recording.writes) and the reader blocks on the chat service (web._read_only).
READS = frozenset({"GET", "HEAD", "OPTIONS"})

# Values kept as they are in a skeleton: enumerations that say what a thing
# is, never what anyone wrote.
SAFE_KEYS = frozenset({"messagetype", "contenttype", "threadType", "type", "productThreadType", "version",
                       "spaceType", "kind", "role", "isDeleted", "isOneOnOne", "membershipType"})


def skeleton(v, key: str = "", depth: int = 0):
    """The structure of a JSON value with its text replaced: letters become a, digits 9.

    A list shows its length and the skeleton of its first element; deeper
    than 8 levels, only the type is kept. `key` is the key `v` is under.
    """
    if depth > 8:
        return type(v).__name__
    if isinstance(v, dict):
        return {k: skeleton(x, k, depth + 1) for k, x in v.items()}
    if isinstance(v, list):
        return {"<list>": len(v), "first": skeleton(v[0], key, depth + 1)} if v else []
    if isinstance(v, str):
        if key in SAFE_KEYS and len(v) <= 60:
            return v
        return _shape(v[:80]) + ("…" if len(v) > 80 else "")
    return v if isinstance(v, (bool, type(None))) else type(v).__name__


def _shape(s: str) -> str:
    return re.sub(r"[^\W\d_]", "a", re.sub(r"\d", "9", s))


# A chat-service conversation that is a kind, not a person or a chat:
# 48:notifications (the activity feed), 48:calllogs, 48:mentions and the like.
_WELL_KNOWN = re.compile(r"48(:|%3A)[A-Za-z]+")


def url_pattern(url: str) -> str:
    """The URL with ids and query values replaced: what kind of call it is, not about whom.

    A segment naming a well-known conversation, such as 48:notifications, is kept.
    """
    path, _, query = url.partition("?")
    segs = ["{id}" if _names_someone(s) and i > 2 else s for i, s in enumerate(path.split("/"))]
    keys = [q.split("=", 1)[0] for q in query.split("&") if q]
    return "/".join(segs) + (f"?{'&'.join(f'{k}=…' for k in keys)}" if keys else "")


def _names_someone(seg: str) -> bool:
    # Ids hold a ":" (8:orgid:…, 19:…@thread.v2), a GUID or a long number.
    if _WELL_KNOWN.fullmatch(seg):
        return False
    return ":" in seg or "%3A" in seg or re.search(r"\d{5,}|[0-9a-f]{8}-", seg) is not None


class Recording:
    """What teams-probe keeps of the client's traffic: the shape of its calls, never what they carry."""

    def __init__(self, api: re.Pattern[str]) -> None:
        """An empty recording; `api` matches the URLs of the calls whose replies it keeps (calls)."""
        self.api = api
        # Per reply to a call `api` matches, in arrival order: its method, url_pattern, status, the
        # request's header names (never their values) and the skeleton of its JSON, None if it had none.
        self.calls: list[dict] = []
        # Per request with a method not in READS, on any host, in the order the client made them, whether
        # it was blocked or went through: its method and url_pattern.
        self.writes: list[dict] = []

    def request(self, method: str, url: str) -> None:
        """Note a request as the client makes it, before anything can block it."""
        if method not in READS:
            self.writes.append({"method": method, "url": url_pattern(url)})

    def response(self, method: str, url: str, http_status: int, headers: Mapping[str, str],
                 body: Callable[[], object]) -> None:
        """Note the reply to a request of `method` to `url`.

        `headers` are the request's; `body` gives the reply's JSON, or None
        when it has none, and is called only for a reply that is kept.
        """
        if self.api.match(url):
            self.calls.append({"method": method, "url": url_pattern(url), "status": http_status,
                               "request_headers": sorted(headers), "body": skeleton(body())})

    def json(self) -> str:
        """The recording as teams-probe.json holds it: {"calls": calls, "writes": writes}."""
        return json.dumps({"calls": self.calls, "writes": self.writes}, indent=1, ensure_ascii=False)
