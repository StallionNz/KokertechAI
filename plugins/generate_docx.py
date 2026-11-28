import os
import logging

from config import (
    WORKSPACE_DIR,
    is_protected_workspace_path,
    is_secret_workspace_path,
    is_within_workspace,
)

PLUGIN_METADATA = {
    "name": "Generate DOCX",
    "description": "Creates a Word document (.docx) with title and formatted content",
    "version": "1.0.0",
    "tags": ["document", "docx", "word", "generation"],
    "author": "KokertechAI",
    "requires": ["python-docx"],
    "permissions": ['fs_write']
}

COMMAND_NAME = "GENERATE_DOCX"
SCHEMA = {
    "action": "GENERATE_DOCX",
    "filename": "<name of the file, e.g., report.docx>",
    "title": "<document title>",
    "content": "<markdown or plain text content>"
}

def _is_table_block(lines: list) -> bool:
    """Detect if lines form a Markdown pipe-delimited table [EXT-22]."""
    if len(lines) < 2:
        return False
    header = lines[0].strip()
    separator = lines[1].strip()
    if '|' not in header or '|' not in separator:
        return False
    cleaned_sep = separator.replace('|', '').replace('-', '').replace(':', '').replace(' ', '')
    return len(cleaned_sep) == 0 and ('-' in separator)

def _parse_table_row(line: str) -> list:
    """Parse a single Markdown table row into stripped cell strings [EXT-22]."""
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [cell.strip() for cell in s.split('|')]

def execute(intent_json):
    raw_filename = intent_json.get("filename") or "report.docx"
    filename = str(raw_filename).strip() if raw_filename else "report.docx"
    raw_title = intent_json.get("title") or "Executive Report"
    title = str(raw_title).strip() if raw_title else "Executive Report"
    raw_content = intent_json.get("content") or ""
    content = str(raw_content) if raw_content is not None else ""

    if not filename.lower().endswith('.docx'):
        filename += '.docx'

    clean_path = filename.lstrip("\\/")
    full_path = os.path.realpath(os.path.abspath(os.path.join(WORKSPACE_DIR, clean_path)))

    raw_stem = os.path.splitext(os.path.basename(clean_path.rstrip("\\/")))[0].upper()
    full_stem = os.path.splitext(os.path.basename(full_path))[0].upper()
    _reserved_devices = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if raw_stem in _reserved_devices or full_stem in _reserved_devices:
        return "❌ Security Exception: Target path is a reserved Windows device name."

    # Security Gate: Prevent path traversal and protected/secret path overwrite
    if not is_within_workspace(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the workspace."
    if is_protected_workspace_path(full_path, WORKSPACE_DIR) or is_secret_workspace_path(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Writing to protected or secret workspace path is forbidden."

    try:
        import docx
    except ImportError:
        return "❌ 'python-docx' is not installed. Run: pip install python-docx"

    try:
        doc = docx.Document()
        doc.add_heading(title, 0)
        
        # Structured Markdown parsing for tables, headings, lists, and paragraphs [ENH-16, EXT-22]
        for block in content.split('\n\n'):
            block = block.strip()
            if not block:
                continue

            lines = block.split('\n')

            # Check for Markdown table block [EXT-22]
            if _is_table_block(lines):
                headers = _parse_table_row(lines[0])
                data_rows = [_parse_table_row(ln) for ln in lines[2:] if '|' in ln]
                col_count = len(headers)
                if col_count > 0:
                    table = doc.add_table(rows=1 + len(data_rows), cols=col_count)
                    try:
                        table.style = 'Table Grid'
                    except (KeyError, ValueError, AttributeError) as err:
                        logging.getLogger("GenerateDocxPlugin").debug(f"Table style fallback: {err}")

                    # Header row
                    hdr_cells = table.rows[0].cells
                    for c_idx, h_text in enumerate(headers):
                        hdr_cells[c_idx].text = h_text
                        for p in hdr_cells[c_idx].paragraphs:
                            for r in p.runs:
                                r.bold = True

                    # Data rows
                    for r_idx, r_data in enumerate(data_rows):
                        row_cells = table.rows[r_idx + 1].cells
                        for c_idx in range(min(col_count, len(r_data))):
                            row_cells[c_idx].text = r_data[c_idx]
                    continue

            first_line = lines[0].strip()
            if first_line.startswith('### '):
                doc.add_heading(first_line[4:].strip(), level=3)
                continue
            elif first_line.startswith('## '):
                doc.add_heading(first_line[3:].strip(), level=2)
                continue
            elif first_line.startswith('# '):
                doc.add_heading(first_line[2:].strip(), level=1)
                continue

            if any(line.strip().startswith(('-', '*', '• ')) for line in lines):
                for line in lines:
                    line_s = line.strip()
                    if line_s.startswith(('-', '*', '• ')):
                        doc.add_paragraph(line_s.lstrip('-*• ').strip(), style='List Bullet')
                    elif line_s:
                        doc.add_paragraph(line_s)
            else:
                doc.add_paragraph(block)
        
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        doc.save(full_path)
        return f"✅ Successfully generated Word document: {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as e:
        return f"❌ DOCX generation failed: {str(e)}"