#!/usr/bin/env python3
"""MyFitnessPal food search and diary logging client.

Authentication is supplied by the caller as a browser cookie header or a
Netscape-format cookie jar, or by a LiveTab browser session that keeps cookies
inside Chrome and returns only sanitized results.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import http.cookiejar
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Any


BASE_URL = "https://www.myfitnesspal.com"
API_URL = "https://api.myfitnesspal.com"
DEFAULT_LIVETAB_CMD = "livetab"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)

MEALS = {
    "breakfast": 0,
    "morning-snack": 1,
    "morning": 1,
    "lunch": 2,
    "afternoon-snack": 3,
    "afternoon": 3,
    "dinner": 4,
    "night-snack": 5,
    "night": 5,
}


class MFPError(RuntimeError):
    pass


@dataclass
class SearchResult:
    index: int
    food_id: str
    name: str
    description: str
    href: str
    version: str | None = None
    verified: bool = False
    weight_ids: list[str] | None = None


@dataclass
class RecentItem:
    index: int
    item_id: str
    food_id: str | None
    name: str
    checked_name: str
    quantity_name: str
    weight_name: str
    weight_options: list[tuple[str, str]]


class HTTPClient:
    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        cookie_header: str | None = None,
        cookie_jar_path: str | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent
        self.cookie_header = cookie_header
        handlers: list[urllib.request.BaseHandler] = []
        if cookie_jar_path:
            jar = http.cookiejar.MozillaCookieJar(os.path.expanduser(cookie_jar_path))
            if os.path.exists(os.path.expanduser(cookie_jar_path)):
                jar.load(ignore_discard=True, ignore_expires=True)
            else:
                raise MFPError(f"Cookie jar not found: {cookie_jar_path}")
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        self.opener = urllib.request.build_opener(*handlers)

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, dict[str, str]]:
        url = path_or_url if path_or_url.startswith("http") else self.base_url + path_or_url
        body = None
        request_headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if self.cookie_header:
            request_headers["Cookie"] = self.cookie_header
        if data is not None:
            body = urllib.parse.urlencode(data).encode()
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        if headers:
            request_headers.update(headers)

        req = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with self.opener.open(req, timeout=30) as response:
                return response.status, response.read().decode("utf-8", "replace"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            raise MFPError(f"{method} {url} failed with HTTP {exc.code}: {summarize_text(text, 300)}") from exc
        except urllib.error.URLError as exc:
            raise MFPError(f"{method} {url} failed: {exc.reason}") from exc


class LiveTabSessionClient:
    """Run MyFitnessPal operations inside a logged-in Chrome tab without exporting credentials."""

    def __init__(self, *, session: str, livetab_cmd: str = DEFAULT_LIVETAB_CMD) -> None:
        self.session = session
        self.livetab_cmd = livetab_cmd

    def command(self) -> list[str]:
        parts = shlex.split(self.livetab_cmd)
        if len(parts) == 1 and parts[0].endswith(".js"):
            return ["bun", parts[0]]
        return parts

    def eval_json(self, code: str) -> Any:
        cmd = [*self.command(), "eval", self.session, code]
        try:
            proc = subprocess.run(cmd, check=False, text=True, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MFPError(f"LiveTab eval failed: {exc}") from exc
        if proc.returncode != 0:
            raise MFPError(f"LiveTab eval failed: {proc.stderr.strip() or proc.stdout.strip()}")
        text = proc.stdout.strip()
        try:
            result = json.loads(text)
        except json.JSONDecodeError as exc:
            raise MFPError(f"LiveTab eval did not return JSON: {text[:300]}") from exc
        if isinstance(result, dict) and result.get("error"):
            raise MFPError(str(result["error"]))
        return result

    def auth_check(self) -> dict[str, Any]:
        return self.eval_json(
            """
            const ok = location.origin === 'https://www.myfitnesspal.com' &&
              /myfitnesspal\\.com$/.test(location.hostname) &&
              !!document.querySelector('a[href*="/food/diary"], a[href*="/account/logout"], form[action*="/food"]');
            return JSON.stringify({ok, href: location.href, title: document.title});
            """
        )

    def search(self, query: str, meal: int, date: str, limit: int = 10) -> list[dict[str, Any]]:
        return self.eval_json(session_search_js(query=query, meal=meal, date=date, limit=limit))

    def recent(self, meal: int, date: str) -> list[dict[str, Any]]:
        return self.eval_json(session_recent_js(meal=meal, date=date))

    def log_food(
        self,
        *,
        food_id: str,
        date: str,
        meal: int,
        quantity: str,
        weight_id: str,
        dry_run: bool,
    ) -> dict[str, Any]:
        return self.eval_json(
            session_log_food_js(
                food_id=food_id,
                date=date,
                meal=meal,
                quantity=quantity,
                weight_id=weight_id,
                dry_run=dry_run,
            )
        )

    def log_recent(
        self,
        *,
        select: int,
        date: str,
        meal: int,
        quantity: str,
        weight_id: str | None,
        dry_run: bool,
    ) -> dict[str, Any]:
        return self.eval_json(
            session_log_recent_js(
                select=select,
                date=date,
                meal=meal,
                quantity=quantity,
                weight_id=weight_id,
                dry_run=dry_run,
            )
        )

    def log_search(
        self,
        *,
        query: str,
        select: int,
        date: str,
        meal: int,
        quantity: str,
        weight_id: str | None,
        dry_run: bool,
    ) -> dict[str, Any]:
        return self.eval_json(
            session_log_search_js(
                query=query,
                select=select,
                date=date,
                meal=meal,
                quantity=quantity,
                weight_id=weight_id,
                dry_run=dry_run,
            )
        )


def today() -> str:
    return dt.date.today().isoformat()


def meal_id(value: str | int) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip().lower().replace("_", "-")
    if text.isdigit():
        number = int(text)
    else:
        if text not in MEALS:
            raise MFPError(f"Unknown meal {value!r}; use one of {', '.join(sorted(MEALS))} or 0-5")
        number = MEALS[text]
    if number < 0 or number > 5:
        raise MFPError("Meal must be in range 0-5")
    return number


def summarize_text(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", strip_tags(text)).strip()
    clean = re.sub(r'(AUTH_TOKEN\s*=\s*")[^"]+(")', r'\1<redacted>\2', clean)
    clean = re.sub(r'authenticity_token["\']?\s*(?:value=)?["\']?[-A-Za-z0-9_]{20,}', 'authenticity_token=<redacted>', clean)
    return clean[:limit] + ("..." if len(clean) > limit else "")


def strip_tags(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment))


def extract_csrf(page: str) -> str:
    match = re.search(r'name=["\']authenticity_token["\'][^>]*value=["\']([^"\']+)["\']', page)
    if match:
        return html.unescape(match.group(1))
    match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', page)
    if match:
        return html.unescape(match.group(1))
    raise MFPError("Could not find authenticity_token in MyFitnessPal page")


def extract_input_value(page: str, name: str, default: str = "") -> str:
    quoted = re.escape(name)
    match = re.search(
        rf'<(?:input|button)\b[^>]*name=["\']{quoted}["\'][^>]*value=["\']([^"\']*)["\']',
        page,
        flags=re.IGNORECASE,
    )
    if match:
        return html.unescape(match.group(1))
    return default


class SearchParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[SearchResult] = []
        self._in_li = False
        self._li_depth = 0
        self._current: dict[str, Any] | None = None
        self._capture_link = False
        self._texts: list[str] = []

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: v or "" for k, v in attrs_list}
        classes = set(attrs.get("class", "").split())
        if tag == "li" and "matched-food" in classes:
            self._in_li = True
            self._li_depth = 1
            href = ""
            self._current = {
                "href": href,
                "attrs": {},
                "link_text": [],
                "all_text": [],
            }
            return
        if not self._in_li:
            return
        if tag == "li":
            self._li_depth += 1
        if self._current is not None and tag == "a" and "search" in classes:
            self._capture_link = True
            self._current["href"] = attrs.get("href", "")
            self._current["attrs"] = attrs

    def handle_endtag(self, tag: str) -> None:
        if not self._in_li:
            return
        if tag == "a":
            self._capture_link = False
        if tag == "li":
            self._li_depth -= 1
            if self._li_depth <= 0:
                self._finish_result()

    def handle_data(self, data: str) -> None:
        if not self._in_li or self._current is None:
            return
        text = data.strip()
        if not text:
            return
        self._current["all_text"].append(text)
        if self._capture_link:
            self._current["link_text"].append(text)

    def _finish_result(self) -> None:
        current = self._current or {}
        attrs = current.get("attrs", {})
        href = current.get("href", "")
        food_id = attrs.get("data-external-id") or href.rstrip("/").split("/")[-1]
        if food_id and href:
            name = " ".join(current.get("link_text", [])).strip()
            all_text = [t for t in current.get("all_text", []) if t != name]
            weight_ids = [x for x in attrs.get("data-weight-ids", "").split(",") if x]
            self.results.append(
                SearchResult(
                    index=len(self.results) + 1,
                    food_id=food_id,
                    name=name or food_id,
                    description=" ".join(all_text[:3]).strip(),
                    href=href,
                    version=attrs.get("data-version") or None,
                    verified=attrs.get("data-verified") == "true",
                    weight_ids=weight_ids or None,
                )
            )
        self._in_li = False
        self._li_depth = 0
        self._current = None
        self._capture_link = False


class RecentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[RecentItem] = []
        self._inputs: dict[str, dict[str, str]] = {}
        self._values: dict[str, dict[str, str]] = {}
        self._select_name: str | None = None
        self._select_options: list[tuple[str, str]] = []
        self._food_texts: dict[str, list[str]] = {}
        self._last_item_id: str | None = None

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: v or "" for k, v in attrs_list}
        name = attrs.get("name", "")
        match = re.match(r"favorites\[(\d+)\]\[(food_id|checked|quantity|weight_id)\]", name)
        if match:
            item_id, kind = match.groups()
            self._last_item_id = item_id
            self._inputs.setdefault(item_id, {})[kind] = name
            if attrs.get("value"):
                self._values.setdefault(item_id, {})[kind] = attrs["value"]
            if kind == "weight_id" and tag == "select":
                self._select_name = name
                self._select_options = []
        if tag == "option" and self._select_name is not None:
            self._select_options.append((attrs.get("value", ""), ""))

    def handle_startendtag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs_list)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self._select_name:
            match = re.match(r"favorites\[(\d+)\]\[weight_id\]", self._select_name)
            if match:
                item_id = match.group(1)
                self._inputs.setdefault(item_id, {})["weight_options_json"] = json.dumps(self._select_options)
            self._select_name = None
            self._select_options = []

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self._select_name and self._select_options:
            value, old = self._select_options[-1]
            self._select_options[-1] = (value, f"{old} {text}".strip())
            return
        if self._last_item_id and text.lower() not in {"qty:", "of", "quick tools"}:
            self._food_texts.setdefault(self._last_item_id, []).append(text)

    def finalize(self) -> list[RecentItem]:
        items: list[RecentItem] = []
        for item_id, names in self._inputs.items():
            if "checked" not in names:
                continue
            texts = self._food_texts.get(item_id, [])
            name = texts[0] if texts else item_id
            options = json.loads(names.get("weight_options_json", "[]"))
            items.append(
                RecentItem(
                    index=len(items) + 1,
                    item_id=item_id,
                    food_id=self._values.get(item_id, {}).get("food_id"),
                    name=name,
                    checked_name=names.get("checked", f"favorites[{item_id}][checked]"),
                    quantity_name=names.get("quantity", f"favorites[{item_id}][quantity]"),
                    weight_name=names.get("weight_id", f"favorites[{item_id}][weight_id]"),
                    weight_options=[tuple(o) for o in options],
                )
            )
        return items


def page_title(page: str) -> str | None:
    match = re.search(r"<title[^>]*>(.*?)</title>", page, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return re.sub(r"\s+", " ", html.unescape(match.group(1))).strip()


def read_page_file(path: str) -> str:
    try:
        return pathlib.Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise MFPError(f"Could not read page file {path!r}: {exc}") from exc


def parse_recent_items(page: str) -> list[RecentItem]:
    parser = RecentParser()
    parser.feed(page)
    return parser.finalize()


def js_arg(value: Any) -> str:
    return json.dumps(value)


def session_runtime_js() -> str:
    return r"""
    const MFP = (() => {
      function assertMfp() {
        if (location.origin !== 'https://www.myfitnesspal.com') {
          throw new Error(`LiveTab session must be on www.myfitnesspal.com; current origin is ${location.origin}`);
        }
      }
      async function fetchText(path, options = {}) {
        assertMfp();
        const response = await fetch(path, { credentials: 'same-origin', ...options });
        const text = await response.text();
        if (!response.ok) throw new Error(`${options.method || 'GET'} ${path} failed with HTTP ${response.status}: ${text.replace(/\s+/g, ' ').slice(0, 240)}`);
        return text;
      }
      function addFoodPath(meal, date) {
        return `/food/add_to_diary?${new URLSearchParams({ meal: String(meal), date }).toString()}`;
      }
      function parseDoc(text) {
        return new DOMParser().parseFromString(text, 'text/html');
      }
      function csrf(doc) {
        const input = doc.querySelector('input[name="authenticity_token"]');
        const meta = doc.querySelector('meta[name="csrf-token"]');
        const token = input?.value || meta?.content;
        if (!token) throw new Error('Could not find authenticity_token');
        return token;
      }
      function inputValue(doc, name, fallback = '') {
        return doc.querySelector(`input[name="${CSS.escape(name)}"], button[name="${CSS.escape(name)}"]`)?.value || fallback;
      }
      function clean(text) {
        return (text || '')
          .replace(/(AUTH_TOKEN\s*=\s*")[^"]+(")/g, '$1<redacted>$2')
          .replace(/authenticity_token["']?\s*(?:value=)?["']?[-A-Za-z0-9_]{20,}/g, 'authenticity_token=<redacted>')
          .replace(/\s+/g, ' ')
          .trim();
      }
      async function addFoodDoc(meal, date) {
        return parseDoc(await fetchText(addFoodPath(meal, date)));
      }
      function parseSearchResults(text, limit) {
        const doc = parseDoc(text);
        return [...doc.querySelectorAll('li.matched-food a.search')].slice(0, limit).map((a, index) => {
          const li = a.closest('li');
          const name = clean(a.textContent) || a.dataset.externalId || '';
          const allText = clean(li?.textContent || '');
          const description = clean(allText.replace(name, '')).slice(0, 300);
          const weightIds = (a.dataset.weightIds || '').split(',').filter(Boolean);
          return {
            index: index + 1,
            food_id: a.dataset.externalId || (a.getAttribute('href') || '').split('/').filter(Boolean).pop() || '',
            name,
            description,
            href: a.getAttribute('href') || '',
            version: a.dataset.version || null,
            verified: a.dataset.verified === 'true',
            weight_ids: weightIds.length ? weightIds : null,
          };
        }).filter(item => item.food_id);
      }
      async function search(query, meal, date, limit) {
        const doc = await addFoodDoc(meal, date);
        const body = new URLSearchParams({
          authenticity_token: csrf(doc),
          meal: String(meal),
          date,
          search: query,
        });
        return parseSearchResults(await fetchText('/food/search', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body,
        }), limit);
      }
      function parseRecentDoc(doc) {
        const byId = new Map();
        for (const el of doc.querySelectorAll('input[name^="favorites["], select[name^="favorites["]')) {
          const match = el.name.match(/^favorites\[(\d+)\]\[(food_id|checked|quantity|weight_id)\]$/);
          if (!match) continue;
          const [, itemId, kind] = match;
          const item = byId.get(itemId) || { item_id: itemId, fields: {}, values: {}, weight_options: [] };
          item.fields[kind] = el.name;
          if (kind === 'food_id' && el.value) item.food_id = el.value;
          if (kind === 'weight_id') {
            item.weight_options = [...el.querySelectorAll('option')].map(option => [option.value, clean(option.textContent)]);
          }
          byId.set(itemId, item);
        }
        const items = [...byId.values()].filter(item => item.fields.checked).map((item, index) => {
          const checked = doc.querySelector(`[name="${CSS.escape(item.fields.checked)}"]`);
          const row = checked?.closest('tr, li, div') || checked?.parentElement;
          const rowText = clean(row?.textContent || '');
          const optionText = item.weight_options.map(([, text]) => text).filter(Boolean);
          let name = rowText;
          for (const remove of ['Qty:', 'of', ...optionText]) name = clean(name.replace(remove, ' '));
          if (!name) name = item.food_id || item.item_id;
          return {
            index: index + 1,
            item_id: item.item_id,
            food_id: item.food_id || null,
            name,
            checked_name: item.fields.checked,
            quantity_name: item.fields.quantity || `favorites[${item.item_id}][quantity]`,
            weight_name: item.fields.weight_id || `favorites[${item.item_id}][weight_id]`,
            weight_options: item.weight_options,
          };
        });
        return items;
      }
      async function recent(meal, date) {
        return parseRecentDoc(await addFoodDoc(meal, date));
      }
      function redacted(payload) {
        return Object.fromEntries(Object.entries(payload).map(([key, value]) => [key, key === 'authenticity_token' ? '<redacted>' : value]));
      }
      async function logFood(payload, dryRun) {
        if (dryRun) return { dry_run: true, post: '/food/add', payload };
        const text = await fetchText('/food/add', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: new URLSearchParams(payload),
        });
        return { ok: true, post: '/food/add', response: clean(text).slice(0, 500) };
      }
      async function logRecent(select, meal, date, quantity, weightId, dryRun) {
        const doc = await addFoodDoc(meal, date);
        const items = parseRecentDoc(doc);
        const selected = items[select - 1];
        if (!selected) throw new Error(`Selection ${select} out of range; got ${items.length} recent items`);
        const chosenWeightId = weightId || selected.weight_options?.[0]?.[0];
        if (!chosenWeightId) throw new Error('No weight id discovered for selected recent item');
        const payload = {
          authenticity_token: csrf(doc),
          meal: String(meal),
          date,
          add: inputValue(doc, 'add', 'Add Checked'),
          [selected.checked_name]: '1',
          [selected.quantity_name]: quantity,
          [selected.weight_name]: chosenWeightId,
        };
        if (selected.food_id) payload[`favorites[${selected.item_id}][food_id]`] = selected.food_id;
        if (dryRun) return { dry_run: true, selected, post: '/food/add_favorites', payload: redacted(payload) };
        const text = await fetchText('/food/add_favorites', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: new URLSearchParams(payload),
        });
        return { ok: true, selected, post: '/food/add_favorites', response: clean(text).slice(0, 500) };
      }
      return { search, recent, logFood, logRecent };
    })();
    """


def session_code(body: str) -> str:
    return "return (async () => {\n" + session_runtime_js() + "\n" + body + "\n})();"


def session_search_js(*, query: str, meal: int, date: str, limit: int) -> str:
    return session_code(
        f"return JSON.stringify(await MFP.search({js_arg(query)}, {js_arg(meal)}, {js_arg(date)}, {js_arg(limit)}));"
    )


def session_recent_js(*, meal: int, date: str) -> str:
    return session_code(f"return JSON.stringify(await MFP.recent({js_arg(meal)}, {js_arg(date)}));")


def session_log_food_js(*, food_id: str, date: str, meal: int, quantity: str, weight_id: str, dry_run: bool) -> str:
    payload = {
        "food_entry[food_id]": food_id,
        "food_entry[date]": date,
        "food_entry[quantity]": quantity,
        "food_entry[weight_id]": weight_id,
        "food_entry[meal_id]": str(meal),
    }
    return session_code(f"return JSON.stringify(await MFP.logFood({js_arg(payload)}, {js_arg(dry_run)}));")


def session_log_recent_js(
    *, select: int, date: str, meal: int, quantity: str, weight_id: str | None, dry_run: bool
) -> str:
    return session_code(
        "return JSON.stringify(await MFP.logRecent("
        + f"{js_arg(select)}, {js_arg(meal)}, {js_arg(date)}, {js_arg(quantity)}, {js_arg(weight_id)}, {js_arg(dry_run)}));"
    )


def session_log_search_js(
    *, query: str, select: int, date: str, meal: int, quantity: str, weight_id: str | None, dry_run: bool
) -> str:
    return session_code(
        f"const results = await MFP.search({js_arg(query)}, {js_arg(meal)}, {js_arg(date)}, {js_arg(max(select, 1))});\n"
        + f"const selected = results[{js_arg(select - 1)}];\n"
        + "if (!selected) throw new Error(`Selection out of range; got ${results.length} search results`);\n"
        + f"const chosenWeightId = {js_arg(weight_id)} || (selected.weight_ids && selected.weight_ids[0]);\n"
        + "if (!chosenWeightId) throw new Error('No weight id discovered for selected food');\n"
        + "const payload = {\n"
        + "  'food_entry[food_id]': selected.food_id,\n"
        + f"  'food_entry[date]': {js_arg(date)},\n"
        + f"  'food_entry[quantity]': {js_arg(quantity)},\n"
        + "  'food_entry[weight_id]': chosenWeightId,\n"
        + f"  'food_entry[meal_id]': {js_arg(str(meal))},\n"
        + "};\n"
        + f"const result = await MFP.logFood(payload, {js_arg(dry_run)});\n"
        + "return JSON.stringify({ ...result, selected });"
    )


def auth_config_status(args: argparse.Namespace) -> dict[str, Any]:
    jar_path = os.path.expanduser(args.cookie_jar) if args.cookie_jar else None
    return {
        "cookie_header_configured": bool(args.cookie_header),
        "cookie_jar_configured": bool(args.cookie_jar),
        "cookie_jar_exists": bool(jar_path and os.path.exists(jar_path)),
        "cookie_jar_path": jar_path,
    }


def offline_recent_smoke(args: argparse.Namespace, page: str) -> dict[str, Any]:
    meal = meal_id(args.meal)
    items = parse_recent_items(page)
    selected = items[0] if items else None
    payload: dict[str, str] | None = None
    if selected:
        weight_id = (selected.weight_options or [(None, "")])[0][0]
        if weight_id:
            payload = dry_run_client(args).build_log_recent_payload(
                page=page,
                item=selected,
                date=args.date,
                meal=meal,
                quantity=args.quantity,
                weight_id=weight_id,
            )
    return {
        "ok": bool(payload),
        "recent_items": len(items),
        "selected": asdict(selected) if selected else None,
        "dry_run": {"post": "/food/add_favorites", "payload": redact_payload(payload)} if payload else None,
    }


class MyFitnessPalClient:
    def __init__(self, http: HTTPClient) -> None:
        self.http = http

    def add_food_page(self, meal: int, date: str) -> str:
        query = urllib.parse.urlencode({"meal": str(meal), "date": date})
        return self.http.request("GET", f"/food/add_to_diary?{query}")[1]

    def auth_check(self) -> dict[str, Any]:
        status, page, headers = self.http.request("GET", "/food/diary")
        title = page_title(page)
        looks_authenticated = any(
            marker in page
            for marker in (
                "/account/logout",
                'href="/food/diary"',
                "Food Diary",
                "/food/add_to_diary",
            )
        )
        return {
            "ok": bool(status == 200 and looks_authenticated),
            "status": status,
            "title": title,
            "location": headers.get("Location"),
        }

    def search(self, query: str, meal: int, date: str) -> list[SearchResult]:
        page = self.add_food_page(meal, date)
        token = extract_csrf(page)
        _, result_page, _ = self.http.request(
            "POST",
            "/food/search",
            data={
                "authenticity_token": token,
                "meal": str(meal),
                "date": date,
                "search": query,
            },
            headers={"Referer": f"{self.http.base_url}/food/add_to_diary?meal={meal}"},
        )
        parser = SearchParser()
        parser.feed(result_page)
        return parser.results

    def recent(self, meal: int, date: str) -> list[RecentItem]:
        page = self.add_food_page(meal, date)
        return parse_recent_items(page)

    def auth_token(self) -> dict[str, Any]:
        _, text, _ = self.http.request(
            "GET",
            "/user/auth_token",
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MFPError(f"Could not parse /user/auth_token JSON: {summarize_text(text, 200)}") from exc

    def food_detail(self, result: SearchResult) -> dict[str, Any]:
        auth = self.auth_token()
        token = auth.get("access_token") or auth.get("auth_token") or auth.get("token")
        user_id = str(auth.get("user_id") or auth.get("user", {}).get("id") or "")
        if not token:
            raise MFPError("/user/auth_token did not expose a recognized API token field")
        params = {
            "fields[]": ["nutritional_contents", "serving_sizes", "confirmations"],
        }
        flat_params: list[tuple[str, str]] = []
        if result.version:
            flat_params.append(("version", result.version))
        for key, values in params.items():
            flat_params.extend((key, value) for value in values)
        path = f"{API_URL}/v2/foods/{urllib.parse.quote(result.food_id)}?{urllib.parse.urlencode(flat_params)}"
        _, text, _ = self.http.request(
            "GET",
            path,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
                "mfp-client-id": "mfp-main-js",
                **({"mfp-user-id": user_id} if user_id else {}),
            },
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MFPError(f"Could not parse food detail JSON: {summarize_text(text, 200)}") from exc

    def build_log_payload(
        self,
        *,
        food_id: str,
        date: str,
        meal: int,
        quantity: str,
        weight_id: str,
    ) -> dict[str, str]:
        return {
            "food_entry[food_id]": food_id,
            "food_entry[date]": date,
            "food_entry[quantity]": quantity,
            "food_entry[weight_id]": weight_id,
            "food_entry[meal_id]": str(meal),
        }

    def build_log_recent_payload(
        self,
        *,
        page: str,
        item: RecentItem,
        date: str,
        meal: int,
        quantity: str,
        weight_id: str,
    ) -> dict[str, str]:
        payload = {
            "authenticity_token": extract_csrf(page),
            "meal": str(meal),
            "date": date,
            "add": extract_input_value(page, "add", "Add Checked"),
            item.checked_name: "1",
            item.quantity_name: quantity,
            item.weight_name: weight_id,
        }
        if item.food_id:
            payload[f"favorites[{item.item_id}][food_id]"] = item.food_id
        return payload

    def log_food(self, payload: dict[str, str]) -> str:
        _, text, _ = self.http.request(
            "POST",
            "/food/add",
            data=payload,
            headers={"Referer": f"{self.http.base_url}/food/search"},
        )
        return text

    def log_recent(self, payload: dict[str, str], meal: int, date: str) -> str:
        query = urllib.parse.urlencode({"meal": str(meal), "date": date})
        _, text, _ = self.http.request(
            "POST",
            "/food/add_favorites",
            data=payload,
            headers={"Referer": f"{self.http.base_url}/food/add_to_diary?{query}"},
        )
        return text


def print_output(value: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, indent=2, sort_keys=True))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, SearchResult):
                verified = " verified" if item.verified else ""
                print(f"{item.index}. {item.name} [{item.food_id}]{verified}")
                if item.description:
                    print(f"   {item.description}")
                if item.version:
                    print(f"   version={item.version}")
                if item.weight_ids:
                    print(f"   weight_ids={','.join(item.weight_ids)}")
            elif isinstance(item, RecentItem):
                first_weight = item.weight_options[0] if item.weight_options else ("", "")
                print(f"{item.index}. {item.name} [favorite {item.item_id}]")
                if item.food_id:
                    print(f"   food_id={item.food_id}")
                if first_weight[0] or first_weight[1]:
                    print(f"   default_weight={first_weight[1] or first_weight[0]} ({first_weight[0]})")
            else:
                print(item)
    else:
        print(value)


def add_common_auth_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cookie-header", default=os.environ.get("MFP_COOKIE"), help="Raw Cookie header or MFP_COOKIE")
    parser.add_argument("--cookie-jar", default=os.environ.get("MFP_COOKIE_JAR"), help="Netscape cookies.txt path")
    parser.add_argument("--session", help="LiveTab session id; Chrome keeps cookies and the CLI receives sanitized results")
    parser.add_argument(
        "--livetab-cmd",
        default=os.environ.get("LIVETAB_CMD", DEFAULT_LIVETAB_CMD),
        help='LiveTab command for --session mode, e.g. "livetab" or "bun /path/to/livetab.js"',
    )
    parser.add_argument("--livetab-bin", dest="livetab_cmd", help=argparse.SUPPRESS)
    parser.add_argument("--base-url", default=BASE_URL)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MyFitnessPal food search and diary logging")
    add_common_auth_args(parser)
    parser.add_argument("--json", action="store_true", help="Print JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("auth-check", help="Check whether supplied cookies can access the food diary")

    doctor = sub.add_parser("doctor", help="Report auth setup and optionally run live/offline checks")
    doctor.add_argument("--meal", default="breakfast")
    doctor.add_argument("--date", default=today())
    doctor.add_argument("--quantity", default="1")
    doctor.add_argument("--page-file", help="Run offline recent payload smoke test from saved add-food HTML")
    doctor.add_argument("--live", action="store_true", help="Also make an authenticated /food/diary request")

    search = sub.add_parser("search", help="Search foods")
    search.add_argument("query")
    search.add_argument("--meal", default="breakfast")
    search.add_argument("--date", default=today())
    search.add_argument("--limit", type=int, default=10)

    recent = sub.add_parser("recent", help="List recent/favorite foods visible on the add-food page")
    recent.add_argument("--meal", default="breakfast")
    recent.add_argument("--date", default=today())
    recent.add_argument("--page-file", help="Parse a saved add-food HTML page instead of making an authenticated request")

    detail = sub.add_parser("detail", help="Fetch API detail for a searched food")
    detail.add_argument("query")
    detail.add_argument("--select", type=int, default=1)
    detail.add_argument("--meal", default="breakfast")
    detail.add_argument("--date", default=today())

    log_search = sub.add_parser("log-search", help="Search and log the selected result")
    log_search.add_argument("query")
    log_search.add_argument("--select", type=int, default=1)
    log_search.add_argument("--meal", default="breakfast")
    log_search.add_argument("--date", default=today())
    log_search.add_argument("--quantity", default="1")
    log_search.add_argument("--weight-id")
    log_search.add_argument("--yes", action="store_true", help="Actually post to /food/add")

    log_recent = sub.add_parser("log-recent", help="Log a recent/favorite item from the add-food page")
    log_recent.add_argument("--select", type=int, default=1)
    log_recent.add_argument("--meal", default="breakfast")
    log_recent.add_argument("--date", default=today())
    log_recent.add_argument("--quantity", default="1")
    log_recent.add_argument("--weight-id")
    log_recent.add_argument("--page-file", help="Build payload from a saved add-food HTML page")
    log_recent.add_argument("--yes", action="store_true", help="Actually post to /food/add_favorites")

    log_food = sub.add_parser("log-food", help="Log a known food id")
    log_food.add_argument("food_id")
    log_food.add_argument("--meal", default="breakfast")
    log_food.add_argument("--date", default=today())
    log_food.add_argument("--quantity", default="1")
    log_food.add_argument("--weight-id", required=True)
    log_food.add_argument("--yes", action="store_true", help="Actually post to /food/add")

    return parser


def make_client(args: argparse.Namespace) -> MyFitnessPalClient:
    if not args.cookie_header and not args.cookie_jar:
        raise MFPError("Authentication required: set MFP_COOKIE or MFP_COOKIE_JAR, or pass --cookie-header/--cookie-jar")
    return MyFitnessPalClient(
        HTTPClient(
            base_url=args.base_url,
            cookie_header=args.cookie_header,
            cookie_jar_path=args.cookie_jar,
        )
    )


def dry_run_client(args: argparse.Namespace) -> MyFitnessPalClient:
    return MyFitnessPalClient(
        HTTPClient(base_url=args.base_url, cookie_header=args.cookie_header, cookie_jar_path=args.cookie_jar)
    )


def session_client(args: argparse.Namespace) -> LiveTabSessionClient:
    if not args.session:
        raise MFPError("Session mode requires --session <livetab-session-id>")
    return LiveTabSessionClient(session=args.session, livetab_cmd=args.livetab_cmd)


def handle_session_command(args: argparse.Namespace) -> bool:
    if not args.session:
        return False
    client = session_client(args)
    if args.command == "auth-check":
        print_output(client.auth_check(), as_json=True)
    elif args.command == "doctor":
        report: dict[str, Any] = {
            "auth": auth_config_status(args),
            "session_auth": client.auth_check(),
            "offline_recent": None,
        }
        if args.page_file:
            report["offline_recent"] = offline_recent_smoke(args, read_page_file(args.page_file))
        print_output(report, as_json=True)
    elif args.command == "search":
        print_output(client.search(args.query, meal_id(args.meal), args.date, args.limit), as_json=True)
    elif args.command == "recent":
        if args.page_file:
            return False
        print_output(client.recent(meal_id(args.meal), args.date), as_json=True)
    elif args.command == "detail":
        results = client.search(args.query, meal_id(args.meal), args.date, args.select)
        selected = select_index(results, args.select)
        print_output(selected, as_json=True)
    elif args.command == "log-search":
        print_output(
            client.log_search(
                query=args.query,
                select=args.select,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=args.weight_id,
                dry_run=not args.yes,
            ),
            as_json=True,
        )
    elif args.command == "log-recent":
        if args.page_file and not args.yes:
            return False
        print_output(
            client.log_recent(
                select=args.select,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=args.weight_id,
                dry_run=not args.yes,
            ),
            as_json=True,
        )
    elif args.command == "log-food":
        print_output(
            client.log_food(
                food_id=args.food_id,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=args.weight_id,
                dry_run=not args.yes,
            ),
            as_json=True,
        )
    else:
        raise MFPError(f"Unsupported session command: {args.command}")
    return True


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if handle_session_command(args):
            return 0
        if args.command == "log-food" and not args.yes:
            payload = dry_run_client(args).build_log_payload(
                food_id=args.food_id,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=args.weight_id,
            )
            print_output({"dry_run": True, "post": "/food/add", "payload": payload}, as_json=True)
            return 0
        if args.command == "doctor":
            report: dict[str, Any] = {
                "auth": auth_config_status(args),
                "live_auth": None,
                "offline_recent": None,
            }
            if args.page_file:
                report["offline_recent"] = offline_recent_smoke(args, read_page_file(args.page_file))
            if args.live:
                client = make_client(args)
                report["live_auth"] = client.auth_check()
            print_output(report, as_json=True)
            return 0
        if args.command == "recent" and args.page_file:
            items = parse_recent_items(read_page_file(args.page_file))
            print_output([asdict(i) for i in items] if args.json else items, as_json=args.json)
            return 0
        if args.command == "log-recent" and args.page_file and not args.yes:
            page = read_page_file(args.page_file)
            selected = select_index(parse_recent_items(page), args.select)
            weight_id = args.weight_id or (selected.weight_options or [(None, "")])[0][0]
            if not weight_id:
                raise MFPError("No weight id discovered for selected recent item; pass --weight-id")
            payload = dry_run_client(args).build_log_recent_payload(
                page=page,
                item=selected,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=weight_id,
            )
            print_output(
                {
                    "dry_run": True,
                    "selected": asdict(selected),
                    "post": "/food/add_favorites",
                    "payload": redact_payload(payload),
                },
                as_json=True,
            )
            return 0
        client = make_client(args)
        if args.command == "auth-check":
            print_output(client.auth_check(), as_json=True)
        elif args.command == "search":
            results = client.search(args.query, meal_id(args.meal), args.date)[: args.limit]
            print_output([asdict(r) for r in results] if args.json else results, as_json=args.json)
        elif args.command == "recent":
            items = client.recent(meal_id(args.meal), args.date)
            print_output([asdict(i) for i in items] if args.json else items, as_json=args.json)
        elif args.command == "detail":
            results = client.search(args.query, meal_id(args.meal), args.date)
            selected = select_index(results, args.select)
            print_output(client.food_detail(selected), as_json=True)
        elif args.command == "log-search":
            results = client.search(args.query, meal_id(args.meal), args.date)
            selected = select_index(results, args.select)
            weight_id = args.weight_id or (selected.weight_ids or [None])[0]
            if not weight_id:
                raise MFPError("No weight id discovered for selected food; pass --weight-id")
            payload = client.build_log_payload(
                food_id=selected.food_id,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=weight_id,
            )
            if not args.yes:
                print_output({"dry_run": True, "selected": asdict(selected), "post": "/food/add", "payload": payload}, as_json=True)
            else:
                response = client.log_food(payload)
                print_output({"ok": True, "response": summarize_text(response, 500)}, as_json=True)
        elif args.command == "log-recent":
            meal = meal_id(args.meal)
            page = read_page_file(args.page_file) if args.page_file else client.add_food_page(meal, args.date)
            selected = select_index(parse_recent_items(page), args.select)
            weight_id = args.weight_id or (selected.weight_options or [(None, "")])[0][0]
            if not weight_id:
                raise MFPError("No weight id discovered for selected recent item; pass --weight-id")
            payload = client.build_log_recent_payload(
                page=page,
                item=selected,
                date=args.date,
                meal=meal,
                quantity=args.quantity,
                weight_id=weight_id,
            )
            if not args.yes:
                print_output(
                    {
                        "dry_run": True,
                        "selected": asdict(selected),
                        "post": "/food/add_favorites",
                        "payload": redact_payload(payload),
                    },
                    as_json=True,
                )
            else:
                response = client.log_recent(payload, meal, args.date)
                print_output({"ok": True, "response": summarize_text(response, 500)}, as_json=True)
        elif args.command == "log-food":
            payload = client.build_log_payload(
                food_id=args.food_id,
                date=args.date,
                meal=meal_id(args.meal),
                quantity=args.quantity,
                weight_id=args.weight_id,
            )
            if not args.yes:
                print_output({"dry_run": True, "post": "/food/add", "payload": payload}, as_json=True)
            else:
                response = client.log_food(payload)
                print_output({"ok": True, "response": summarize_text(response, 500)}, as_json=True)
        return 0
    except MFPError as exc:
        print(f"mfp: error: {exc}", file=sys.stderr)
        return 2


def select_index(items: list[Any], index: int) -> Any:
    if index < 1 or index > len(items):
        raise MFPError(f"Selection {index} out of range; got {len(items)} results")
    return items[index - 1]


def redact_payload(payload: dict[str, str]) -> dict[str, str]:
    return {key: ("<redacted>" if key == "authenticity_token" else value) for key, value in payload.items()}


if __name__ == "__main__":
    raise SystemExit(main())
