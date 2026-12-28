"""HTTP transport and Mealie recipe library access."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid


def fail(message):
    raise RuntimeError(message)


def request(base, token, method, path, body=None, timeout=180, query=None):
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
        fail(f"{method} {path}: HTTP {e.code}: {e.read(500).decode(errors='replace')}")
    except urllib.error.URLError as e:
        fail(f"{method} {path}: {e.reason}")

class Mealie:
    def __init__(self):
        self.base = os.environ.get("MEALIE_URL", "").rstrip("/")
        self.token = os.environ.get("MEALIE_TOKEN", "")
        if not self.base.startswith(("https://", "http://")) or not self.token:
            fail("Set MEALIE_URL (without /api) and MEALIE_TOKEN.")
        if self.base.endswith("/api"):
            fail("MEALIE_URL must not end in /api.")
    def call(self, method, path, body=None, query=None):
        return request(self.base, self.token, method, path, body, query=query)
    def items(self, kind):
        page, seen = 1, set()
        while True:
            result = self.call("GET", "/api/" + kind, query={"page":page,"perPage":100})
            items = result.get("items")
            if not isinstance(items, list): fail("Unexpected paginated response")
            for item in items:
                ident = item.get("id")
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
        return self.call("GET", self.path(kind, ident))
