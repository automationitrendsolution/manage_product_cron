"""Records what the products page is made of, so the scraper is built on facts.

Saves to ``data/inspect/<time>/page-1`` and ``page-2``:

* ``page.png``         what the page looked like
* ``structure.json``   tables, rows, controls, headings and text (per frame)
* ``responses.json``   everything the page fetched in the background
* ``response-NN.json`` the content of those that were JSON

It clicks nothing.  The files hold real account data and stay on this computer
(git-ignored).  In the JSON files, values under credential-like keys are masked
and URL query values are dropped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError, Page

from .browser import safe_url
from .feed import Answer
from .logging_config import get_logger

logger = get_logger("inspector")

#: How long the page may take to load, and how long it must stay unchanged.
LOAD_TIMEOUT_SECONDS = 45
STABLE_SECONDS = 4


def save_page(page: Page, answers: list[Answer], folder: Path) -> None:
    """Save the open page and the background data it loaded."""
    folder.mkdir(parents=True)
    page.screenshot(path=str(folder / "page.png"), full_page=True)
    frames = []
    for frame in page.frames:
        try:
            frames.append({"url": safe_url(frame.url), **frame.evaluate(_STRUCTURE_JS)})
        except PlaywrightError as exc:
            logger.debug("Could not read a frame: %s", exc)
    _write_json(folder / "structure.json", {"title": page.title(), "frames": frames})
    index = []
    for number, answer in enumerate(answers, start=1):
        entry: dict[str, Any] = {"method": answer.method, "path": answer.path,
                                 "query_names": answer.query_names, "status": answer.status}
        if answer.body is not None:
            entry["file"] = f"response-{number:02d}.json"
            _write_json(folder / entry["file"], answer.body)
        index.append(entry)
    _write_json(folder / "responses.json", index)


def wait_until_stable(page: Page) -> bool:
    previous, unchanged = -1, 0
    for _ in range(LOAD_TIMEOUT_SECONDS):
        try:
            size = page.evaluate(_SIZE_JS)
        except PlaywrightError:
            size = -1  # navigating
        unchanged = unchanged + 1 if size == previous and size > 0 else 0
        if unchanged >= STABLE_SECONDS:
            return True
        previous = size
        page.wait_for_timeout(1_000)
    return False


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")


#: Total elements on the page, shadow roots included.
_SIZE_JS = r"""
() => {
  let n = 0;
  const walk = root => {
    for (const el of root.querySelectorAll('*')) { n++; if (el.shadowRoot) walk(el.shadowRoot); }
  };
  walk(document);
  return n;
}
"""

#: Headings, controls and table rows, descending into open shadow roots
#: (Seller Central's "kat-*" components).
_STRUCTURE_JS = r"""
() => {
  const controls = [], rows = [];
  const clean = (s, n) => (s || '').trim().replace(/\s+/g, ' ').slice(0, n) || undefined;
  const isRow = el => /^(tr|kat-table-row)$/i.test(el.tagName) || el.getAttribute('role') === 'row';
  const wanted = /^(button|a|input|select|option|label|kat-[a-z-]+|h[1-4]|table)$/i;
  const walk = (root, depth) => {
    for (const el of root.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        const attrs = {};
        for (const a of el.getAttributeNames())
          if (/^(id|class|role|aria-label|label|name|type|page|total-items|items-per-page|data-test.*)$/.test(a))
            attrs[a] = (el.getAttribute(a) || '').slice(0, 120);
        const tag = el.tagName.toLowerCase();
        if (isRow(el))
          rows.push({tag, depth, attrs, cells: Array.from(el.children).slice(0, 30).map(
            c => ({tag: c.tagName.toLowerCase(), text: clean(c.innerText, 300)}))});
        else if (wanted.test(tag) || el.getAttribute('role'))
          controls.push({tag, depth, attrs, text: clean(el.innerText, 120)});
      }
      if (el.shadowRoot) walk(el.shadowRoot, depth + 1);
    }
  };
  walk(document, 0);
  return {row_count: rows.length, rows: rows.slice(0, 60), controls: controls.slice(0, 1500),
          text: clean(document.body && document.body.innerText, 20000)};
}
"""
