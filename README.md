# Kontoauszüge aus Ordner für ERPNext (erpnext_kontoauszug)

Sucht **jeden Abend** automatisch in einem Ordner nach neuen Kontoauszügen und legt die Umsätze in ERPNext als **Bank Transactions** an. Danach gleicht man sie wie gewohnt im **Bank Reconciliation Tool** ab.

- Läuft mit **ERPNext / Frappe 15 und 16**
- Formate: **CAMT.053 / CAMT.052 / CAMT.054** (XML, auch mehrere im ZIP), **MT940** (.sta, .mt940, .txt) und **CSV** der gängigen deutschen Banken
- Alles läuft auf dem eigenen Server. Es werden keine Fremddienste benutzt, und kein Bankzugang ist nötig.
- Entwickelt von [AffiKSys](https://affiksys.com/)

---

## 1. Was die App macht

1. **Zeitplan:** Alle 15 Minuten prüft ERPNext, ob die eingestellte Uhrzeit (Standard **20:00**) erreicht ist. Dann läuft der Import **einmal pro Tag**. War der Server um diese Zeit aus, läuft er beim nächsten Start am selben Abend.
2. **Ordner durchsuchen:** Alle Dateien mit den Endungen `.xml .zip .sta .mt940 .940 .csv .txt` im Kontoauszug-Ordner (wahlweise mit Unterordnern).
3. **Bankkonto finden:** über die **IBAN im Auszug**. Sie muss in ERPNext beim *Bank Account* (Firmenkonto) eingetragen sein. Bei MT940 mit alter Kontonummer (BLZ/Konto) wird die IBAN berechnet. Bei CSV-Dateien ohne eigenes Konto wird das „Bankkonto für Dateien ohne IBAN“ genommen.
4. **Bank Transactions anlegen** (gebucht/submitted) mit Datum, Betrag, Gegenpartei (Name und IBAN), Verwendungszweck, Buchungstext und Referenz (End-to-End-ID, Mandatsreferenz).
   Sammelbuchungen in CAMT werden in einzelne Umsätze aufgeteilt, wenn die Bank die Einzelbeträge liefert.
5. **Keine Doppelten:** Jeder Umsatz bekommt eine feste ID (`KA-…` in *Transaction ID*). Überlappende Auszüge oder eine Datei, die ein zweites Mal im Ordner landet, legen nichts doppelt an. Ganze Dateien werden zusätzlich über ihre **SHA-256-Prüfsumme** wiedererkannt, auch nach dem Umbenennen.
6. **Ablage:** Eingelesene Dateien wandern nach `verarbeitet/<Jahr>/`, unlesbare nach `fehler/`.
   Gibt es zu einer IBAN kein Bankkonto in ERPNext, bleibt die Datei liegen und wird am nächsten Abend erneut versucht.
7. **Protokoll:** Jede Datei steht in der Liste **Kontoauszug Datei** (Status, Anzahl neu/vorhanden, Meldungen). Optional kommt eine **E-Mail**, wenn es neue Buchungen oder Fehler gab.

**Direkt aus dem Archiv lesen:** Ordner auf den Archivordner setzen (z. B. `Kontoauszüge` mit Jahresordnern), „Unterordner durchsuchen“ an, Namensmuster setzen (z. B. `*_erpnext.csv`) und „Eingelesene Dateien verschieben“ aus. Dann bleibt die Ablage unverändert; schon eingelesene Dateien und Umsätze werden über Prüfsumme und Umsatz-ID erkannt.

**CSV mit Einzahlung/Auszahlung:** Neben *Betrag* und *Soll/Haben* werden auch die Spalten *Einzahlung* und *Auszahlung* (Format der ERPNext-Vorlage „Bank Transaction“) gelesen, *Referenznummer* als Referenz. Steht in der Datei keine IBAN, „Bankkonto für Dateien ohne IBAN“ setzen.

**Vorgemerkte Umsätze** werden standardmäßig übersprungen. Sie kommen mit einem späteren Auszug als gebuchte Umsätze.

> ⚠️ **Pro Konto nur ein Format in den Ordner legen** (zum Beispiel immer CAMT.053). CAMT, MT940 und CSV beschreiben denselben Umsatz unterschiedlich und bekommen daher verschiedene IDs.
> Empfehlung: **CAMT.053**. Es ist das vollständigste Format und wird von allen deutschen Banken angeboten. Die Bank-Referenzen darin machen die Dublettenerkennung besonders sicher.

---

## 2. Einstellungen

*Kontoauszug Import Einstellungen* (in der Suchleiste „Kontoauszug Import Einstellungen“ eingeben):

| Feld | Bedeutung |
|---|---|
| Automatischer Import aktiv | Schaltet den täglichen Lauf ein. |
| Uhrzeit (täglich) | Ab wann der Import am Abend läuft, Standard 20:00. |
| Kontoauszug-Ordner | Absoluter Pfad, **wie ERPNext ihn sieht** (im Container), z. B. `/mnt/kontoauszuege`. Jederzeit änderbar. |
| Unterordner durchsuchen | Auch Unterordner lesen (außer `verarbeitet` und `fehler`). |
| Nur Dateien mit diesem Namensmuster | Optional, z. B. `*_erpnext.csv` oder `*.xml` (mehrere mit Komma). Leer = alle Kontoauszug-Dateien. So kann die App direkt aus einem Archivordner lesen, in dem auch PDFs, ZIPs oder Original-Exporte liegen. |
| Bankkonto für Dateien ohne IBAN | Nur für CSV-Dateien, in denen das eigene Konto nicht steht. |
| Buchungen ab | Ältere Umsätze überspringen, z. B. vor der Eröffnungsbilanz. |
| Nur gebuchte Umsätze | Vorgemerkte Umsätze überspringen (empfohlen). |
| E-Mail-Benachrichtigung an | Optional, mehrere Adressen mit Komma. |
| Eingelesene Dateien verschieben | Nach `verarbeitet/<Jahr>` bzw. `fehler`. Braucht Schreibrecht. |

Knöpfe im Formular:
- **Probelauf:** prüft Ordner und Schreibrecht und zeigt, was angelegt würde. Gespeichert wird dabei nichts.
- **Jetzt einlesen:** startet den Import sofort im Hintergrund.
- **Ansehen → Eingelesene Dateien / Bank Transactions**

---

## 3. Installation (frappe_docker)

### 3.1 Ordner auf dem Docker-Host einbinden

Der Kontoauszug-Ordner liegt auf dem NAS und wird per SMB auf dem ERPNext-Server eingebunden, **mit Schreibrecht** (zum Verschieben). Am besten mit einem eigenen Dienstbenutzer, der nur diesen Ordner sieht.

```bash
sudo mkdir -p /mnt/kontoauszuege
sudo nano /root/.smb-kontoauszug     # Inhalt: username=…  password=…  (chmod 600)
sudo chmod 600 /root/.smb-kontoauszug
```

`/etc/fstab` (Leerzeichen im Pfad als `\040` schreiben):
```
//<NAS-IP>/<Freigabe>/<Pfad>  /mnt/kontoauszuege  cifs  credentials=/root/.smb-kontoauszug,uid=1000,gid=1000,file_mode=0660,dir_mode=0770,iocharset=utf8,_netdev,nofail  0  0
```
`uid=1000` ist der Benutzer `frappe` im Container. Danach `sudo mount -a` und mit `ls /mnt/kontoauszuege` prüfen.

### 3.2 Ordner in die Container geben

In der Compose-Datei bei **backend**, **queue-long**, **queue-short** und **scheduler**:
```yaml
volumes:
  - /mnt/kontoauszuege:/mnt/kontoauszuege
```

### 3.3 App ins Image aufnehmen

Wie bei `paypal_sync` und `erpnext_eingangsrechnung`: Die Platzhalter (`<backend-container>`, `<site>`, `<image>` usw.) ermittelt man so, wie es in der README von `paypal_sync` beschrieben ist.

1. Sicherung: `docker exec <backend-container> bench --site <site> backup --with-files`
2. In `apps.json` ergänzen:
   ```json
   {"url": "https://github.com/aksmhe/erpnext_kontoauszug", "branch": "main"}
   ```
3. Image mit neuem Tag bauen, Tag in der Compose-Datei tauschen, `docker compose -p <projekt> -f <compose-datei> up -d`
4. App installieren:
   ```bash
   docker exec <backend-container> bench --site <site> install-app erpnext_kontoauszug
   docker exec <backend-container> bench --site <site> migrate
   ```
5. Prüfen, ob der Scheduler läuft: `docker exec <backend-container> bench --site <site> scheduler status`
   (falls „disabled“: `bench --site <site> scheduler enable`)

Ohne Docker: `bench get-app https://github.com/aksmhe/erpnext_kontoauszug`, dann `bench --site <site> install-app erpnext_kontoauszug`.

### 3.4 Einrichten

1. Bei jedem Firmenkonto unter **Bank Account** die **IBAN** eintragen („Is Company Account“ angehakt, Buchungskonto gesetzt).
2. *Kontoauszug Import Einstellungen* ausfüllen, **Buchungen ab** setzen.
3. **Probelauf** klicken und das Ergebnis prüfen.
4. **Automatischer Import aktiv** anhaken und speichern.

---

## 4. Kontoauszüge besorgen

Im Online-Banking den Export **CAMT.053** (manchmal „camt-Format“, „XML-Kontoauszug“ oder „ISO 20022“) wählen und die Datei in den Ordner legen. Das geht von Hand oder automatisch, zum Beispiel mit einem n8n-Workflow, einem Banking-Programm mit Exportordner (MoneyMoney, StarMoney) oder dem Postfach-Export der Bank.

---

## 5. Fehlerbehebung

| Meldung | Lösung |
|---|---|
| Ordner … nicht gefunden | Mount auf dem Host prüfen (`ls /mnt/kontoauszuege`) und ob das Volume in **allen** Containern steht (backend, queue-long, scheduler). |
| Kein Firmenbankkonto mit IBAN … | IBAN beim Bank Account eintragen. Die Datei wird am nächsten Abend automatisch neu versucht, oder sofort mit „Jetzt einlesen“. |
| Datei nicht lesbar | Datei liegt in `fehler/`. Format prüfen und als CAMT.053 neu exportieren. |
| Nichts passiert am Abend | `bench --site <site> scheduler status`, „Automatischer Import aktiv“ und die Uhrzeit prüfen. Fehler stehen im **Error Log** unter „Kontoauszug-Import“. |
| Eine Datei soll neu eingelesen werden | Den Eintrag in **Kontoauszug Datei** löschen und die Datei zurück in den Ordner legen. Schon vorhandene Umsätze werden trotzdem nicht doppelt angelegt. |

---

## Entwickelt von

Entwickelt von der **[Lerner & Heide AffiKSys GbR](https://affiksys.com/)** für den eigenen Einsatz mit ERPNext.

## Lizenz

MIT, siehe [license.txt](license.txt). Die deutsche Übersetzung steht in [license_de.txt](license_de.txt).
