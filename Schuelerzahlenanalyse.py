import os
import sys
import PyPDF2
import re
import datetime
import email
import email.policy
import tempfile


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


def process_single_pdf(pdf_path, name, display_name, txt_path):
    """Verarbeitet eine PDF und schreibt das Ergebnis. Gibt True bei Erfolg zurück."""
    matrix = pdf_to_matrix(pdf_path)
    schueler_analyse = extract_schueler_analyse(matrix)
    aggregated_data = aggregate_schueler_data(schueler_analyse)
    if not aggregated_data:
        log(f"{display_name}: keine Schülerzahlen gefunden.")
        return False
    append_to_ergebnis(name, aggregated_data, txt_path)
    log(f"{display_name} erfolgreich verarbeitet.")
    return True


def process_pdfs_in_folder(folder_path):
    if not os.path.isdir(folder_path):
        print(f"Eingabeordner nicht gefunden: {folder_path}")
        log(f"Eingabeordner nicht gefunden: {folder_path}")
        return

    extensions = ('.pdf', '.eml')
    input_files = [f for _, _, files in os.walk(folder_path) for f in files if f.lower().endswith(extensions)]
    if not input_files:
        print(f"Keine PDF- oder EML-Dateien gefunden in: {folder_path}")
        log(f"Keine PDF- oder EML-Dateien gefunden in: {folder_path}")
        return

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    txt_path = os.path.join(ergebnis_folder, f"Ergebnis_{timestamp}.txt")
    count = 0
    fehler = []

    for dirpath, _, filenames in os.walk(folder_path):
        for filename in filenames:
            lower = filename.lower()
            file_path = os.path.join(dirpath, filename)
            name = os.path.splitext(filename)[0]

            if lower.endswith('.pdf'):
                print(f"Verarbeite PDF: {file_path}")
                try:
                    if process_single_pdf(file_path, name, filename, txt_path):
                        count += 1
                    else:
                        fehler.append(name)
                except Exception as e:
                    fehler.append(name)
                    log(f"Fehler beim Verarbeiten von {filename}: {e}")

            elif lower.endswith('.eml'):
                print(f"Verarbeite EML: {file_path}")
                try:
                    with tempfile.TemporaryDirectory() as tmp_dir:
                        pdf_paths = extract_pdfs_from_eml(file_path, tmp_dir)
                        if not pdf_paths:
                            fehler.append(name)
                            log(f"{filename}: keine PDF-Anhänge gefunden.")
                            continue
                        for pdf_path in pdf_paths:
                            anhang = os.path.basename(pdf_path).split('_', 1)[1]
                            pdf_name = name if len(pdf_paths) == 1 else f"{name} ({os.path.splitext(anhang)[0]})"
                            display_name = f"{filename} -> {anhang}"
                            try:
                                if process_single_pdf(pdf_path, pdf_name, display_name, txt_path):
                                    count += 1
                                else:
                                    fehler.append(pdf_name)
                            except Exception as e:
                                fehler.append(pdf_name)
                                log(f"Fehler beim Verarbeiten von {display_name}: {e}")
                except Exception as e:
                    fehler.append(name)
                    log(f"Fehler beim Lesen von {filename}: {e}")

    with open(txt_path, 'a', encoding='utf-8') as f:
        if fehler:
            f.write(f"Fehler bei Schule: {', '.join(fehler)}\n")
        f.write(f"Eingelesene Schulen: {count}\n")


if __name__ == "__main__":
    process_pdfs_in_folder(input_folder)
    input("\nDrücke Enter zum Beenden...")
