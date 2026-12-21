import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import city_page


class VersionedPage(unittest.TestCase):
    def test_protection(self):
        for slug, marker, rates, held in [
            ('wyoming', False, False, False),
            ('wyoming', True, False, True),
            ('wyoming', False, True, True),
            ('wyoming', True, True, True),
            ('hawaii', False, False, False),
            ('hawaii', True, False, True),
            ('hawaii', False, True, True),
            ('hawaii', True, True, True),
            ('montana', True, True, False),
        ]:
            with self.subTest(slug=slug, marker=marker, rates=rates), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / 'site' / slug / 'price-finder'
                root.mkdir(parents=True)
                (root / 'index.html').write_text('const reviewedFiles = {}' if marker else 'ordinary')
                if rates:
                    (root / 'rates-test').mkdir()
                if held:
                    with self.assertRaisesRegex(SystemExit, 'held by the audit gate'):
                        city_page.protect_versioned_page(tmp, slug)
                else:
                    city_page.protect_versioned_page(tmp, slug)
