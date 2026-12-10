import os
import sys
import PyPDF2
import re
import datetime
import email
import email.policy
import tempfile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.hyperlink import Hyperlink


if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
input_folder = os.path.join(BASE_DIR, "SCHULEN")
ergebnis_folder = BASE_DIR
LOG_PATH = os.path.join(BASE_DIR, "prozess_log.txt")


def pdf_to_matrix(pdf_path):
    with open(pdf_path, 'rb') as file:
        reader = PyPDF2.PdfReader(file)
        all_text = '\n'.join(
            (reader.pages[i].extract_text() or '') for i in range(len(reader.pages))
        )

    word_pattern = re.compile(r'\w+')
    return [words for line in all_text.splitlines() if (words := word_pattern.findall(line))]


def extract_schueler_analyse(matrix):
    schueler_analyse = []

    for row_index, row in enumerate(matrix):
        if row and row[0] == "Adr" and row_index + 2 < len(matrix):
            target_row = matrix[row_index + 2]
            next_row = matrix[row_index + 3] if row_index + 3 < len(matrix) else []

            z_index = next((i for i, v in enumerate(target_row) if v == 'z'), None)
            z_value = target_row[z_index + 1] if z_index is not None and z_index + 1 < len(target_row) else None

            w_index = next((i for i, v in enumerate(next_row) if v == 'w'), None)
            w_value = next_row[w_index + 1] if w_index is not None and w_index + 1 < len(next_row) else None

            if len(target_row) < 3 or (z_value is None and w_value is None):
                continue

            schueler_analyse.append([target_row[1], target_row[2], z_value, w_value])

    return schueler_analyse


def aggregate_schueler_data(schueler_analyse):
    aggregated = {}

    for row in schueler_analyse:
        key = (row[0], row[1])
        if len(row) >= 4:
            try:
                v2 = int(row[2]) if row[2] and row[2].isdigit() else 0
                v3 = int(row[3]) if row[3] and row[3].isdigit() else 0
                if key not in aggregated:
                    aggregated[key] = [0, 0]
                aggregated[key][0] += v2
                aggregated[key][1] += v3
            except (ValueError, AttributeError) as e:
                log(f"Aggregierungsfehler in Zeile {row}: {e}")
        else:
            log(f"Nicht genügend Werte in Zeile: {row}")

    return [[k0, k1, v[0], v[1]] for (k0, k1), v in aggregated.items()]


def append_to_ergebnis(name, aggregated_data, txt_path):
    with open(txt_path, 'a', encoding='utf-8') as f:
        f.write(f"--- {name} ---\n")
        for row in aggregated_data:
            f.write(f"  Jahrgang: {row[0]}  |  Klasse: {row[1]}  |  Gesamt: {row[2]}  |  Weiblich: {row[3]}\n")
        f.write("\n")


def log(message):
    with open(LOG_PATH, 'a', encoding='utf-8') as log_file:
        log_file.write(message + '\n')


def extract_pdfs_from_eml(eml_path, target_dir):
    """Extrahiert alle PDF-Anhänge einer EML-Datei nach target_dir und gibt deren Pfade zurück."""
    with open(eml_path, 'rb') as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)

    pdf_paths = []
    for index, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        filename = part.get_filename()
        is_pdf = part.get_content_type() == 'application/pdf' or (
            filename and filename.lower().endswith('.pdf')
        )
        if not is_pdf:
            continue

        payload = part.get_payload(decode=True)
        if not payload:
            continue

        # Dateiname absichern (keine Pfadanteile) und Kollisionen vermeiden
        safe_name = os.path.basename(filename) if filename else f"anhang_{index}.pdf"
        if not safe_name.lower().endswith('.pdf'):
            safe_name += '.pdf'
        pdf_path = os.path.join(target_dir, f"{index}_{safe_name}")
        with open(pdf_path, 'wb') as out:
            out.write(payload)
        pdf_paths.append(pdf_path)

    return pdf_paths


def analyse_pdf(pdf_path):
    """Liest eine PDF und gibt (KLD323-Daten, Matrix) zurück. Daten sind leer, wenn keine gefunden."""
    matrix = pdf_to_matrix(pdf_path)
    schueler_analyse = extract_schueler_analyse(matrix)
    return aggregate_schueler_data(schueler_analyse), matrix


SCD011_HINWEIS = "aus SCD011 ermittelt, ohne Klassenaufteilung"


def extract_scd011(matrix, warn=None):
    """Liest die Schülerzahlen pro Jahrgang aus einer SCD011 (Religionszugehörigkeiten).

    Jede Datenzeile der Haupttabelle besteht aus dem Jahrgang und 12 Paaren (z, w):
    10 Religionsspalten, dann "Insgesamt" und "Laut KLD". Verwendet wird "Insgesamt".
    Die Tabelle endet bei "Abmeldungen".
    """
    start = next((i for i, row in enumerate(matrix) if "Religionszugehörigkeiten" in row), None)
    if start is None:
        return []

    data = []
    for row in matrix[start + 1:]:
        if row[0] == "Abmeldungen":
            break
        if len(row) != 25 or not all(v.isdigit() for v in row[1:]):
            continue
        werte = [int(v) for v in row[1:]]
        gesamt, weiblich = werte[20], werte[21]
        laut_kld = (werte[22], werte[23])
        if warn and (gesamt, weiblich) != laut_kld:
            warn(f"Jahrgang {row[0]}: Insgesamt {gesamt}/{weiblich} weicht von "
                 f"'Laut KLD' {laut_kld[0]}/{laut_kld[1]} ab.")
        data.append([row[0], "alle", gesamt, weiblich])
    return data


def collect_school_files(folder_path):
    """Ordnet alle PDF/EML-Dateien ihrer Schule zu.

    Die Schule ist der erste Unterordner von folder_path. Dateien, die direkt
    in folder_path liegen, werden nach ihrem Dateinamen benannt.
    """
    schools = {}
    for dirpath, dirnames, filenames in os.walk(folder_path):
        dirnames.sort()
        rel = os.path.relpath(dirpath, folder_path)
        for filename in sorted(filenames):
            if not filename.lower().endswith(('.pdf', '.eml')):
                continue
            if rel == os.curdir:
                school = os.path.splitext(filename)[0]
            else:
                school = rel.split(os.sep)[0]
            schools.setdefault(school, []).append(os.path.join(dirpath, filename))
    return schools


def analyse_school(school, files):
    """Wertet alle Dateien einer Schule aus.

    Gibt (Liste von (Quelle, Daten), Hinweis) zurück, ohne doppelte Datensätze.
    Primär wird KLD323 (Klassenstatistik) ausgewertet. Nur wenn keine KLD323
    gefunden wird, werden die Jahrgangszahlen aus einer SCD011 verwendet.
    Andere Formulare werden nur protokolliert, nicht als Fehler gezählt.
    """
    results = []
    scd011_results = []

    def add(source, pdf_path):
        try:
            data, matrix = analyse_pdf(pdf_path)
        except Exception as e:
            log(f"[{school}] Fehler beim Lesen von {source}: {e}")
            return
        if not data:
            scd = extract_scd011(matrix, warn=lambda m: log(f"[{school}] {source}: WARNUNG {m}"))
            if scd:
                if not any(existing == scd for _, existing in scd011_results):
                    scd011_results.append((source, scd))
                log(f"[{school}] {source}: SCD011 erkannt (wird nur ohne KLD323 verwendet).")
            else:
                log(f"[{school}] {source}: keine Schülerzahlen (wird ignoriert).")
            return
        if any(existing == data for _, existing in results):
            log(f"[{school}] {source}: identisch mit bereits gelesenen Daten (Duplikat).")
            return
        results.append((source, data))
        log(f"[{school}] {source} erfolgreich verarbeitet.")

    for file_path in files:
        filename = os.path.basename(file_path)
        print(f"Verarbeite [{school}]: {filename}")
        if filename.lower().endswith('.pdf'):
            add(filename, file_path)
        else:
            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    pdf_paths = extract_pdfs_from_eml(file_path, tmp_dir)
                    if not pdf_paths:
                        log(f"[{school}] {filename}: keine PDF-Anhänge gefunden.")
                    for pdf_path in pdf_paths:
                        anhang = os.path.basename(pdf_path).split('_', 1)[1]
                        add(f"{filename} -> {anhang}", pdf_path)
            except Exception as e:
                log(f"[{school}] Fehler beim Lesen von {filename}: {e}")

    if results:
        return results, ""
    if scd011_results:
        log(f"[{school}] Keine KLD323 gefunden - verwende Zahlen aus SCD011.")
        return scd011_results, SCD011_HINWEIS
    return [], ""


HEADER_FONT = Font(bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="4472C4")
SUM_FONT = Font(bold=True)


def _sheet_title(name, used):
    """Erzeugt einen gültigen, eindeutigen Excel-Blattnamen (max. 31 Zeichen)."""
    for ch in '[]:*?/\\':
        name = name.replace(ch, '-')
    name = name.strip("' ") or "Schule"
    base = name[:31]
    title, n = base, 2
    while title.lower() in used:
        suffix = f" ({n})"
        title = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(title.lower())
    return title


def _write_header(ws, headers):
    ws.append(headers)
    for cell in ws[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center")
    ws.freeze_panes = "A2"


def write_excel(entries, fehler, xlsx_path):
    """entries: Liste von (Schulname, Hinweis, Daten). Schreibt Übersicht + ein Blatt pro Schule."""
    wb = Workbook()
    overview = wb.active
    overview.title = "Übersicht"
    _write_header(overview, ["Schule", "Schüler*innen gesamt", "davon weiblich", "Hinweis"])
    used = {"übersicht"}

    total_all = total_w = 0
    pruefen = False
    for school, hinweis, data in entries:
        gesamt = sum(row[2] for row in data)
        weiblich = sum(row[3] for row in data)
        if hinweis.startswith("PRÜFEN"):
            # Unklare Datensätze nicht in die Gesamtsumme einrechnen (sonst doppelt gezählt)
            pruefen = True
        else:
            total_all += gesamt
            total_w += weiblich

        ws = wb.create_sheet(_sheet_title(school, used))
        _write_header(ws, ["Jahrgang", "Klasse", "Gesamt", "Weiblich"])
        for row in data:
            ws.append(row)
        ws.append(["Summe", "", gesamt, weiblich])
        for cell in ws[ws.max_row]:
            cell.font = SUM_FONT
        for col, width in zip("ABCD", (12, 10, 10, 10)):
            ws.column_dimensions[col].width = width

        overview.append([school, gesamt, weiblich, hinweis])
        # Schulname in der Übersicht verlinkt auf das Datenblatt
        link_cell = overview.cell(row=overview.max_row, column=1)
        link_cell.hyperlink = Hyperlink(ref=link_cell.coordinate, location=f"'{ws.title}'!A1")
        link_cell.font = Font(color="0563C1", underline="single")

    for school in fehler:
        overview.append([school, None, None, "keine Schülerzahlen gefunden"])

    overview.append(["Summe aller Schulen", total_all, total_w,
                     "ohne Einträge mit PRÜFEN" if pruefen else ""])
    for cell in overview[overview.max_row]:
        cell.font = SUM_FONT
    for col, width in zip("ABCD", (40, 22, 16, 50)):
        overview.column_dimensions[col].width = width

    wb.save(xlsx_path)


def process_pdfs_in_folder(folder_path):
    if not os.path.isdir(folder_path):
        print(f"Eingabeordner nicht gefunden: {folder_path}")
        log(f"Eingabeordner nicht gefunden: {folder_path}")
        return

    schools = collect_school_files(folder_path)
    if not schools:
        print(f"Keine PDF- oder EML-Dateien gefunden in: {folder_path}")
        log(f"Keine PDF- oder EML-Dateien gefunden in: {folder_path}")
        return

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    txt_path = os.path.join(ergebnis_folder, f"Ergebnis_{timestamp}.txt")
    xlsx_path = os.path.join(ergebnis_folder, f"Ergebnis_{timestamp}.xlsx")
    count = 0
    fehler = []
    mehrdeutig = []
    excel_entries = []

    for school in sorted(schools):
        results, hinweis = analyse_school(school, schools[school])
        if not results:
            fehler.append(school)
            continue
        count += 1
        if len(results) == 1:
            titel = f"{school} [{hinweis}]" if hinweis else school
            append_to_ergebnis(titel, results[0][1], txt_path)
            excel_entries.append((school, hinweis, results[0][1]))
        else:
            # Unterschiedliche Datensätze für dieselbe Schule: alle ausgeben, zur Prüfung markieren
            mehrdeutig.append(school)
            for source, data in results:
                append_to_ergebnis(f"{school} [PRÜFEN - Quelle: {source}]", data, txt_path)
                excel_entries.append((school, f"PRÜFEN - mehrere Datensätze, Quelle: {source}", data))

    with open(txt_path, 'a', encoding='utf-8') as f:
        if mehrdeutig:
            f.write(f"Bitte prüfen (mehrere unterschiedliche Datensätze): {', '.join(mehrdeutig)}\n")
        if fehler:
            f.write(f"Fehler bei Schule (keine Schülerzahlen gefunden): {', '.join(fehler)}\n")
        f.write(f"Eingelesene Schulen: {count}\n")

    try:
        write_excel(excel_entries, fehler, xlsx_path)
        print(f"Excel: {xlsx_path}")
    except Exception as e:
        print(f"Excel-Datei konnte nicht erstellt werden: {e}")
        log(f"Excel-Datei konnte nicht erstellt werden: {e}")

    print(f"\nFertig. Ergebnis: {txt_path}")


if __name__ == "__main__":
    process_pdfs_in_folder(input_folder)
    input("\nDrücke Enter zum Beenden...")
