frappe.ui.form.on("Kontoauszug Import Einstellungen", {
	refresh(frm) {
		frm.add_custom_button(__("Probelauf"), () => {
			frappe.call({
				method: "erpnext_kontoauszug.api.probelauf",
				freeze: true,
				freeze_message: __("Lese Kontoauszüge ..."),
				callback: (r) => frappe.msgprint({ title: __("Probelauf – nichts gespeichert"), message: r.message, wide: true }),
			});
		});
		frm.add_custom_button(__("Jetzt einlesen"), () => {
			frappe.confirm(__("Neue Kontoauszüge jetzt einlesen und als Bank Transactions anlegen?"), () => {
				frappe.call({
					method: "erpnext_kontoauszug.api.jetzt_einlesen",
					callback: (r) => frappe.show_alert({ message: r.message, indicator: "green" }),
				});
			});
		});
		frm.add_custom_button(__("Eingelesene Dateien"), () => frappe.set_route("List", "Kontoauszug Datei"), __("Ansehen"));
		frm.add_custom_button(__("Bank Transactions"), () => frappe.set_route("List", "Bank Transaction"), __("Ansehen"));
	},
});
