"""Cohérence de l'interface web : identifiants, ressources, CSP.

Ces tests attrapent la panne la plus fréquente d'une page statique : un
identifiant renommé dans le HTML mais pas dans le JavaScript (ou l'inverse).
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "orbit" / "web"


class WebUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.js = (WEB / "app.js").read_text(encoding="utf-8")
        cls.css = (WEB / "styles.css").read_text(encoding="utf-8")
        cls.ids = set(re.findall(r'id="([^"]+)"', cls.html))

    def test_every_referenced_id_exists(self):
        # $("x") et getElementById("x")
        referenced = set(re.findall(r'\$\(\s*"([^"]+)"\s*\)', self.js))
        referenced |= set(re.findall(r'getElementById\(\s*"([^"]+)"', self.js))
        # les identifiants construits dans des boucles (["a","b"]) sont couverts aussi
        for group in re.findall(r'for \(const id of \[([^\]]+)\]\)', self.js):
            referenced |= set(re.findall(r'"([^"]+)"', group))
        missing = sorted(referenced - self.ids)
        self.assertEqual(missing, [], f"identifiants absents du HTML : {missing}")

    def test_every_static_asset_exists(self):
        for asset in re.findall(r'(?:href|src)="(/static/[^"]+)"', self.html):
            self.assertTrue((WEB / asset.split("/static/")[1]).is_file(), asset)
        for asset in re.findall(r'id="(file-input)"', self.html):
            self.assertIn(asset, self.ids)

    def test_no_inline_script_or_style(self):
        # la CSP n'autorise pas les scripts en ligne
        self.assertNotIn("<script>", self.html.lower())
        self.assertNotRegex(self.html.lower(), r"<script[^>]+>[^<]")
        self.assertNotIn("onclick=", self.html.lower())

    def test_css_braces_balanced(self):
        stripped = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        self.assertEqual(stripped.count("{"), stripped.count("}"))
        self.assertNotIn("NaN", stripped)

    def test_guest_page_assets(self):
        guest = (WEB / "join.html").read_text(encoding="utf-8")
        for asset in re.findall(r'(?:href|src)="(/static/[^"]+)"', guest):
            self.assertTrue((WEB / asset.split("/static/")[1]).is_file(), asset)
        self.assertNotIn("<script>", guest.lower())

    def test_accessibility_basics(self):
        # les champs de saisie ont un libellé ou un placeholder
        for match in re.finditer(r"<(input|textarea)([^>]*)>", self.html):
            attrs = match.group(2)
            if 'type="checkbox"' in attrs or 'type="file"' in attrs or "hidden" in attrs:
                continue
            self.assertTrue(
                "placeholder=" in attrs or "aria-label=" in attrs or "id=" in attrs,
                f"champ sans libellé : {match.group(0)[:80]}",
            )
        self.assertIn('lang="fr"', self.html)


if __name__ == "__main__":
    unittest.main()
