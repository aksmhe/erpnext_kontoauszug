import frappe
from frappe import _
from frappe.model.document import Document


class KontoauszugImportEinstellungen(Document):
	def validate(self):
		if self.verzeichnis:
			self.verzeichnis = self.verzeichnis.strip().rstrip("/") or "/"
			if not self.verzeichnis.startswith("/"):
				frappe.throw(_("Der Kontoauszug-Ordner muss ein absoluter Pfad sein, z. B. /mnt/kontoauszuege."))
		elif self.aktiv:
			frappe.throw(_("Bitte den Kontoauszug-Ordner eintragen."))

		for feld in ("ordner_verarbeitet", "ordner_fehler"):
			wert = (self.get(feld) or "").strip().strip("/")
			if ".." in wert.split("/") or not wert:
				frappe.throw(_("{0}: bitte einen einfachen Ordnernamen eintragen.").format(_(self.meta.get_label(feld))))
			self.set(feld, wert)

		if self.standard_bankkonto and not frappe.db.get_value(
			"Bank Account", self.standard_bankkonto, "is_company_account"
		):
			frappe.throw(_("Das Bankkonto für Dateien ohne IBAN muss ein Firmenkonto sein."))

		if self.aktiv:
			import os

			if not os.path.isdir(self.verzeichnis):
				frappe.msgprint(
					_("Achtung: Der Ordner {0} ist auf dem Server gerade nicht erreichbar. "
					"Bitte prüfen, ob er eingebunden ist.").format(self.verzeichnis),
					indicator="orange",
				)
