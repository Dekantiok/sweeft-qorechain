"""Template style guards: no invisible-button class conflicts.

`text-ink` (#f5f5f5) sorts after `text-black` in the compiled stylesheet, so
any element carrying both renders near-white text — invisible on the white
primary buttons. This scans every template for the coexistence.

Run with: python manage.py test tests.test_template_styles
"""

from __future__ import annotations

from pathlib import Path

from django.test import SimpleTestCase


class ButtonContrastTests(SimpleTestCase):
    def test_no_white_button_carries_text_ink(self):
        root = Path(__file__).resolve().parent.parent / "templates"
        offenders = []
        for path in sorted(root.rglob("*.html")):
            for lineno, line in enumerate(
                path.read_text().splitlines(), start=1
            ):
                if "text-black" in line and "text-ink" in line:
                    offenders.append(f"{path.relative_to(root)}:{lineno}")
        self.assertEqual(offenders, [])
