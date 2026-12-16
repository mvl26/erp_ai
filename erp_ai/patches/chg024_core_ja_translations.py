"""CHG-024: a site that already had the app gets the Japanese of the core labels people see most once.

A new site gets them from `seed_once` (after_install); Frappe marks every patch done on a fresh install. Adds a
Translation record only for a source text with no Japanese record yet (design 6).
"""

from erp_ai import install


def execute():
	install._seed_core_translations()
