"""CHG-026: Frappe terms and Google service names stay in English for a Japanese reader.

CHG-024 seeded them translated (Workspace → ワークスペース, Google Calendar → Google カレンダー…). The seed file
now holds the English term; a new site gets it from `seed_once`. On a site that already has the records, a record
still holding the old seeded text gets the new one. A record a person changed keeps theirs, as CHG-024 promised.
"""

import frappe

from erp_ai import install

# source text: (text CHG-024 seeded, text the seed holds now)
CHANGED: dict[str, tuple[str, str]] = {
	"Client Script": ("クライアントスクリプト", "Client Script"),
	"Google Calendar": ("Google カレンダー", "Google Calendar"),
	"Google Contacts": ("Google コンタクト", "Google Contacts"),
	"Kanban Board": ("カンバンボード", "Kanban Board"),
	"Reference DocType": ("参照文書タイプ", "参照DocType"),
	"Web Form": ("Webフォーム", "Web Form"),
	"Workspace": ("ワークスペース", "Workspace"),
}


def execute():
	language = install.CORE_TRANSLATION_LANGUAGE
	records = frappe.get_all(
		"Translation",
		filters={"language": language, "source_text": ("in", list(CHANGED))},
		fields=["name", "source_text", "translated_text"],
	)
	for record in records:
		# Compared here, letter for letter: MariaDB's collation would also match "workspace" for "Workspace".
		seeded, new = CHANGED.get(record.source_text, (None, None))
		if record.translated_text == seeded:
			frappe.db.set_value("Translation", record.name, "translated_text", new)
	install.clear_user_translation_cache(language)
