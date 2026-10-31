import os

from config import WORKSPACE_DIR, is_within_workspace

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

def execute(intent_json):
    filename = intent_json.get("filename", "report.docx")
    title = intent_json.get("title", "Executive Report")
    content = intent_json.get("content", "")

    if not filename.endswith('.docx'):
        filename += '.docx'

    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, filename.lstrip("\\/")))

    # Security Gate: Prevent path traversal
    if not is_within_workspace(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the workspace."

    try:
        import docx
    except ImportError:
        return "❌ 'python-docx' is not installed. Run: pip install python-docx"

    try:
        doc = docx.Document()
        doc.add_heading(title, 0)
        
        # Structured Markdown parsing for headings, lists, and paragraphs [ENH-16]
        for block in content.split('\n\n'):
            block = block.strip()
            if not block:
                continue

            lines = block.split('\n')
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
        
        doc.save(full_path)
        return f"✅ Successfully generated Word document: {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as e:
        return f"❌ DOCX generation failed: {str(e)}"