"""
Page perception — turns the live DOM into a compact, model-readable
observation: a single numbered list mixing two kinds of elements —

- "control": something clickable/fillable (link, button, input, select,
  textarea) — the accessibility-tree-lite view the agent acts on.
- "text": a read-only label/value pair (in this app, a 2-cell <table> row
  like "Savings Balance" | "$8942.50") — the only way to name a specific
  piece of *readable* page data so the `extract` action can bind an output
  to exactly where it came from, not just to free text the model
  transcribed. This app's tables happen to be consistently 2-cell
  label/value rows; a different legacy surface (nested tables, dl/dt/dd,
  div soup) would need a different text-region heuristic here — the seam
  this module exists to isolate. See REPORT.md "Heterogeneity" for more.

`INTERACTIVE_SELECTOR` is shared with agent/actions.py: control refs are
resolved back to a live element via `page.locator(INTERACTIVE_SELECTOR)
.nth(ref)`. Text refs aren't Locator-addressable (a <tr> isn't in that
selector) — they're re-read directly via `read_ref_value()`, which
re-snapshots the DOM with the exact same logic used here so the same ref
always means the same element within one step.
"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page
from pydantic import BaseModel

INTERACTIVE_SELECTOR = "a[href], button, input:not([type=hidden]), select, textarea"

# Evaluated in the page once per observation (and again, cheaply, whenever
# `extract` needs to re-read a value). Controls are numbered first, then
# qualifying 2-cell table rows are appended — so a ref is stable for the
# lifetime of one unchanged DOM, which is all this discovery loop needs.
_SNAPSHOT_JS = """
(selector) => {
  const controls = Array.from(document.querySelectorAll(selector));
  const items = controls.map((el) => {
    const tag = el.tagName.toLowerCase();
    const type = el.getAttribute('type') || '';
    const name = el.getAttribute('name') || '';
    const id = el.getAttribute('id') || '';
    let text = (el.innerText || el.textContent || '').trim();
    if (tag === 'input' && (type === 'submit' || type === 'button')) {
      text = el.value || text;
    }
    let value = '';
    if (tag === 'input' || tag === 'select' || tag === 'textarea') {
      value = el.value !== undefined ? String(el.value) : '';
    }
    let context = '';
    const row = el.closest('tr') || el.closest('form') || el.parentElement;
    if (row) {
      context = (row.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 200);
    }
    let options = null;
    if (tag === 'select') {
      options = Array.from(el.options).map((o) => o.value);
    }
    return { kind: 'control', tag, type, name, id, text, value, label: '', context, options };
  });

  const controlSet = new Set(controls);
  const rows = Array.from(document.querySelectorAll('table tr'));
  for (const row of rows) {
    const cells = Array.from(row.children).filter((c) => c.tagName === 'TD');
    if (cells.length !== 2) continue;
    const hasNestedControl = cells.some((c) => c.querySelector(selector) || controlSet.has(c));
    if (hasNestedControl) continue;
    const label = (cells[0].innerText || '').trim();
    const value = (cells[1].innerText || '').trim();
    if (!label) continue;
    items.push({
      kind: 'text', tag: 'tr', type: '', name: '', id: '',
      text: `${label}: ${value}`, value, label, context: (row.innerText || '').trim(), options: null,
    });
  }

  return items.map((item, idx) => Object.assign({ ref: idx }, item));
}
"""


class ElementRef(BaseModel):
    ref: int
    kind: str  # "control" | "text"
    tag: str
    type: str = ""
    name: str = ""
    id: str = ""
    text: str = ""
    value: str = ""
    label: str = ""
    context: str = ""
    options: list[str] | None = None


class PageObservation(BaseModel):
    url: str
    title: str
    elements: list[ElementRef]
    visible_text: str


def _snapshot(page: Page) -> list[dict[str, Any]]:
    return page.evaluate(_SNAPSHOT_JS, INTERACTIVE_SELECTOR)


def observe(page: Page, *, visible_text_limit: int = 3000) -> PageObservation:
    raw = _snapshot(page)
    elements = [ElementRef(**e) for e in raw]
    visible_text = page.locator("body").inner_text()[:visible_text_limit]
    return PageObservation(url=page.url, title=page.title(), elements=elements, visible_text=visible_text)


def read_ref_value(page: Page, ref: int) -> str:
    """Re-snapshots the DOM and returns the current value/text for `ref` —
    used by the `extract` action so a read always reflects the live page
    at the moment of extraction, not a cached observation."""
    raw = _snapshot(page)
    if ref < 0 or ref >= len(raw):
        raise IndexError(f"ref {ref} out of range (0..{len(raw) - 1})")
    item = raw[ref]
    return item.get("value") or item.get("text") or ""
