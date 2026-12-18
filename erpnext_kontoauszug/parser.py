"""Kontoauszüge lesen: CAMT (052/053/054, auch als ZIP), MT940 und CSV.

Dieses Modul braucht kein Frappe, damit es sich allein testen lässt.
Jeder Parser liefert eine Liste von ``Buchung``.
"""

import csv
import hashlib
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


class FormatFehler(Exception):
	"""Datei ist kein lesbarer Kontoauszug."""


@dataclass
class Buchung:
	konto_iban: str  # eigenes Konto (IBAN), leer wenn unbekannt
	datum: date  # Buchungstag
	betrag: Decimal  # positiv = Eingang, negativ = Ausgang
	waehrung: str = "EUR"
	valuta: date | None = None
	verwendungszweck: str = ""
	gegen_name: str = ""
	gegen_iban: str = ""
	buchungstext: str = ""  # z. B. "Überweisung", "Lastschrift"
	referenz: str = ""  # End-to-End-ID, Mandatsreferenz o. Ä.
	bank_referenz: str = ""  # eindeutige Referenz der Bank, falls vorhanden
	vorgemerkt: bool = False
	extra: dict = field(default_factory=dict)

	def schluessel(self):
		"""Inhalt, aus dem eine stabile ID gebildet wird, wenn die Bank keine liefert."""
		return "|".join(
			[
				self.konto_iban,
				self.datum.isoformat(),
				f"{self.betrag:.2f}",
				self.waehrung,
				_kompakt(self.gegen_iban),
				_kompakt(self.gegen_name).lower(),
				_kompakt(self.verwendungszweck).lower(),
				self.referenz,
			]
		)


def _kompakt(text):
	return re.sub(r"\s+", "", text or "")


def iban_normal(text):
	return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def iban_aus_blz(blz, konto):
	"""Deutsche IBAN aus Bankleitzahl und Kontonummer berechnen."""
	blz, konto = re.sub(r"\D", "", blz), re.sub(r"\D", "", konto)
	if len(blz) != 8 or not konto or len(konto) > 10:
		return ""
	bban = blz + konto.zfill(10)
	zahl = int(bban + "131400")  # D=13, E=14, Prüfziffer 00
	return f"DE{98 - zahl % 97:02d}{bban}"


def transaktions_ids(buchungen, prefix="KA"):
	"""Stabile IDs vergeben. Gleiche Buchungen innerhalb einer Datei werden durchnummeriert."""
	gesehen = {}
	ids = []
	for b in buchungen:
		if b.bank_referenz and b.bank_referenz.upper() not in ("NONREF", "NOTPROVIDED"):
			basis = f"{b.konto_iban}|{b.bank_referenz}|{b.betrag:.2f}|{b.datum.isoformat()}"
		else:
			basis = b.schluessel()
		n = gesehen.get(basis, 0)
		gesehen[basis] = n + 1
		h = hashlib.sha1(f"{basis}|{n}".encode()).hexdigest()[:20]
		ids.append(f"{prefix}-{h}")
	return ids


# ---------------------------------------------------------------- Erkennen


def lesen(dateiname, inhalt: bytes):
	"""Format erkennen und Buchungen liefern. Gibt (format, buchungen) zurück."""
	name = dateiname.lower()
	if name.endswith(".zip") or inhalt[:2] == b"PK":
		return _zip(inhalt)
	kopf = inhalt[:2000].lstrip(b"\xef\xbb\xbf \r\n\t")
	if kopf.startswith(b"<") or name.endswith(".xml"):
		return camt(inhalt)
	text = _dekodieren(inhalt)
	if re.search(r"^:20:", text, re.M) and re.search(r"^:61:", text, re.M) or name.endswith((".sta", ".mt940", ".940")):
		return "MT940", mt940(text)
	if name.endswith((".csv", ".txt")):
		return "CSV", csv_lesen(text, dateiname)
	raise FormatFehler("Unbekanntes Dateiformat (erwartet CAMT-XML, ZIP, MT940 oder CSV).")


def _zip(inhalt):
	buchungen, formate = [], set()
	with zipfile.ZipFile(io.BytesIO(inhalt)) as z:
		for info in sorted(z.infolist(), key=lambda i: i.filename):
			if info.is_dir() or info.filename.startswith("__MACOSX"):
				continue
			daten = z.read(info)
			try:
				fmt, liste = lesen(info.filename, daten)
			except FormatFehler:
				continue
			formate.add(fmt)
			buchungen += liste
	if not formate:
		raise FormatFehler("ZIP enthält keinen lesbaren Kontoauszug.")
	return "ZIP/" + "+".join(sorted(formate)), buchungen


def _dekodieren(inhalt):
	for enc in ("utf-8-sig", "cp1252", "latin-1"):
		try:
			return inhalt.decode(enc)
		except UnicodeDecodeError:
			continue
	return inhalt.decode("latin-1", errors="replace")


def _betrag(text):
	"""Deutsche oder englische Schreibweise in Decimal umwandeln."""
	t = (text or "").strip().replace("−", "-").replace(" ", "").replace("\xa0", "")
	t = re.sub(r"[€A-Za-z]", "", t)
	if not t:
		raise ValueError("leer")
	neg = t.startswith("-") or t.endswith("-")
	t = t.strip("+-")
	if "," in t and "." in t:
		if t.rfind(",") > t.rfind("."):
			t = t.replace(".", "").replace(",", ".")
		else:
			t = t.replace(",", "")
	elif "," in t:
		t = t.replace(",", ".")
	elif t.count(".") > 1:
		t = t.replace(".", "")
	try:
		wert = Decimal(t)
	except InvalidOperation:
		raise ValueError(text)
	return -wert if neg else wert


def _datum(text):
	t = (text or "").strip()[:10]
	for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%d/%m/%Y", "%Y%m%d"):
		try:
			return datetime.strptime(t if fmt != "%d.%m.%y" else t[:8], fmt).date()
		except ValueError:
			continue
	raise ValueError(f"Datum nicht lesbar: {text!r}")


# ---------------------------------------------------------------- CAMT


def _lokal(tag):
	return tag.rsplit("}", 1)[-1]


def _kind(el, *pfad):
	"""Ersten Nachfahren über einen Pfad aus lokalen Namen finden (Namensraum egal)."""
	aktuell = [el]
	for name in pfad:
		neu = []
		for e in aktuell:
			neu += [k for k in e if _lokal(k.tag) == name]
		if not neu:
			return None
		aktuell = neu
	return aktuell[0]


def _alle(el, name):
	return [k for k in el if _lokal(k.tag) == name]


def _txt(el, *pfad):
	k = _kind(el, *pfad) if pfad else el
	return (k.text or "").strip() if k is not None and k.text else ""


def _iter(el, name):
	return [k for k in el.iter() if _lokal(k.tag) == name]


def camt(inhalt):
	try:
		wurzel = ET.fromstring(inhalt)
	except ET.ParseError as e:
		raise FormatFehler(f"XML nicht lesbar: {e}")
	ns = wurzel.tag.split("}")[0].lstrip("{") if "}" in wurzel.tag else ""
	m = re.search(r"camt\.(\d{3})", ns)
	fmt = f"CAMT.{m.group(1)}" if m else "CAMT"
	if not m and not _iter(wurzel, "Ntry"):
		raise FormatFehler("XML ist kein CAMT-Kontoauszug.")

	buchungen = []
	for auszug in _iter(wurzel, "Stmt") + _iter(wurzel, "Rpt") + _iter(wurzel, "Ntfctn"):
		konto = _kind(auszug, "Acct")
		iban = iban_normal(_txt(konto, "Id", "IBAN")) if konto is not None else ""
		konto_wae = _txt(konto, "Ccy") if konto is not None else ""
		for ntry in _alle(auszug, "Ntry"):
			buchungen += _camt_eintrag(ntry, iban, konto_wae)
	return fmt, buchungen


def _camt_eintrag(ntry, iban, konto_wae):
	amt = _kind(ntry, "Amt")
	betrag = Decimal(amt.text.strip())
	wae = amt.get("Ccy") or konto_wae or "EUR"
	soll = _txt(ntry, "CdtDbtInd") == "DBIT"
	if _txt(ntry, "RvslInd").lower() == "true":
		pass  # Storno: Richtung steht bereits richtig in CdtDbtInd
	status = _txt(ntry, "Sts", "Cd") or _txt(ntry, "Sts")
	datum = _camt_datum(_kind(ntry, "BookgDt")) or _camt_datum(_kind(ntry, "ValDt"))
	valuta = _camt_datum(_kind(ntry, "ValDt"))
	bank_ref = _txt(ntry, "AcctSvcrRef") or _txt(ntry, "NtryRef")
	zusatz = _txt(ntry, "AddtlNtryInf")
	art = _txt(ntry, "BkTxCd", "Prtry", "Cd")

	details = []
	for nd in _alle(ntry, "NtryDtls"):
		details += _alle(nd, "TxDtls")

	teile = []
	if len(details) > 1:
		betraege = []
		for tx in details:
			a = _kind(tx, "Amt")
			if a is None:
				a = _kind(tx, "AmtDtls", "TxAmt", "Amt")
			betraege.append(Decimal(a.text.strip()) if a is not None and a.text else None)
		if None not in betraege and sum(betraege) == betrag:
			teile = list(zip(details, betraege))
	if not teile:
		teile = [(details[0] if details else None, betrag)]

	ergebnis = []
	for nr, (tx, teilbetrag) in enumerate(teile):
		tx_soll = soll
		if tx is not None and _txt(tx, "CdtDbtInd"):
			tx_soll = _txt(tx, "CdtDbtInd") == "DBIT"
		name, gegen_iban, zweck, ref, txt = "", "", "", "", zusatz
		tx_ref = ""
		if tx is not None:
			parteien = _kind(tx, "RltdPties")
			if parteien is not None:
				rolle = "Cdtr" if tx_soll else "Dbtr"
				p = _kind(parteien, rolle)
				if p is not None:
					name = _txt(p, "Nm") or _txt(p, "Pty", "Nm")
				ultimate = _kind(parteien, "Ultmt" + rolle)
				if not name and ultimate is not None:
					name = _txt(ultimate, "Nm") or _txt(ultimate, "Pty", "Nm")
				acct = _kind(parteien, rolle + "Acct")
				if acct is not None:
					gegen_iban = iban_normal(_txt(acct, "Id", "IBAN")) or _txt(acct, "Id", "Othr", "Id")
			rmt = _kind(tx, "RmtInf")
			if rmt is not None:
				zweck = " ".join(_txt(u) for u in _alle(rmt, "Ustrd") if _txt(u))
				if not zweck:
					zweck = " ".join(_txt(r) for r in _iter(rmt, "Ref") if _txt(r))
			ref = _txt(tx, "Refs", "EndToEndId")
			if ref.upper() == "NOTPROVIDED":
				ref = ""
			mandat = _txt(tx, "Refs", "MndtId")
			if mandat:
				ref = f"{ref} Mandat {mandat}".strip()
			tx_ref = _txt(tx, "Refs", "AcctSvcrRef") or _txt(tx, "Refs", "TxId")
			txt = _txt(tx, "AddtlTxInf") or zusatz
		b = Buchung(
			konto_iban=iban,
			datum=datum,
			betrag=-teilbetrag if tx_soll else teilbetrag,
			waehrung=wae,
			valuta=valuta,
			verwendungszweck=zweck,
			gegen_name=name,
			gegen_iban=gegen_iban,
			buchungstext=txt or art,
			referenz=ref,
			bank_referenz=(tx_ref or (f"{bank_ref}/{nr}" if bank_ref and len(teile) > 1 else bank_ref)),
			vorgemerkt=status.upper() in ("PDNG", "INFO", "FUTR"),
		)
		ergebnis.append(b)
	return ergebnis


def _camt_datum(el):
	if el is None:
		return None
	t = _txt(el, "Dt") or _txt(el, "DtTm")
	return date.fromisoformat(t[:10]) if t else None


# ---------------------------------------------------------------- MT940


_FELD = re.compile(r"^:(\d{2}[A-Z]?):", re.M)
_ZEILE61 = re.compile(
	r"^(?P<valuta>\d{6})(?P<buchung>\d{4})?(?P<richtung>R?[CD])(?P<funds>[A-Z])?"
	r"(?P<betrag>\d+,\d{0,2})(?P<art>[NFS][A-Z0-9]{3})?(?P<kunde>.*?)(?://(?P<bank>[^\n]*))?$",
	re.S,
)


def _mt940_bloecke(text):
	"""Text in Auszüge zerlegen und Felder als Liste (tag, wert) liefern."""
	text = text.replace("\r\n", "\n").replace("\r", "\n")
	zeilen = []
	for z in text.split("\n"):
		s = z.rstrip()
		if s.startswith("{"):
			# SWIFT-Kopf {1:...}{2:...}{4: - Felder beginnen danach
			rest = s[s.find("{4:") + 3:] if "{4:" in s else ""
			zeilen.append("\x00")
			if rest.strip():
				zeilen.append(rest)
			continue
		if s in ("-", "-}", "}"):
			zeilen.append("\x00")  # Ende eines Auszugs
			continue
		zeilen.append(s)
	felder, aktuell = [], None
	for z in zeilen:
		if z == "\x00":
			aktuell = None
			continue
		m = _FELD.match(z)
		if m:
			aktuell = [m.group(1), z[m.end():]]
			felder.append(aktuell)
		elif aktuell is not None:
			aktuell[1] += "\n" + z
	return felder


def mt940(text):
	felder = _mt940_bloecke(text)
	if not any(t == "61" for t, _ in felder):
		raise FormatFehler("MT940 ohne Umsätze (:61:).")
	buchungen = []
	iban, wae = "", "EUR"
	letzte = None
	for tag, wert in felder:
		if tag == "25":
			konto = wert.strip().split("\n")[0]
			k = re.sub(r"[A-Z]{3}$", "", konto.replace(" ", "")) if re.match(r"^[A-Z]{2}\d{2}", konto) else konto
			if re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}", k.replace(" ", "")):
				iban = iban_normal(k)
			elif "/" in konto:
				blz, nr = konto.split("/", 1)
				iban = iban_aus_blz(blz, re.sub(r"\D", "", nr)) or iban_normal(konto)
			else:
				iban = iban_normal(konto)
		elif tag in ("60F", "60M"):
			m = re.match(r"^[CD]\d{6}([A-Z]{3})", wert.strip())
			if m:
				wae = m.group(1)
		elif tag == "61":
			letzte = _mt940_umsatz(wert, iban, wae)
			buchungen.append(letzte)
		elif tag == "86" and letzte is not None:
			_mt940_details(letzte, wert)
			letzte = None
	return buchungen


def _mt940_umsatz(wert, iban, wae):
	erste, _, rest = wert.partition("\n")
	m = _ZEILE61.match(erste.strip())
	if not m:
		raise FormatFehler(f"MT940-Umsatzzeile nicht lesbar: {erste[:60]!r}")
	valuta = datetime.strptime(m["valuta"], "%y%m%d").date()
	datum = valuta
	if m["buchung"]:
		monat, tag = int(m["buchung"][:2]), int(m["buchung"][2:])
		jahr = valuta.year
		if monat == 12 and valuta.month == 1:
			jahr -= 1
		elif monat == 1 and valuta.month == 12:
			jahr += 1
		try:
			datum = date(jahr, monat, tag)
		except ValueError:
			datum = valuta
	betrag = Decimal(m["betrag"].replace(",", "."))
	richtung = m["richtung"]
	if richtung in ("D", "RC"):
		betrag = -betrag
	kunde = (m["kunde"] or "").strip()
	bank = (m["bank"] or "").strip()
	return Buchung(
		konto_iban=iban,
		datum=datum,
		betrag=betrag,
		waehrung=wae,
		valuta=valuta,
		referenz="" if kunde.upper() == "NONREF" else kunde,
		bank_referenz=bank,
		buchungstext=rest.strip(),
	)


_GVC = re.compile(r"^(\d{3})(.)(.*)$", re.S)


def _mt940_details(b, wert):
	text = wert.replace("\n", "")
	m = _GVC.match(text)
	if not m or m.group(2) == " ":
		b.verwendungszweck = re.sub(r"\s+", " ", wert.replace("\n", " ")).strip()
		return
	sep = re.escape(m.group(2))
	teile = {}
	for nr, inhalt in re.findall(sep + r"(\d{2})([^" + sep + r"]*)", text):
		teile.setdefault(nr, []).append(inhalt)
	b.extra["gvc"] = m.group(1)
	if teile.get("00"):
		b.buchungstext = "".join(teile["00"]).strip()
	zweck = "".join(
		"".join(teile.get(f"{n:02d}", [])) for n in list(range(20, 30)) + list(range(60, 64))
	)
	b.verwendungszweck = re.sub(r"\s+", " ", _sepa_zweck(zweck)).strip()
	b.gegen_name = re.sub(r"\s+", " ", "".join(teile.get("32", [])) + "".join(teile.get("33", []))).strip()
	konto = "".join(teile.get("31", [])).strip()
	blz = "".join(teile.get("30", [])).strip()
	if re.match(r"^[A-Z]{2}\d{2}", konto):
		b.gegen_iban = iban_normal(konto)
	elif konto and re.fullmatch(r"\d{8}", blz):
		b.gegen_iban = iban_aus_blz(blz, konto)
	m2 = re.search(r"EREF\+(.*?)(?=(?:[A-Z]{4}\+)|$)", zweck)
	if m2 and m2.group(1).strip().upper() != "NOTPROVIDED":
		b.referenz = m2.group(1).strip()
	m3 = re.search(r"MREF\+(.*?)(?=(?:[A-Z]{4}\+)|$)", zweck)
	if m3:
		b.referenz = f"{b.referenz} Mandat {m3.group(1).strip()}".strip()


def _sepa_zweck(zweck):
	"""Aus SEPA-Feldern (EREF+, SVWZ+ …) den Verwendungszweck holen."""
	if "SVWZ+" in zweck:
		m = re.search(r"SVWZ\+(.*?)(?=(?:ABWA|ABWE|IBAN|BIC)\+|$)", zweck)
		if m:
			return m.group(1)
	return zweck


# ---------------------------------------------------------------- CSV

_SPALTEN = {
	"datum": ["buchungstag", "buchungsdatum", "buchung", "datum", "booking date", "date"],
	"valuta": ["valutadatum", "valuta", "wertstellung", "wertstellungsdatum", "value date"],
	"betrag": ["betrag", "betrag (€)", "betrag (eur)", "betrag in eur", "umsatz", "umsatz in eur", "amount"],
	"soll": ["soll", "soll (eur)", "ausgang", "belastung", "auszahlung"],
	"haben": ["haben", "haben (eur)", "eingang", "gutschrift", "einzahlung"],
	"sh": ["soll/haben", "s/h", "kennung"],
	"waehrung": ["währung", "waehrung", "whrg", "currency"],
	"zweck": ["verwendungszweck", "vorgang/verwendungszweck", "buchungsdetails", "beschreibung", "description"],
	"text": ["buchungstext", "umsatzart", "vorgang", "transaktionstyp", "art"],
	"name": [
		"beguenstigter/zahlungspflichtiger", "begünstigter/zahlungspflichtiger",
		"name zahlungsbeteiligter", "auftraggeber / begünstigter", "auftraggeber/empfänger",
		"empfänger/zahlungspflichtiger", "zahlungsempfänger*in", "zahlungspflichtige*r",
		"auftraggeber", "empfänger", "name", "payee",
	],
	"gegen_iban": ["iban zahlungsbeteiligter", "kontonummer/iban", "iban", "kontonummer", "gegenkonto"],
	"konto": ["auftragskonto", "iban auftragskonto", "eigenes konto", "konto"],
	"eref": ["kundenreferenz (end-to-end)", "kundenreferenz", "end-to-end-referenz", "eref", "referenznummer"],
	"mref": ["mandatsreferenz"],
	"status": ["status", "info", "buchungsstatus"],
}


def _spalten_finden(kopf):
	norm = [re.sub(r"\s+", " ", (k or "").strip().strip('"').lower()) for k in kopf]
	treffer = {}
	for schluessel, namen in _SPALTEN.items():
		for n in namen:
			if n in norm and norm.index(n) not in treffer.values():
				treffer[schluessel] = norm.index(n)
				break
	return treffer


def csv_lesen(text, dateiname=""):
	zeilen = text.splitlines()
	probe = "\n".join(zeilen[:40])
	trenner = max([";", ",", "\t"], key=probe.count)
	reader = list(csv.reader(io.StringIO(text), delimiter=trenner, quotechar='"'))
	kopf_nr, spalten = None, None
	for i, zeile in enumerate(reader[:40]):
		s = _spalten_finden(zeile)
		if "datum" in s and ("betrag" in s or ("soll" in s and "haben" in s)):
			kopf_nr, spalten = i, s
			break
	if kopf_nr is None:
		raise FormatFehler("CSV: keine Kopfzeile mit Buchungstag und Betrag gefunden.")

	vorspann = "\n".join(trenner.join(z) for z in reader[:kopf_nr]) + " " + dateiname
	m = re.search(r"\b([A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?)\b", vorspann)
	konto_vorspann = iban_normal(m.group(1)) if m else ""

	def feld(zeile, name):
		i = spalten.get(name)
		return zeile[i].strip() if i is not None and i < len(zeile) else ""

	buchungen = []
	for zeile in reader[kopf_nr + 1:]:
		if not any(z.strip() for z in zeile):
			continue
		try:
			datum = _datum(feld(zeile, "datum"))
		except ValueError:
			continue  # Summen- oder Fußzeilen
		try:
			if "betrag" in spalten:
				betrag = _betrag(feld(zeile, "betrag"))
			else:
				soll = feld(zeile, "soll")
				haben = feld(zeile, "haben")
				betrag = (_betrag(haben) if haben else Decimal(0)) - (abs(_betrag(soll)) if soll else Decimal(0))
		except ValueError:
			continue
		sh = feld(zeile, "sh").upper()
		if sh in ("S", "D", "DEBIT") and betrag > 0:
			betrag = -betrag
		status = feld(zeile, "status").lower()
		valuta = None
		if feld(zeile, "valuta"):
			try:
				valuta = _datum(feld(zeile, "valuta"))
			except ValueError:
				pass
		ref = feld(zeile, "eref")
		if ref.upper() == "NOTPROVIDED":
			ref = ""
		if feld(zeile, "mref"):
			ref = f"{ref} Mandat {feld(zeile, 'mref')}".strip()
		buchungen.append(
			Buchung(
				konto_iban=iban_normal(feld(zeile, "konto")) or konto_vorspann,
				datum=datum,
				betrag=betrag,
				waehrung=feld(zeile, "waehrung").upper()[:3] or "EUR",
				valuta=valuta,
				verwendungszweck=re.sub(r"\s+", " ", feld(zeile, "zweck")),
				gegen_name=feld(zeile, "name"),
				gegen_iban=iban_normal(feld(zeile, "gegen_iban")),
				buchungstext=feld(zeile, "text"),
				referenz=ref,
				vorgemerkt="vorgemerkt" in status or "pending" in status or "nicht gebucht" in status,
			)
		)
	return buchungen
