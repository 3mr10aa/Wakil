"""v1.0.7: convert_document on real files, and honest refusal where it must.

Fixtures are built byte by byte here (a real PDF with a correct xref table, a
real OOXML docx/xlsx, a real PNG), so the test does not depend on any external
file being present.
"""
from __future__ import annotations

import struct
import tempfile
import unittest
import unittest.mock
import zlib
import zipfile
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.tools import ToolError


def build_pdf(text: str = "Hello Wakil converter") -> bytes:
    """A minimal but structurally valid PDF with one page of text."""
    objects = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
                   b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                   + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects)+1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n"
            f"{xref_at}\n%%EOF\n").encode()
    return bytes(out)


def build_docx(paragraphs=("سطر أول", "سطر تاني")) -> bytes:
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    doc = f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>'
    buf = Path(tempfile.mkdtemp()) / "t.docx"
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("word/document.xml", doc)
    data = buf.read_bytes()
    buf.unlink()
    return data


def build_xlsx(rows=(("اسم", "مبلغ"), ("أحمد", "100"), ("سارة", "250"))) -> bytes:
    shared = [c for row in rows for c in row]
    sst = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           + "".join(f"<si><t>{c}</t></si>" for c in shared) + "</sst>")
    body = []
    idx = 0
    for r in rows:
        cells = []
        for _c in r:
            cells.append(f'<c t="s"><v>{idx}</v></c>')
            idx += 1
        body.append("<row>" + "".join(cells) + "</row>")
    sheet = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             "<sheetData>" + "".join(body) + "</sheetData></worksheet>")
    path = Path(tempfile.mkdtemp()) / "t.xlsx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    data = path.read_bytes()
    path.unlink()
    return data


def build_png(w=4, h=4) -> bytes:
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_agent(tmp):
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir(parents=True, exist_ok=True)
        self.agent = make_agent(self._tmp.name)

    def tearDown(self):
        self.agent.close()
        self._tmp.cleanup()

    def _put(self, name, data):
        path = self.ws / name
        path.write_bytes(data)
        return name

    def test_pdf_to_text(self):
        self._put("doc.pdf", build_pdf())
        out = self.agent.tools.convert_document("doc.pdf", "txt")
        self.assertIn("اتحول", out)
        text = (self.ws / "doc.txt").read_text(encoding="utf-8")
        self.assertIn("Hello Wakil converter", text)
        self.assertIn("sha256", out)

    def test_docx_to_markdown(self):
        self._put("memo.docx", build_docx())
        self.agent.tools.convert_document("memo.docx", "md")
        text = (self.ws / "memo.md").read_text(encoding="utf-8")
        self.assertIn("سطر أول", text)
        self.assertIn("سطر تاني", text)

    def test_xlsx_to_csv_is_real_csv(self):
        self._put("sheet.xlsx", build_xlsx())
        self.agent.tools.convert_document("sheet.xlsx", "csv")
        text = (self.ws / "sheet.csv").read_text(encoding="utf-8")
        lines = [l for l in text.strip().splitlines() if l]
        self.assertEqual(lines[0], "اسم,مبلغ")
        self.assertIn("أحمد,100", lines)

    def test_xlsx_to_tsv(self):
        self._put("sheet.xlsx", build_xlsx())
        self.agent.tools.convert_document("sheet.xlsx", "tsv")
        text = (self.ws / "sheet.tsv").read_text(encoding="utf-8")
        self.assertIn("أحمد\t100", text)

    def test_png_to_jpeg_and_back(self):
        self._put("pic.png", build_png())
        self.agent.tools.convert_document("pic.png", "jpeg")
        jpg = self.ws / "pic.jpeg"
        self.assertTrue(jpg.is_file())
        self.assertTrue(jpg.read_bytes().startswith(b"\xff\xd8\xff"))
        self.agent.tools.convert_document("pic.jpeg", "png", "again.png")
        again = self.ws / "again.png"
        self.assertTrue(again.read_bytes().startswith(b"\x89PNG"))

    def test_pdf_target_is_refused_with_the_reason_and_no_file(self):
        self._put("notes.txt", b"some text")
        with self.assertRaises(ToolError) as ctx:
            self.agent.tools.convert_document("notes.txt", "pdf")
        self.assertIn("reportlab", str(ctx.exception))
        self.assertFalse((self.ws / "notes.pdf").exists())
        self.assertEqual(list(self.ws.glob("*.part")), [])

    def test_unsupported_target_and_missing_source_are_refused(self):
        self._put("notes.txt", b"x")
        with self.assertRaises(ToolError):
            self.agent.tools.convert_document("notes.txt", "rtf")
        with self.assertRaises(ToolError):
            self.agent.tools.convert_document("nope.txt", "txt")
        with self.assertRaises(ToolError):
            self.agent.tools.convert_document("notes.txt", "txt")
        self.assertFalse((self.ws / "notes.txt.part").exists())

    def test_empty_source_produces_no_file(self):
        self._put("empty.txt", b"   \n")
        with self.assertRaises(ToolError):
            self.agent.tools.convert_document("empty.txt", "md")
        self.assertFalse((self.ws / "empty.md").exists())

    def test_paths_stay_inside_the_workspace(self):
        self._put("notes.txt", b"x")
        with self.assertRaises(ToolError):
            self.agent.tools.convert_document("notes.txt", "md", "../out.md")

    def test_classification_and_rate_limit(self):
        specs = self.agent.tools.specs()
        self.assertFalse(specs["convert_document"]["read_only"])
        self.assertEqual(specs["convert_document"]["approval"], "conditional")
        self.assertEqual(specs["convert_document"]["rate_limit_per_min"], 20)
        self.assertFalse(self.agent.tools.requires_approval(
            "convert_document", {"source": "a.pdf", "target": "txt",
                                 "output": "new.txt"}))


class PackagingTests(unittest.TestCase):
    """The dependency must land through the path the Windows installer uses."""

    ROOT = Path(__file__).resolve().parents[1]

    def test_requirements_txt_carries_the_conversion_dependencies(self):
        req = (self.ROOT / "requirements.txt").read_text(encoding="utf-8")
        active = [l.strip().lower() for l in req.splitlines()
                  if l.strip() and not l.strip().startswith("#")]
        self.assertTrue(any(l.startswith("pypdf") for l in active), active)
        self.assertTrue(any(l.startswith("pillow") for l in active), active)

    def test_installer_installs_from_requirements(self):
        ps1 = (self.ROOT / "scripts" / "Install-Agent.ps1").read_text(
            encoding="utf-8-sig")
        self.assertIn("pip install", ps1)
        self.assertIn("requirements.txt", ps1)

    def test_pyproject_declares_the_docs_extra(self):
        py = (self.ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("docs = [", py)
        self.assertIn("pypdf", py)
        self.assertIn("pillow", py)

    def test_missing_reader_is_a_clean_refusal_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True, exist_ok=True)
            agent = make_agent(tmp)
            try:
                (ws / "x.pdf").write_bytes(build_pdf())
                from agent.tools import ToolError as _TE
                with unittest.mock.patch.object(
                        type(agent.tools), "doc_read",
                        side_effect=RuntimeError("قراءة PDF تحتاج pypdf: pip install pypdf")):
                    with self.assertRaises(_TE) as ctx:
                        agent.tools.convert_document("x.pdf", "txt")
                self.assertIn("pip install", str(ctx.exception))
                self.assertFalse((ws / "x.txt").exists())
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
