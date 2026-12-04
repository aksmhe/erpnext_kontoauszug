app_name = "erpnext_kontoauszug"
app_title = "Kontoauszüge aus Ordner"
app_publisher = "AffiKSys"
app_description = "Kontoauszüge (CAMT, MT940, CSV) aus einem Ordner als Bank Transactions einlesen"
app_email = "m.heide@affiksys.com"
app_license = "mit"
required_apps = ["erpnext"]

# Alle 15 Minuten prüfen, ob die eingestellte Uhrzeit erreicht ist.
# Der Import selbst läuft höchstens einmal pro Tag (nur wenn in den Einstellungen aktiv).
scheduler_events = {
    "cron": {
        "*/15 * * * *": ["erpnext_kontoauszug.api.zeitplan"],
    },
}
