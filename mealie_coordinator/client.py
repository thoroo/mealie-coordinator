"""HTTP transport and Mealie recipe library access."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

MEALIE_READ_TIMEOUT = 10
REQUEST_TIMEOUT = 180


def fail(message):
    raise RuntimeError(message)


def recipe_group_slug(api):
    profile = api.call("GET", "/api/users/self")
    return profile.get("groupSlug") if isinstance(profile, dict) else None


def recipe_url(base, group, slug):
    segments = (group, slug)
    if any(not isinstance(segment, str) or not segment or segment in {".", ".."} for segment in segments):
        return None
    group, slug = (urllib.parse.quote(segment, safe="") for segment in segments)
    return f"{base.rstrip('/')}/g/{group}/r/{slug}"


def request(base, token, method, path, body=None, timeout=REQUEST_TIMEOUT, query=None):
    url = base.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "Accept": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        # Do not log request content or credentials.
        detail = f": {e.read(500).decode(errors='replace')}" if method != "GET" else ""
        fail(f"{method} {path}: HTTP {e.code}{detail}")
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            fail(f"{method} {path}: timed out after {timeout} seconds")
        fail(f"{method} {path}: {e.reason}")
    except TimeoutError:
        fail(f"{method} {path}: timed out after {timeout} seconds")
    except json.JSONDecodeError:
        fail(f"{method} {path}: expected a JSON response")

class Mealie:
    def __init__(self):
        self.base = os.environ.get("MEALIE_URL", "").rstrip("/")
        self.token = os.environ.get("MEALIE_TOKEN", "")
        if not self.base.startswith(("https://", "http://")) or not self.token:
            fail("Set MEALIE_URL (without /api) and MEALIE_TOKEN.")
        if self.base.endswith("/api"):
            fail("MEALIE_URL must not end in /api.")
    def call(self, method, path, body=None, query=None):
        timeout = MEALIE_READ_TIMEOUT if method == "GET" else REQUEST_TIMEOUT
        return request(self.base, self.token, method, path, body, timeout=timeout, query=query)
    def items(self, kind):
        page, seen = 1, set()
        while True:
            result = self.call("GET", "/api/" + kind, query={"page":page,"perPage":100})
            items = result.get("items") if isinstance(result, dict) else None
            if not isinstance(items, list): fail("Unexpected paginated response")
            for item in items:
                ident = item.get("id") if isinstance(item, dict) else None
                if not ident or ident in seen: fail("Missing/duplicate ID during pagination")
                try: uuid.UUID(str(ident))
                except ValueError: fail("API returned a non-UUID ID")
                seen.add(ident)
                yield item
            total = result.get("total")
            pages = result.get("total_pages", result.get("totalPages"))
            if not items or (isinstance(total,int) and len(seen) >= total) or (pages is not None and page >= pages):
                break
            if pages is None and total is None and not result.get("next"):
                if len(items) >= 100: fail("Pagination metadata missing; cannot establish complete inventory")
                break
            page += 1
    def path(self, kind, ident):
        return "/api/" + kind + "/" + urllib.parse.quote(str(ident), safe="")
    def get(self, kind, ident):
        item = self.call("GET", self.path(kind, ident))
        if not isinstance(item, dict):
            fail(f"Unexpected response for {kind}/{ident}")
        return item
