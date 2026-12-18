"""Kontoauszüge aus einem Ordner einlesen und als Bank Transactions anlegen.

Ablauf (täglich zur eingestellten Uhrzeit oder über „Jetzt einlesen“):
1. Alle Dateien im Kontoauszug-Ordner suchen (CAMT-XML, ZIP, MT940, CSV).
2. Bereits verarbeitete Dateien über die SHA-256-Prüfsumme erkennen und überspringen.
3. Buchungen lesen, dem Bankkonto über die IBAN zuordnen und als Bank Transaction anlegen.
   Jede Buchung bekommt eine feste ID; doppelte Buchungen (auch aus überlappenden Auszügen)
   werden nicht noch einmal angelegt.
4. Erledigte Dateien nach „verarbeitet/<Jahr>“ verschieben, unlesbare nach „fehler“.
"""

import fnmatch
import hashlib
import re
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import escape_html, get_time, getdate, now_datetime

from erpnext_kontoauszug.parser import FormatFehler, iban_normal, lesen, transaktions_ids

EINST = "Kontoauszug Import Einstellungen"
LOG = "Kontoauszug Datei"
ROLES = ("System Manager", "Accounts Manager")
ENDUNGEN = (".xml", ".zip", ".sta", ".mt940", ".940", ".csv", ".txt")
FERTIG = ("Importiert", "Keine neuen Buchungen")


# ---------------------------------------------------------------- Grundlagen


def _einstellungen():
	return frappe.get_single(EINST)


def _ordner(einst):
	if not einst.verzeichnis:
		frappe.throw(_("Bitte den Kontoauszug-Ordner eintragen."))
	ordner = Path(einst.verzeichnis.strip())
	if not ordner.is_absolute():
		frappe.throw(_("Der Kontoauszug-Ordner muss ein absoluter Pfad sein, z. B. /mnt/kontoauszuege."))
	if not ordner.is_dir():
		frappe.throw(
			_("Ordner {0} nicht gefunden. Ist er auf dem Server eingebunden und in die Container gemountet?").format(
				ordner
			)
		)
	return ordner


def _unterordner(einst):
	return (einst.ordner_verarbeitet or "verarbeitet").strip("/"), (einst.ordner_fehler or "fehler").strip("/")


def _muster(einst):
	"""Dateimuster aus den Einstellungen, z. B. „*_erpnext.csv, *.xml“ (leer = alle)."""
	return [m.strip().lower() for m in re.split(r"[,;\n]", einst.get("dateimuster") or "") if m.strip()]


def _dateien(einst, ordner):
	ausschluss = {u.split("/")[0] for u in _unterordner(einst)}
	kandidaten = ordner.rglob("*") if einst.unterordner_durchsuchen else ordner.iterdir()
	muster = _muster(einst)
	dateien = []
	for pfad in kandidaten:
		rel = pfad.relative_to(ordner)
		if (
			pfad.is_file()
			and pfad.suffix.lower() in ENDUNGEN
			and not any(t.startswith(".") for t in rel.parts)
			and rel.parts[0] not in ausschluss
			and (not muster or any(fnmatch.fnmatch(pfad.name.lower(), m) for m in muster))
		):
			dateien.append(pfad)
	return sorted(dateien)


def _hash(pfad):
	h = hashlib.sha256()
	with open(pfad, "rb") as f:
		for block in iter(lambda: f.read(1 << 20), b""):
			h.update(block)
	return h.hexdigest()


def _bankkonten():
	"""IBAN (und Kontonummer) → Firmenbankkonto mit Buchungskonto und Währung."""
	felder = ["name", "iban", "bank_account_no", "account", "company"]
	filter_ = {"is_company_account": 1}
	if frappe.get_meta("Bank Account").has_field("disabled"):
		filter_["disabled"] = 0
	konten = {}
	for k in frappe.get_all("Bank Account", filters=filter_, fields=felder):
		k.waehrung = (
			frappe.db.get_value("Account", k.account, "account_currency") if k.account else None
		) or frappe.get_cached_value("Company", k.company, "default_currency")
		for nr in (k.iban, k.bank_account_no):
			if nr and iban_normal(nr):
				konten[iban_normal(nr)] = k
	return konten


def _konto_fuer(iban, konten, standard):
	if iban:
		if iban in konten:
			return konten[iban]
		# MT940 mit alter Kontonummer: Bank Account nur mit Kontonummer gepflegt
		for nr, k in konten.items():
			if len(nr) >= 6 and iban.endswith(nr.zfill(10)):
				return k
		return None
	return standard


def _verschieben(pfad, ziel_ordner):
	ziel_ordner.mkdir(parents=True, exist_ok=True)
	ziel = ziel_ordner / pfad.name
	if ziel.exists():
		ziel = ziel_ordner / f"{pfad.stem}_{datetime.now():%Y%m%d-%H%M%S}{pfad.suffix}"
	shutil.move(str(pfad), str(ziel))
	return ziel


def _log_setzen(sha256, **werte):
	name = frappe.db.get_value(LOG, {"sha256": sha256})
	doc = frappe.get_doc(LOG, name) if name else frappe.new_doc(LOG)
	doc.update({"sha256": sha256, **werte})
	if werte.get("meldung"):
		doc.meldung = werte["meldung"][:5000]
	doc.save(ignore_permissions=True)
	return doc.name


# ---------------------------------------------------------------- Buchungen


def _beschreibung(b):
	teile = [b.gegen_name, b.verwendungszweck, b.buchungstext]
	return " | ".join(t.strip() for t in teile if t and t.strip()) or _("Bankumsatz")


def _anlegen(b, tid, konto, meta):
	betrag = float(b.betrag)
	doc = frappe.new_doc("Bank Transaction")
	doc.update(
		{
			"date": b.datum,
			"bank_account": konto.name,
			"company": konto.company,
			"currency": b.waehrung or konto.waehrung,
			"deposit": betrag if betrag > 0 else 0,
			"withdrawal": -betrag if betrag < 0 else 0,
			"description": _beschreibung(b),
			"reference_number": (b.referenz or b.bank_referenz or "")[:140],
			"transaction_id": tid,
		}
	)
	optional = {
		"bank_party_name": b.gegen_name[:140],
		"bank_party_iban": b.gegen_iban if len(b.gegen_iban) <= 34 else "",
		"bank_party_account_number": b.gegen_iban,
		"transaction_type": (b.buchungstext or "")[:50],
	}
	for feld, wert in optional.items():
		if wert and meta.has_field(feld):
			doc.set(feld, wert)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name


def _vorhanden(tid, konto):
	return frappe.db.exists(
		"Bank Transaction", {"transaction_id": tid, "bank_account": konto, "docstatus": ["!=", 2]}
	)


def _filtern(einst, buchungen):
	ab = getdate(einst.buchungen_ab) if einst.buchungen_ab else None
	behalten, weg = [], Counter()
	for b in buchungen:
		if b.vorgemerkt and einst.nur_gebuchte:
			weg["vorgemerkt"] += 1
		elif ab and b.datum < ab:
			weg["vor Startdatum"] += 1
		elif not b.betrag:
			weg["Betrag 0"] += 1
		else:
			behalten.append(b)
	return behalten, weg


def _datei_verarbeiten(einst, ordner, pfad, konten, standard, meta, probelauf=False):
	"""Eine Datei einlesen. Liefert ein dict mit Ergebnis."""
	rel = str(pfad.relative_to(ordner))
	sha = _hash(pfad)
	erg = frappe._dict(datei=rel, sha256=sha, neu=0, doppelt=0, fehler=[], vorschau=[], fmt="", konten=set())

	bekannt = frappe.db.get_value(LOG, {"sha256": sha}, ["name", "status"], as_dict=True)
	if bekannt and bekannt.status in FERTIG:
		erg.status = "Bereits eingelesen"
		return erg

	try:
		erg.fmt, buchungen = lesen(pfad.name, pfad.read_bytes())
	except (FormatFehler, ValueError, KeyError, AttributeError) as e:
		erg.status = "Fehler"
		erg.fehler.append(_("Datei nicht lesbar: {0}").format(e))
		erg.unlesbar = True
		return erg

	buchungen, weg = _filtern(einst, buchungen)
	erg.uebersprungen = dict(weg)
	ids = transaktions_ids(buchungen)

	try:
		for b, tid in zip(buchungen, ids):
			konto = _konto_fuer(b.konto_iban, konten, standard)
			if not konto:
				erg.fehler.append(
					_("Kein Firmenbankkonto mit IBAN {0} in ERPNext").format(b.konto_iban or _("(ohne IBAN)"))
				)
				continue
			erg.konten.add(konto.name)
			if _vorhanden(tid, konto.name):
				erg.doppelt += 1
			elif probelauf:
				erg.vorschau.append((b, konto.name))
			else:
				_anlegen(b, tid, konto, meta)
				erg.neu += 1
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"Kontoauszug-Import: {rel}")
		erg.fehler.append(_("Fehler beim Anlegen, siehe Error Log „Kontoauszug-Import: {0}“.").format(rel))
		erg.neu = 0

	erg.fehler = sorted(set(erg.fehler))
	if erg.fehler:
		erg.status = "Fehler"
	elif erg.neu or erg.vorschau:
		erg.status = "Importiert"
	else:
		erg.status = "Keine neuen Buchungen"
	return erg


# ---------------------------------------------------------------- Lauf


def lauf(ausloeser="Zeitplan"):
	"""Ordner durchsuchen und alle neuen Kontoauszüge einlesen."""
	einst = _einstellungen()
	zeilen, gesamt_neu, gesamt_fehler = [], 0, 0
	try:
		ordner = _ordner(einst)
		konten = _bankkonten()
		standard = None
		if einst.standard_bankkonto:
			standard = next((k for k in konten.values() if k.name == einst.standard_bankkonto), None)
		meta = frappe.get_meta("Bank Transaction")
		fertig_ordner, fehler_ordner = _unterordner(einst)

		dateien = _dateien(einst, ordner)
		for pfad in dateien:
			erg = _datei_verarbeiten(einst, ordner, pfad, konten, standard, meta)
			if erg.status == "Bereits eingelesen":
				if einst.dateien_verschieben:
					_verschieben(pfad, ordner / fertig_ordner / str(now_datetime().year))
				continue

			ziel = None
			if einst.dateien_verschieben:
				if erg.status in FERTIG:
					ziel = _verschieben(pfad, ordner / fertig_ordner / str(now_datetime().year))
				elif erg.get("unlesbar"):
					ziel = _verschieben(pfad, ordner / fehler_ordner)
				# Fehler bei der Zuordnung: Datei bleibt liegen und wird beim nächsten Lauf erneut versucht

			_log_setzen(
				erg.sha256,
				datei=erg.datei,
				ablage=str(ziel.relative_to(ordner)) if ziel else erg.datei,
				zeitpunkt=now_datetime(),
				ausloeser=ausloeser,
				status=erg.status,
				format=erg.fmt,
				bankkonto=sorted(erg.konten)[0] if len(erg.konten) == 1 else None,
				anzahl_neu=erg.neu,
				anzahl_doppelt=erg.doppelt,
				meldung="\n".join(
					erg.fehler + [f"Übersprungen ({k}): {v}" for k, v in (erg.get("uebersprungen") or {}).items()]
				),
			)
			frappe.db.commit()
			gesamt_neu += erg.neu
			gesamt_fehler += 1 if erg.fehler else 0
			zeilen.append(
				f"{erg.datei}: {erg.status}, {erg.neu} neu, {erg.doppelt} schon vorhanden"
				+ (f" – {'; '.join(erg.fehler)}" if erg.fehler else "")
			)

		ergebnis = _("{0} Datei(en) geprüft, {1} neue Buchung(en), {2} Datei(en) mit Fehler.").format(
			len(zeilen), gesamt_neu, gesamt_fehler
		)
		if not dateien:
			ergebnis = _("Keine neuen Kontoauszüge im Ordner.")
	except Exception as e:
		frappe.db.rollback()
		frappe.log_error(title="Kontoauszug-Import fehlgeschlagen")
		ergebnis = _("Fehler: {0}").format(e)
		gesamt_fehler += 1

	text = ergebnis + ("\n" + "\n".join(zeilen) if zeilen else "")
	frappe.db.set_single_value(EINST, {"letzter_lauf": now_datetime(), "letztes_ergebnis": text[:5000]})
	frappe.db.commit()
	_benachrichtigen(einst, gesamt_neu, gesamt_fehler, text)
	return text


def _benachrichtigen(einst, neu, fehler, text):
	if not einst.benachrichtigung_an or not (neu or fehler):
		return
	empfaenger = [e.strip() for e in einst.benachrichtigung_an.replace(";", ",").split(",") if e.strip()]
	betreff = _("Kontoauszug-Import: {0} neue Buchung(en)").format(neu)
	if fehler:
		betreff += _(", {0} Fehler").format(fehler)
	try:
		frappe.sendmail(
			recipients=empfaenger,
			subject=betreff,
			message="<pre style='white-space:pre-wrap'>" + escape_html(text) + "</pre>",
		)
	except Exception:
		frappe.log_error(title="Kontoauszug-Import: E-Mail nicht gesendet")


def zeitplan():
	"""Läuft alle 15 Minuten und startet den Import einmal täglich ab der eingestellten Uhrzeit."""
	einst = _einstellungen()
	if not einst.aktiv:
		return
	jetzt = now_datetime()
	if jetzt.time() < get_time(einst.uhrzeit or "20:00:00"):
		return
	if einst.letzter_automatischer_lauf and getdate(einst.letzter_automatischer_lauf) >= jetzt.date():
		return
	frappe.db.set_single_value(EINST, "letzter_automatischer_lauf", jetzt)
	frappe.db.commit()
	frappe.enqueue(
		"erpnext_kontoauszug.api.lauf",
		queue="long",
		timeout=3600,
		job_id="kontoauszug_import",
		deduplicate=True,
		ausloeser="Zeitplan",
	)


# ---------------------------------------------------------------- Knöpfe im Formular


@frappe.whitelist()
def jetzt_einlesen():
	frappe.only_for(ROLES)
	_ordner(_einstellungen())
	frappe.enqueue(
		"erpnext_kontoauszug.api.lauf",
		queue="long",
		timeout=3600,
		job_id="kontoauszug_import",
		deduplicate=True,
		ausloeser="Manuell",
	)
	return _("Import gestartet. Das Ergebnis steht gleich unter „Letztes Ergebnis“ (Formular neu laden).")


@frappe.whitelist()
def probelauf():
	"""Ordner prüfen und zeigen, was angelegt würde. Speichert nichts."""
	frappe.only_for(ROLES)
	einst = _einstellungen()
	ordner = _ordner(einst)
	konten = _bankkonten()
	standard = next((k for k in konten.values() if k.name == einst.standard_bankkonto), None)
	meta = frappe.get_meta("Bank Transaction")
	schreibbar = _schreibbar(ordner)

	html = [
		f"<p><b>{escape_html(str(ordner))}</b>: gefunden, "
		+ ("beschreibbar" if schreibbar else "<span style='color:var(--red-500)'>nicht beschreibbar</span>")
		+ "</p>"
	]
	if not schreibbar and einst.dateien_verschieben:
		html.append("<p>Ohne Schreibrecht können eingelesene Dateien nicht verschoben werden. "
			"Doppelte werden trotzdem über die Prüfsumme erkannt.</p>")
	dateien = _dateien(einst, ordner)
	if not dateien:
		html.append("<p>Keine Kontoauszüge im Ordner.</p>")
	for pfad in dateien[:30]:
		erg = _datei_verarbeiten(einst, ordner, pfad, konten, standard, meta, probelauf=True)
		html.append(
			f"<h5>{escape_html(erg.datei)}</h5><p>{escape_html(erg.fmt or '')} – {escape_html(erg.status)}: "
			f"{len(erg.vorschau)} neu, {erg.doppelt} schon vorhanden"
			+ "".join(f"<br><span style='color:var(--red-500)'>{escape_html(f)}</span>" for f in erg.fehler)
			+ "</p>"
		)
		if erg.vorschau:
			html.append("<table class='table table-bordered table-sm'><tr><th>Datum</th><th>Betrag</th>"
				"<th>Bankkonto</th><th>Text</th></tr>")
			for b, konto in erg.vorschau[:25]:
				html.append(
					f"<tr><td>{b.datum:%d.%m.%Y}</td><td style='text-align:right'>{b.betrag:,.2f} {b.waehrung}</td>"
					f"<td>{escape_html(konto)}</td><td>{escape_html(_beschreibung(b))}</td></tr>"
				)
			if len(erg.vorschau) > 25:
				html.append(f"<tr><td colspan='4'>… und {len(erg.vorschau) - 25} weitere</td></tr>")
			html.append("</table>")
	if len(dateien) > 30:
		html.append(f"<p>… und {len(dateien) - 30} weitere Dateien.</p>")
	return "".join(html)


def _schreibbar(ordner):
	probe = ordner / ".erpnext_schreibtest"
	try:
		probe.write_text("ok")
		probe.unlink()
		return True
	except OSError:
		return False
