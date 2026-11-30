"""Static DOM-id cross-check: every getElementById("x").textContent-style write
must target an id that exists in the rendered templates.

Regression test for the stake-button crash ("Cannot set properties of null"):
the handler wrote to #my-stake, which never existed in disputes.html.
Optional-chained access (el?.) is exempt — only direct property writes are checked.

Run with: python manage.py test tests.test_template_ids
"""

import re
from pathlib import Path

from django.test import TestCase

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

# getElementById("x") followed by a property write on the same expression.
WRITE_RE = re.compile(r"""getElementById\(\s*["']([\w-]+)["']\s*\)\s*\.""")
ID_RE = re.compile(r"""\bid\s*=\s*["']([\w-]+)["']""")


class TemplateIdTests(TestCase):
    def test_all_direct_dom_writes_have_targets(self):
        missing = []
        id_files: dict[str, set[str]] = {}
        for html in TEMPLATES.rglob("*.html"):
            text = html.read_text()
            ids = set(ID_RE.findall(text))
            for m in WRITE_RE.finditer(text):
                target, line_end = m.group(1), m.end()
                # Optional chaining (?.) after ) is safe — skip.
                tail = text[m.start():m.start() + len(m.group(0)) + 2]
                if "?." in tail:
                    continue
                # id defined in this file or in base.html (global chrome)?
                base_ids = id_files.setdefault(
                    "base", set(ID_RE.findall((TEMPLATES / "base.html").read_text()))
                )
                if target not in ids and target not in base_ids:
                    missing.append(f"{html.name}: #{target}")
        self.assertEqual(missing, [], f"getElementById targets with no matching id: {missing}")
