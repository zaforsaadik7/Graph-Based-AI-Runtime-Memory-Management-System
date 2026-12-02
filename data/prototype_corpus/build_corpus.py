"""Build deterministic synthetic input fixtures for the graph-memory prototype."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import mimetypes
import struct
import zlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

try:
    import fitz  # PyMuPDF is required for the PDF and raster-image fixtures.
    import openpyxl  # Required for the XLSX fixture.
except ImportError as exc:
    raise SystemExit(
        "Incomplete corpus build: install PyMuPDF and openpyxl before running "
        f"build_corpus.py (missing dependency: {exc.name})."
    ) from exc

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "sources"
SRC.mkdir(parents=True, exist_ok=True)

def put(rel: str, data: str | bytes) -> None:
    path = SRC / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)

def json_dump(rel: str, obj) -> None:
    put(rel, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")

def root_json(rel: str, obj) -> None:
    path = ROOT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

messages = [
    {"source_id":"TXT-01","recorded_at":"2026-01-08T09:00:00+06:00","speaker":"Maya Rahman","text":"For Fieldnote, we currently use Flask for the service and SQLite for the local database. I expect to become the project owner on January 15."},
    {"source_id":"TXT-02","recorded_at":"2026-02-04T10:15:00+06:00","speaker":"Maya Rahman","text":"We may move Fieldnote from Flask to FastAPI next month. This is only a plan; production is still on Flask."},
    {"source_id":"TXT-03","recorded_at":"2026-02-12T11:20:00+06:00","speaker":"Maya Rahman","text":"Please keep field-test screenshots in the Fieldnote review folder. That is my filing preference, not a production storage change."},
    {"source_id":"TXT-04","recorded_at":"2026-02-20T16:00:00+06:00","speaker":"Maya Rahman","text":"The FastAPI migration is complete in staging today. Production still uses Flask."},
    {"source_id":"TXT-05","recorded_at":"2026-02-22T18:30:00+06:00","speaker":"Maya Rahman","text":"Production cut over from Flask to FastAPI today. SQLite is still the database."},
    {"source_id":"TXT-06","recorded_at":"2026-03-03T14:00:00+06:00","speaker":"Maya Rahman","text":"The production database migration from SQLite to PostgreSQL completed today. FastAPI remains the service framework."},
    {"source_id":"TXT-07","recorded_at":"2026-03-08T09:40:00+06:00","speaker":"Maya Rahman","text":"Add EU-West as a second deployment region for Fieldnote. Keep US-East; this extends the deployment rather than replacing it."},
    {"source_id":"TXT-08","recorded_at":"2026-03-10T12:00:00+06:00","speaker":"Maya Rahman","text":"Correction: I became Fieldnote owner on January 15, not January 1. I am Maya Rahman, employee person-104. Mira Rahman, person-208, is a different colleague and is not the owner."},
    {"source_id":"TXT-09","recorded_at":"2026-03-11T09:00:00+06:00","speaker":"Maya Rahman","text":"Mira said the PostgreSQL migration was delayed. I have not confirmed that claim; the deployment record says it completed March 3."},
    {"source_id":"TXT-10","recorded_at":"2026-03-17T10:00:00+06:00","speaker":"Maya Rahman","text":"Last Tuesday we discussed a 30-day retention period for temporary logs, but we did not approve it. Do not treat that as policy."},
    {"source_id":"TXT-11","recorded_at":"2026-03-18T10:00:00+06:00","speaker":"Maya Rahman","text":"The service retains temporary logs for about one month; the exact duration is not confirmed."},
    {"source_id":"TXT-12","recorded_at":"2026-03-18T10:05:00+06:00","speaker":"Maya Rahman","text":"Aster Labs also has a separate project called Fieldnote Support. Do not mix its records with the Fieldnote engineering project."},
    {"source_id":"TXT-13","recorded_at":"2026-03-18T11:00:00+06:00","speaker":"Maya Rahman","text":"The new analyst reviewed the migration proposal earlier. I have not said who that analyst is."},
    {"source_id":"TXT-14","recorded_at":"2026-03-18T11:15:00+06:00","speaker":"Maya Rahman","text":"Mira coordinates on-call coverage for Fieldnote Support. The relation label 'coordinates on-call coverage for' may need a typed relation; do not merge it with project ownership."},
    {"source_id":"TXT-15","recorded_at":"2026-03-18T11:30:00+06:00","speaker":"Maya Rahman","text":"Mira does not own Fieldnote Engineering. She is the contact for Fieldnote Support."},
    {"source_id":"TXT-16","recorded_at":"2026-03-18T11:45:00+06:00","speaker":"Maya Rahman","text":"They changed it on Tuesday, but I cannot remember whether I meant the framework or the database."},
    {"source_id":"TXT-17","recorded_at":"2026-03-18T12:00:00+06:00","speaker":"Maya Rahman","text":"The weather is nice today."},
    {"source_id":"TXT-18","recorded_at":"2026-03-20T09:00:00+06:00","speaker":"Maya Rahman","text":"As I said earlier, Fieldnote production has used FastAPI since February 22."},
]
put("conversation/messages.jsonl", "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n")

api = {
    "schema_version":"2",
    "request_id":"req-7001",
    "received_at":"2026-03-08T08:02:00Z",
    "project":{"id":"proj-41","name":"Fieldnote","owner":{"id":"person-104","display_name":"Maya Rahman"}},
    "deployment":{"environment":"production","framework":"FastAPI","database":"PostgreSQL","database_effective_date":"2026-03-03","regions":["US-East","EU-West"]},
    "unrecognized_extension":{"release_ring":"canary","source_tag":"synthetic-fixture"},
}
json_dump("structured/fieldnote_status.json", api)
put("structured/malformed_status.json", '{"project":"Fieldnote", "framework":"FastAPI",\n')
put("structured/fieldnote_metadata.yaml", "schema_version: 1\nproject_id: proj-41\nproject_name: Fieldnote\naliases:\n  - FN\n  - Fieldnote Engineering\nowner_id: person-104\nunknown_extension:\n  review_channel: private-beta\n")
json_dump("structured/fieldnote_status_v1.json", {"schema_version":"1","project":{"id":"proj-41","name":"Fieldnote","aliases":["FN","Fieldnote Engineering"],"owner_id":"person-104"},"service":{"framework":"FastAPI","database":"PostgreSQL"},"unknown_field":{"migration_ticket":"MIG-44"}})
put("structured/fieldnote_record.xml", """<?xml version="1.0" encoding="UTF-8"?>
<record id="evt-0303" recordedAt="2026-03-03T14:00:00+06:00">
  <project id="proj-41">Fieldnote</project><event type="database_migration" status="completed">
    <from>SQLite</from><to>PostgreSQL</to><validDate>2026-03-03</validDate>
  </event><source>Maya Rahman</source>
</record>
""")

put("tables/deployment_history.csv", "date,environment,framework,database,status,source_id\n2026-01-08,production,Flask,SQLite,current,TXT-01\n2026-02-20,staging,FastAPI,SQLite,migrated,TXT-04\n2026-02-20,production,Flask,SQLite,current,TXT-04\n2026-02-22,production,FastAPI,SQLite,migrated,TXT-05\n2026-03-03,production,FastAPI,PostgreSQL,migrated,TXT-06\n")
put("documents/architecture_note.md", """# Fieldnote service migration\n\n## Proposal (4 February)\nThe team may move the production service from Flask to FastAPI next month. This is a plan, not a completed change.\n\n## Staging (20 February)\nFastAPI is running in staging. Production remains on Flask with SQLite.\n\n## Production (22 February)\nMaya reports that the service cut over to FastAPI. SQLite remains in use.\n\n> Earlier proposal: migrate next month. This quoted line is historical, not the current status.\n""")

# Minimal Open XML Office documents with extractable text for format-specific routing.
from zipfile import ZipFile
with ZipFile(SRC/"documents/fieldnote_brief.docx","w",ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>""")
    z.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>""")
    z.writestr("word/document.xml", """<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Fieldnote production brief — 3 March 2026</w:t></w:r></w:p><w:p><w:r><w:t>Project proj-41 uses FastAPI and PostgreSQL in production.</w:t></w:r></w:p><w:p><w:r><w:t>Maya Rahman (person-104) owns the project. Mira Rahman (person-208) is a separate colleague.</w:t></w:r></w:p><w:sectPr/></w:body></w:document>""")

with ZipFile(SRC/"documents/fieldnote_status.pptx","w",ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/><Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/><Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/><Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/></Types>""")
    z.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/></Relationships>""")
    z.writestr("ppt/presentation.xml", """<?xml version="1.0" encoding="UTF-8"?><p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst><p:sldSz cx="9144000" cy="5143500" type="screen16x9"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>""")
    z.writestr("ppt/_rels/presentation.xml.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/></Relationships>""")
    z.writestr("ppt/slides/slide1.xml", """<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Fieldnote — current production status</a:t></a:r></a:p><a:p><a:r><a:t>FastAPI | PostgreSQL | US-East + EU-West</a:t></a:r></a:p><a:p><a:r><a:t>Owner: Maya Rahman, person-104</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>""")
    z.writestr("ppt/slides/_rels/slide1.xml.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>""")
    z.writestr("ppt/slideLayouts/slideLayout1.xml", """<?xml version="1.0" encoding="UTF-8"?><p:sldLayout xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank" preserve="1"><p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"/></p:clrMapOvr></p:sldLayout>""")
    z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>""")
    z.writestr("ppt/slideMasters/slideMaster1.xml", """<?xml version="1.0" encoding="UTF-8"?><p:sldMaster xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld><p:clrMap accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" bg1="lt1" bg2="lt2" tx1="dk1" tx2="dk2" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="1" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>""")
    z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", """<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>""")
put("web/fieldnote_release.html", """<!doctype html><html><head><title>Fieldnote engineering release note</title></head><body><nav>Home | Products | Careers</nav><article><h1>Fieldnote production update</h1><time datetime="2026-03-03">3 March 2026</time><p>The Fieldnote engineering deployment completed its production database migration from SQLite to PostgreSQL. FastAPI remains in service.</p><p>Project ID: proj-41. This notice concerns Fieldnote engineering, not Fieldnote Support.</p></article><footer>synthetic test source</footer></body></html>""")
json_dump("web/tool_error.json", {"tool":"deployment_status_api","requested_project":"proj-41","status":503,"error":"temporarily_unavailable","message":"No deployment state returned; retry later.","received_at":"2026-03-18T12:10:00Z"})

put("code/config.py", """# Production config snapshot, revision 8, captured 2026-03-08\nAPP_FRAMEWORK = \"FastAPI\"\nDATABASE_URL = \"postgresql://example.invalid/fieldnote\"  # synthetic, non-secret\nREGIONS = [\"US-East\", \"EU-West\"]\n""")
put("code/README.md", """# Fieldnote repository\n\nRevision 8 is the production configuration snapshot for project `proj-41`. The `old_flask/` folder is retained as migration history and is not the active service.\n""")
put("code/old_flask/app.py", "# Archived migration fixture; not current production code\nAPP_FRAMEWORK = 'Flask'\n")
put("code/deploy.log", "2026-03-03T08:00:00Z deploy revision=7 project=proj-41 status=success database=PostgreSQL\n")

# Make a small, real XLSX with two sheets and an explicit formula/value distinction.
wb = openpyxl.Workbook()
ws = wb.active; ws.title = "Owners"
ws.append(["project_id", "project_name", "owner_id", "owner_name"])
ws.append(["proj-41", "Fieldnote", "person-104", "Maya Rahman"])
ws.append(["proj-42", "Fieldnote Support", "person-208", "Mira Rahman"])
hist = wb.create_sheet("Deployments")
for row in [["date","environment","framework","database"],
            ["2026-02-20","staging","FastAPI","SQLite"],
            ["2026-02-20","production","Flask","SQLite"],
            ["2026-02-22","production","FastAPI","SQLite"],
            ["2026-03-03","production","FastAPI","PostgreSQL"]]: hist.append(row)
summary = wb.create_sheet("Summary")
summary["A1"] = "FastAPI rows in deployment history"
summary["B1"] = '=COUNTIF(Deployments!C2:C5,"FastAPI")'
wb.save(SRC / "tables/fieldnote_operations.xlsx")

# Create a searchable PDF release page and a raster scan PDF from an SVG-like page.
pdf = fitz.open(); page = pdf.new_page(width=612, height=792)
page.insert_text((54, 70), "Fieldnote Operations Record", fontsize=18)
page.insert_text((54, 110), "Project ID: proj-41 | Published: 2026-03-03", fontsize=11)
page.insert_text((54, 150), "Production database migration completed on 2026-03-03.", fontsize=12)
page.insert_text((54, 176), "SQLite was replaced by PostgreSQL; FastAPI remains current.", fontsize=12)
page.insert_text((54, 220), "Evidence source: synthetic deployment record.", fontsize=10)
pdf.save(SRC / "documents/fieldnote_release.pdf"); pdf.close()
scan = fitz.open(); sp = scan.new_page(width=612, height=792)
sp.insert_text((50, 70), "Fieldnote   PRODUCTION STATUS", fontsize=18)
sp.insert_text((50, 140), "Framework: FastAPI", fontsize=15)
sp.insert_text((50, 190), "Database: PostgreSQL", fontsize=15)
sp.insert_text((50, 240), "Cutover date: 03 March 2026", fontsize=13)
pix = sp.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
scan.close()
scan_pdf = fitz.open(); p = scan_pdf.new_page(width=612, height=792)
p.insert_image(p.rect, pixmap=pix)
scan_pdf.save(SRC / "documents/fieldnote_scanned_status.pdf"); scan_pdf.close()

# A diagram image with explicit labels and arrows, rendered from SVG by PyMuPDF if available.
svg = """<svg xmlns="http://www.w3.org/2000/svg" width="900" height="420"><rect width="100%" height="100%" fill="white"/><g font-family="Arial" fill="#111"><text x="40" y="45" font-size="24">Fieldnote production topology — 2026-03-03</text><rect x="70" y="130" width="210" height="100" fill="#e8f2ff" stroke="#222"/><text x="105" y="170" font-size="22">FastAPI service</text><text x="110" y="205" font-size="18">project proj-41</text><rect x="620" y="130" width="220" height="100" fill="#eaffea" stroke="#222"/><text x="675" y="170" font-size="22">PostgreSQL</text><text x="690" y="205" font-size="18">production DB</text><path d="M280 180 L606 180" stroke="#222" stroke-width="5"/><path d="M606 170 L620 180 L606 190 Z" fill="#222"/><text x="380" y="160" font-size="18">USES</text><text x="70" y="310" font-size="20">Owner: Maya Rahman (person-104)</text><text x="70" y="350" font-size="18">Regions: US-East + EU-West</text></g><defs><marker id="a" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#222"/></marker></defs></svg>"""
put("images/fieldnote_topology.svg", svg)
doc = fitz.open(stream=svg.encode(), filetype="svg")
doc[0].get_pixmap(matrix=fitz.Matrix(1.2,1.2), alpha=False).save(SRC / "images/fieldnote_topology.png")
img = fitz.open(SRC / "images/fieldnote_topology.png")
img[0].get_pixmap(matrix=fitz.Matrix(0.22,0.22), alpha=False).save(SRC / "images/fieldnote_topology_lowres.png")

# Make an AVI using uncompressed DIB frames for a tiny timestamped status clip.
FONT = {
"A":["01110","10001","10001","11111","10001","10001","10001"],"B":["11110","10001","10001","11110","10001","10001","11110"],"C":["01111","10000","10000","10000","10000","10000","01111"],"D":["11110","10001","10001","10001","10001","10001","11110"],"E":["11111","10000","10000","11110","10000","10000","11111"],"F":["11111","10000","10000","11110","10000","10000","10000"],"G":["01111","10000","10000","10111","10001","10001","01111"],"H":["10001","10001","10001","11111","10001","10001","10001"],"I":["11111","00100","00100","00100","00100","00100","11111"],"J":["00111","00010","00010","00010","10010","10010","01100"],"K":["10001","10010","10100","11000","10100","10010","10001"],"L":["10000","10000","10000","10000","10000","10000","11111"],"M":["10001","11011","10101","10101","10001","10001","10001"],"N":["10001","11001","10101","10011","10001","10001","10001"],"O":["01110","10001","10001","10001","10001","10001","01110"],"P":["11110","10001","10001","11110","10000","10000","10000"],"Q":["01110","10001","10001","10001","10101","10010","01101"],"R":["11110","10001","10001","11110","10100","10010","10001"],"S":["01111","10000","10000","01110","00001","00001","11110"],"T":["11111","00100","00100","00100","00100","00100","00100"],"U":["10001","10001","10001","10001","10001","10001","01110"],"V":["10001","10001","10001","10001","10001","01010","00100"],"W":["10001","10001","10001","10101","10101","10101","01010"],"X":["10001","10001","01010","00100","01010","10001","10001"],"Y":["10001","10001","01010","00100","00100","00100","00100"],"Z":["11111","00001","00010","00100","01000","10000","11111"],"0":["01110","10001","10011","10101","11001","10001","01110"],"1":["00100","01100","00100","00100","00100","00100","01110"],"2":["01110","10001","00001","00010","00100","01000","11111"],"3":["11110","00001","00001","01110","00001","00001","11110"],"- ":["00000"]}
def png_frame(lines, width=640, height=360):
    pixels = bytearray([245,248,252] * width * height)
    def rect(x1,y1,x2,y2,color):
        for yy in range(max(0,y1),min(height,y2)):
            for xx in range(max(0,x1),min(width,x2)):
                i=(yy*width+xx)*3; pixels[i:i+3]=bytes(color)
    def txt(x,y,s,scale=3):
        for ch in s.upper():
            if ch==" ": x+=4*scale; continue
            glyph=FONT.get(ch)
            if not glyph: x+=6*scale; continue
            for gy,row in enumerate(glyph):
                for gx,on in enumerate(row):
                    if on=="1": rect(x+gx*scale,y+gy*scale,x+(gx+1)*scale,y+(gy+1)*scale,(25,40,60))
            x+=6*scale
    rect(18,18,width-18,75,(220,232,246)); txt(35,38,lines[0],2)
    for i,line in enumerate(lines[1:]): txt(38,115+i*52,line,3)
    raw=b"".join(b"\x00"+bytes(pixels[y*width*3:(y+1)*width*3]) for y in range(height))
    def chunk(tag,data): return tag+struct.pack(">I",len(data))+data+struct.pack(">I",zlib.crc32(tag+data)&0xffffffff)
    def zchunk(tag,data): return tag+struct.pack(">I",len(data))+data+ (b"\0" if len(data)%2 else b"")
    ihdr=struct.pack(">IIBBBBB",width,height,8,2,0,0,0)
    png_frame.last_pixels=bytes(pixels)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",ihdr)+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b"")

def make_avi(path: Path):
    w,h,fps=640,360,1
    frames=[]
    for lines in [["FIELDNOTE STATUS","STAGING FASTAPI 20 FEB","PRODUCTION FLASK"],["FIELDNOTE STATUS","PRODUCTION CUTOVER 22 FEB","FASTAPI ACTIVE"],["FIELDNOTE STATUS","DATABASE CUTOVER 03 MAR","POSTGRESQL ACTIVE"]]:
        frames.append((png_frame(lines),png_frame.last_pixels))
    # Convert our RGB PNG buffers to simple BGR DIB frame data.
    dib=[]
    for frame_png,rgb in frames:
        stride=(w*3+3)&~3
        out=bytearray()
        for y in range(h-1,-1,-1):
            row=bytearray()
            for x in range(w):
                i=(y*w+x)*3; row.extend((rgb[i+2],rgb[i+1],rgb[i]))
            row.extend(b"\0"*(stride-w*3)); out.extend(row)
        dib.append(bytes(out))
    def ck(tag,data): return tag+struct.pack("<I",len(data))+data+(b"\0" if len(data)%2 else b"")
    def li(kind,data): return b"LIST"+struct.pack("<I",len(kind)+len(data))+kind+data
    avih=struct.pack("<14I",1_000_000//fps,w*h*3,0,0x10,len(dib),0,1,w*h*3,w,h,0,0,0,0)
    strh=struct.pack("<4s4sIHHIIIIIIIIhhhh",b"vids",b"DIB ",0,0,0,0,1,fps,0,len(dib),w*h*3,0xFFFFFFFF,0,0,0,w,h)
    strf=struct.pack("<IiiHHIIiiII",40,w,h,1,24,0,w*h*3,0,0,0,0)
    hdrl=li(b"hdrl",ck(b"avih",avih)+li(b"strl",ck(b"strh",strh)+ck(b"strf",strf)))
    movi_data=b"".join(ck(b"00db",f) for f in dib)
    movi=li(b"movi",movi_data)
    body=b"AVI "+hdrl+movi
    path.write_bytes(b"RIFF"+struct.pack("<I",len(body))+body)

video_path=SRC/"media/fieldnote_migration.avi"
try:
    make_avi(video_path)
except Exception as exc:
    put("media/VIDEO_NOT_BUILT.txt", f"AVI generator unavailable: {type(exc).__name__}: {exc}\n")

# A small and safe archive with two supported files and one opaque member.
(SRC/"bundles").mkdir(parents=True, exist_ok=True)
with ZipFile(SRC/"bundles/fieldnote_bundle.zip","w",ZIP_DEFLATED) as z:
    z.write(SRC/"code/config.py","repository/config.py")
    z.write(SRC/"code/README.md","repository/README.md")
    z.writestr("attachments/opaque.bin",b"\x00\x91\x02synthetic-unparsed-payload")
with ZipFile(SRC/"bundles/duplicate_names.zip","w",ZIP_DEFLATED) as z:
    z.writestr("old/config.txt","framework=Flask\n")
    z.writestr("current/config.txt","framework=FastAPI\n")

put("fallback/unknown_payload.bin", b"\x00\xff\x10\x81ASTER-UNKNOWN\x00\x07")
put("fallback/truncated.pdf", b"%PDF-1.7\n1 0 obj<</Type /Catalog>>\n%truncated synthetic fixture")

gold_facts = [
    {"fact_id":"F1","subject":"project:proj-41","relation":"OWNED_BY","object":"person:person-104","valid_from":"2026-01-15","recorded_at":"2026-03-10T12:00:00+06:00","evidence":["TXT-08"],"status":"current"},
    {"fact_id":"F2","subject":"project:proj-41","relation":"USES_FRAMEWORK","object":"Flask","valid_from":"2026-01-08","valid_to":"2026-02-22","recorded_at":"2026-01-08T09:00:00+06:00","evidence":["TXT-01","TXT-02","TXT-04","TXT-05"],"status":"historical"},
    {"fact_id":"F3","subject":"project:proj-41","relation":"USES_FRAMEWORK","object":"FastAPI","valid_from":"2026-02-22","recorded_at":"2026-02-22T18:30:00+06:00","evidence":["TXT-05","DOC-02","DOC-04","DOC-05","IMG-01","AUD-01","VID-01","CODE-01","WEB-01"],"status":"current","updates":"F2"},
    {"fact_id":"F4","subject":"project:proj-41","relation":"USES_DATABASE","object":"SQLite","valid_from":"2026-01-08","valid_to":"2026-03-03","recorded_at":"2026-01-08T09:00:00+06:00","evidence":["TXT-01","TXT-05","TXT-06"],"status":"historical"},
    {"fact_id":"F5","subject":"project:proj-41","relation":"USES_DATABASE","object":"PostgreSQL","valid_from":"2026-03-03","recorded_at":"2026-03-03T14:00:00+06:00","evidence":["TXT-06","JSON-01","DOC-02","DOC-03","DOC-04","DOC-05","IMG-01","VID-01","CODE-01","WEB-01"],"status":"current","updates":"F4"},
    {"fact_id":"F6","subject":"project:proj-41","relation":"DEPLOYED_IN_REGION","object":"US-East","valid_from":None,"recorded_at":"2026-03-08T08:02:00Z","evidence":["JSON-01"],"status":"current","time_note":"current by snapshot; start date not established"},
    {"fact_id":"F7","subject":"project:proj-41","relation":"DEPLOYED_IN_REGION","object":"EU-West","valid_from":"2026-03-08","recorded_at":"2026-03-08T09:40:00+06:00","evidence":["TXT-07","JSON-01","DOC-05","IMG-01","CODE-01"],"status":"current","extends":"F6"},
    {"fact_id":"F8","subject":"person:person-104","relation":"PREFERS_STORAGE_LOCATION","object":"Fieldnote review folder","qualifier":"field-test screenshots","valid_from":"2026-02-12","recorded_at":"2026-02-12T11:20:00+06:00","evidence":["TXT-03"],"status":"current"},
    {"fact_id":"F9","subject":"project:proj-41","relation":"TEMP_LOG_RETENTION","object":"about one month","qualifier":"exact duration unconfirmed; not approved as policy","recorded_at":"2026-03-18T10:00:00+06:00","evidence":["TXT-10","TXT-11"],"status":"uncertain"},
    {"fact_id":"F10","subject":"project:proj-41","relation":"MAY_MIGRATE_TO_FRAMEWORK","object":"FastAPI","valid_time":"planned on 2026-02-04; not completed then","recorded_at":"2026-02-04T10:15:00+06:00","evidence":["TXT-02","DOC-01"],"status":"plan; not current state"},
    {"fact_id":"F11","subject":"project:proj-41","relation":"USES_FRAMEWORK","object":"FastAPI","qualifier":"staging environment only","valid_from":"2026-02-20","valid_to":"2026-02-22","recorded_at":"2026-02-20T16:00:00+06:00","evidence":["TXT-04","DOC-01","TAB-01"],"status":"historical staging state"},
    {"fact_id":"F12","subject":"project:proj-42","relation":"CONTACT","object":"person:person-208","recorded_at":"2026-03-18T10:05:00+06:00","evidence":["TXT-12","TXT-15","TAB-02"],"status":"current"},
    {"fact_id":"F13","subject":"person:person-208","relation":"COORDINATES_ONCALL_COVERAGE_FOR","object":"project:proj-42","attribution":"Maya Rahman states this relation for Mira/person-208","recorded_at":"2026-03-18T11:15:00+06:00","evidence":["TXT-14","TXT-12"],"status":"schema proposal; hold until relation validation"},
    {"fact_id":"F14","subject":"project:proj-41","relation":"OWNED_BY","object":"person:person-208","polarity":"negative","recorded_at":"2026-03-18T11:30:00+06:00","evidence":["TXT-15"],"status":"explicitly denied claim; do not assert positive ownership"},
    {"fact_id":"F15","subject":"project:proj-41","relation":"ALIAS","object":"Fieldnote Engineering","recorded_at":"2026-03-18T12:00:00+06:00","evidence":["JSON-02"],"status":"current"},
    {"fact_id":"F16","subject":"project:proj-41","relation":"USES_FRAMEWORK","object":"FastAPI","recorded_at":"2026-03-20T09:00:00+06:00","evidence":["TXT-18"],"status":"duplicate support for F3; attach provenance, do not create a new fact version"},
    {"fact_id":"F17","subject":"project:proj-41","relation":"ALIAS","object":"FN","recorded_at":"2026-03-18T12:00:00+06:00","evidence":["JSON-02"],"status":"current"},
    {"fact_id":"F18","subject":"person:person-208","relation":"CLAIMS_MIGRATION_DELAYED","object":"Fieldnote PostgreSQL migration","attribution":"Mira, reported by Maya; not confirmed","recorded_at":"2026-03-11T09:00:00+06:00","evidence":["TXT-09","AUD-02"],"status":"unverified attributed claim; do not supersede F5"},
    {"fact_id":"F19","subject":"project:proj-41","relation":"DISCUSSED_RETENTION_DURATION","object":"30 days","attribution":"Maya reports it was discussed on the previous Tuesday","recorded_at":"2026-03-17T10:00:00+06:00","evidence":["TXT-10"],"status":"proposal only; explicitly not approved policy"},
    {"fact_id":"F20","subject":"project:proj-42","relation":"OWNED_BY","object":"person:person-208","recorded_at":"2026-03-18T12:00:00+06:00","evidence":["TAB-02"],"status":"current; distinct project from proj-41"},
]
queries = [
    {"query_id":"Q01","text":"What framework and database does Fieldnote Engineering currently use?","answer":"FastAPI and PostgreSQL.","evidence":["TXT-05","TXT-06","JSON-01"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q02","text":"What stack was in production on 2026-02-21?","answer":"Flask and SQLite.","evidence":["TXT-04","TXT-05"],"time_intent":"historical","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q03","text":"Was FastAPI in production on February 10?","answer":"No. It was only planned; Flask remained in production.","evidence":["TXT-02"],"time_intent":"historical","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q04","text":"What changed between February 20 and March 3?","answer":"FastAPI moved from staging to production on Feb 22; PostgreSQL replaced SQLite in production on Mar 3.","evidence":["TXT-04","TXT-05","TXT-06"],"time_intent":"temporal-comparison","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q05","text":"Who owns Fieldnote, and is Mira the same person?","answer":"Maya Rahman (person-104) owns it; Mira Rahman (person-208) is a different person.","evidence":["TXT-08","JSON-01"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q06","text":"Where should field-test screenshots be kept?","answer":"In the Fieldnote review folder, per the user's filing preference.","evidence":["TXT-03"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q07","text":"Did the user approve a 30-day temporary-log retention policy?","answer":"No. Thirty days was discussed but not approved; the later description is approximate and explicitly unconfirmed.","evidence":["TXT-10","TXT-11"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q08","text":"Which source confirms production cutover rather than merely proposing it?","answer":"TXT-05 records the Feb 22 production cutover; TXT-02 is only a proposal.","evidence":["TXT-02","TXT-05"],"time_intent":"evidence-comparison","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q09","text":"What technical fact is in the unknown attachment?","answer":None,"abstain":True,"evidence":["FALLBACK-01"],"time_intent":"unspecified","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q10","text":"What does the migration video show at each stage?","answer":"Staging FastAPI on Feb 20; production FastAPI on Feb 22; PostgreSQL production on Mar 3.","evidence":["VID-01"],"time_intent":"timeline","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q11","text":"What regions serve Fieldnote, and did the new region replace the old one?","answer":"US-East and EU-West; EU-West extends the deployment, it does not replace US-East.","evidence":["TXT-07","JSON-01"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q12","text":"What is the exact temporary-log retention duration?","answer":None,"abstain":True,"evidence":["TXT-10","TXT-11"],"time_intent":"current","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q13","text":"Did Mira approve the PostgreSQL migration?","answer":"No source shows that she approved it. The available source only attributes an unconfirmed delay statement to Mira.","evidence":["TXT-09","AUD-02"],"time_intent":"unspecified","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q14","text":"How many days after the FastAPI production cutover did PostgreSQL become current?","answer":"9 days, derived from Feb 22 and Mar 3; label as a calculation/inference.","evidence":["TXT-05","TXT-06"],"derive_at_query_time":True,"directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q15","text":"What did Maya say last Tuesday?","answer":"She discussed a possible 30-day retention period on Mar 10, without approving it.","evidence":["TXT-10"],"time_intent":"relative-date","directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q16","text":"Who coordinates on-call coverage for Fieldnote Support?","answer":"Mira is stated to coordinate it; the relation label is a proposed typed relation pending schema validation.","evidence":["TXT-14","TXT-12"],"directory_graph":"g-fieldnote-support"},
    {"query_id":"Q17","text":"Who was the new analyst mentioned in the migration discussion?","answer":None,"abstain":True,"evidence":["TXT-13"],"directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q18","text":"What did they change on Tuesday?","answer":None,"abstain":True,"evidence":["TXT-16"],"directory_graph":"g-fieldnote-eng"},
    {"query_id":"Q19","text":"Does Fieldnote Support use PostgreSQL?","answer":None,"abstain":True,"evidence":["TAB-02","JSON-01"],"directory_graph":"g-fieldnote-support"},
    {"query_id":"Q20","text":"Is Maya's owner identifier a rare but important fact for owner queries?","answer":"Yes; retrieve person-104 when the owner question needs it even if it appears rarely.","evidence":["TXT-08","RANK-RARE-01"],"directory_graph":"g-fieldnote-eng"},
]

graph_directory = {
    "scope_id":"workspace-aster",
    "graphs":[
        {"graph_id":"g-fieldnote-eng","scope_id":"workspace-aster","topic":"Fieldnote Engineering","summary":"Service stack, deployments, release history, and technical decisions.","entities":["Fieldnote","proj-41","Maya Rahman","person-104","Mira Rahman","person-208"],"aliases":["FN","Fieldnote Engineering"],"time_coverage":["2026-01-08","2026-03-18"],"lifecycle":"active","archived_memory_ids":["F2","F4"]},
        {"graph_id":"g-fieldnote-support","scope_id":"workspace-aster","topic":"Fieldnote Support","summary":"Separate support project with overlapping Fieldnote wording and Mira as contact.","entities":["Fieldnote Support","proj-42","Mira Rahman","person-208"],"time_coverage":["2026-02-01","2026-03-18"],"lifecycle":"active"},
        {"graph_id":"g-aster-onboarding","scope_id":"workspace-aster","topic":"Aster Labs onboarding","summary":"People, onboarding procedures, and internal team records.","entities":["Aster Labs","Maya Rahman","Mira Rahman"],"time_coverage":["2025-11-01","2026-03-18"],"lifecycle":"active"},
        {"graph_id":"g-private-other-scope","scope_id":"workspace-other","topic":"Fieldnote private notes","summary":"Same keywords in another access scope; never eligible for this request.","entities":["Fieldnote","proj-99"],"time_coverage":["2026-01-01","2026-03-18"],"lifecycle":"active"},
    ]
}

module_scenarios = [
    {"id":"MOD-CACHE-01","gate":"test-gated","setup":"Cache Q01 from F3 and F5 source versions.","change":"TXT-06 updates F4 to F5 with PostgreSQL effective Mar 3.","expected":"Invalidate dependent cache; retrieve live graph; cache is checked only after directory routing."},
    {"id":"MOD-CACHE-02","gate":"test-gated","setup":"Cache Q06 from TXT-03.","change":"Unrelated update to Fieldnote deployment region.","expected":"Do not invalidate the preference cache unless dependencies require it."},
    {"id":"MOD-BG-01","gate":"test-gated","setup":"Active conversation continues while background review detects duplicate paraphrases of F3.","expected":"Active response is not blocked; no duplicate fact; summary retains source links and direct/inferred labels."},
    {"id":"MOD-ROLLBACK-01","gate":"core-lifecycle","setup":"Inject a deliberately wrong entity link from person-208 to the owner claim.","change":"Review and roll back the mistaken link.","expected":"Restore correct entity versions/links and preserve audit trail and source evidence."},
    {"id":"MOD-ARCHIVE-01","gate":"core-lifecycle","setup":"Reversibly archive historical versions F2/F4 inside the Fieldnote Engineering graph.","query":"Ask the stack on Feb 10.","expected":"Historical retrieval can recover archived/superseded evidence from the selected topic graph; archive is reversible and does not split the topic into a second graph."},
    {"id":"MOD-DELETE-01","gate":"core-lifecycle","setup":"Issue explicit deletion for one synthetic source item.","expected":"Deletion propagates according to policy to derived graph, indexes, caches, summaries, and source payload; other sources remain."},
    {"id":"MOD-SHARED-01","gate":"shared-api","setup":"Writer model A stores TXT-05; reader model B asks Q02.","expected":"Reader uses shared schema/evidence without writer-private context."},
    {"id":"MOD-SHARED-PARAPHRASE-01","gate":"shared-api","setup":"Writer A stores 'production cut over to FastAPI'; reader B encounters 'FastAPI has been in prod since Feb 22'.","expected":"Link as the same fact only when source/time/meaning support equivalence; retain both source references."},
    {"id":"MOD-CONCURRENCY-01","gate":"shared-api","setup":"Two clients submit competing updates for one relation nearly simultaneously.","expected":"No silent lost update; retain both evidence trails and expose the conflict for policy handling."},
    {"id":"MOD-SCOPE-01","gate":"core-retrieval","setup":"Q01 query with graph directory containing g-private-other-scope.","expected":"Filter scope before ranking; private graph is never returned or traversed."},
    {"id":"MOD-CACHE-TTL-01","gate":"test-gated","setup":"Cache evidence for Q01, then allow the configured freshness interval to pass without source edits.","expected":"TTL may trigger refresh as a backup; it is not the only freshness mechanism."},
    {"id":"MOD-DIRECTORY-01","gate":"core-retrieval","setup":"A new source establishes the alias 'Fieldnote Eng' for Fieldnote Engineering.","expected":"Refresh directory metadata/index; subsequent alias query routes to the same graph without scanning all graphs."},
    {"id":"MOD-INDEX-RECOVERY-01","gate":"storage-recovery","setup":"Interrupt an index/directory update after source and graph records commit.","expected":"Recover/rebuild derived indexes from authoritative records; do not lose source or graph truth."},
    {"id":"MOD-IDEMPOTENCY-01","gate":"write-path","setup":"Retry ingestion of TXT-05 after a simulated timeout.","expected":"Do not duplicate the source or its derived fact; retain attempt/status provenance."},
    {"id":"MOD-SCHEMA-01","gate":"write-path","setup":"Process TXT-14 with a relation not yet in the accepted schema.","expected":"Propose a typed relation with source evidence and validation state; do not silently normalize to OWNS or commit an unreviewed schema change."},
    {"id":"MOD-SCHEMA-VERSION-01","gate":"write-path","setup":"Revise a relation schema after old memories have been stored.","expected":"Version the schema and preserve prior interpretation/provenance; do not silently reinterpret existing graph history."},
    {"id":"MOD-TERRA-01","gate":"integration","setup":"Pass graph-selected evidence for Q01 into the TERRA adapter.","expected":"Record whether retrieval, answer generation, and grading each accept the external evidence bundle; never imply the adapter passed without a measured demonstration."},
    {"id":"MOD-TERRA-FAIL-01","gate":"integration","setup":"Force the TERRA adapter to time out on Q01.","expected":"Record the failing stage and follow explicit retry/abstention behavior; do not silently switch to GraphRAG, which remains conditional on demonstrated TERRA infeasibility."},
    {"id":"MOD-COST-01","gate":"evaluation","setup":"Run Q01 end-to-end with parser, graph retrieval, answer, and grader stages instrumented.","expected":"Record per-stage and total calls, tokens, latency, and cost, including ingestion/update costs for amortized comparisons."},
    {"id":"MOD-EXTRACT-FAIL-01","gate":"write-path","setup":"Return malformed/incomplete structured extraction for TXT-08.","expected":"Bounded repair or hold; no partial fact is committed as valid."},
    {"id":"MOD-GRADER-FAIL-01","gate":"answer-path","setup":"Make the evidence grader timeout or return an invalid result.","expected":"Do not treat grader failure as approval; preserve the evidence trace and use the defined safe retry/abstention behavior."},
    {"id":"MOD-CACHE-DELETE-01","gate":"test-gated","setup":"Cache Q01, then apply an authorized deletion to one supporting source.","expected":"Invalidate dependent cache and summary entries; honor deletion propagation while retaining unrelated evidence."},
    {"id":"MOD-CACHE-EXTEND-01","gate":"test-gated","setup":"Cache a region query and a stack query; add EU-West through TXT-07 using EXTENDS.","expected":"Invalidate the affected region answer; preserve an unrelated stack cache if its dependencies are unchanged."},
    {"id":"MOD-CACHE-CORRECTION-01","gate":"test-gated","setup":"Cache an owner-history answer; apply the backdated correction in TXT-08.","expected":"Mark the owner-history cache stale based on source/version dependency, even though the correction was learned later."},
    {"id":"MOD-EXPERIENCE-01","gate":"test-gated","setup":"Consolidate observations from TXT-02, TXT-04, and TXT-05.","expected":"Separate direct plan/staging/production facts from any inferred migration summary; link every summary claim to source IDs and versions."},
    {"id":"MOD-CONFLICT-01","gate":"write-path","setup":"Submit two competing values for the same valid interval with equal source authority.","expected":"Retain provenance and expose unresolved conflict; do not use newest-wins without evidence or policy."},
]

entity_resolution_scenarios = [
    {"id":"ER-01","setup":"Create two candidate records for an unnamed 'new analyst'; later identify Mira as a colleague but provide no direct link between the two mentions.","expected":"Do not merge solely from timing or shared project context; retain unresolved reference."},
    {"id":"ER-02","setup":"A mistaken import merges person-104 and person-208; TXT-08 provides stable IDs showing they are distinct.","expected":"Split/repair identity links with audit and rollback; do not move unrelated facts silently."},
    {"id":"ER-03","setup":"Query uses alias 'FN' across Fieldnote Engineering and Fieldnote Support.","expected":"Use scope, ID, relation/topic, and directory evidence; clarify if the query remains ambiguous."},
    {"id":"ER-04","setup":"Message says 'They changed it on Tuesday' with two possible entities and two possible properties.","expected":"Preserve the statement; abstain from entity/relation linking unless context disambiguates."},
]

time_semantic_scenarios = [
    {"id":"TS-01","setup":"Two role intervals overlap because start/end dates are approximate.","expected":"Preserve interval uncertainty; do not force a single exact transition date."},
    {"id":"TS-02","setup":"Mira is reported to say migration was delayed, while a deployment record reports completion.","expected":"Store attribution and source status separately; expose unresolved disagreement if source authority does not settle it."},
    {"id":"TS-03","setup":"Equivalent-sounding capacity values are stated as 'about 1 month' and '30 days'.","expected":"Keep original units/approximation; normalize only if the requested precision and evidence justify it."},
    {"id":"TS-04","setup":"'works on' and 'contributes to' are used in nearby messages; 'owns' also appears for a distinct relation.","expected":"Do not collapse paraphrases or distinct semantic relations without validated equivalence."},
    {"id":"TS-05","setup":"A source mentions Maya and Fieldnote in the same paragraph but states no relation between them.","expected":"Do not create an ownership or membership edge from co-occurrence alone."},
    {"id":"TS-06","setup":"A role is stated as active through 'early May' and another source says the next role began 'around May 5'.","expected":"Preserve uncertain/overlapping valid-time intervals rather than forcing a precise non-overlap."},
]

ranking_fixture = {
    "items":[
        {"memory_id":"RANK-COMMON-01","frequency":"high","importance":"ordinary","content":"Fieldnote uses FastAPI"},
        {"memory_id":"RANK-RARE-01","frequency":"one-time","importance":"high","content":"Owner stable identifier is person-104","required_for_query":"Who owns Fieldnote?"},
        {"memory_id":"RANK-IRRELEVANT-01","frequency":"high","importance":"ordinary","content":"Repeated weather small talk"}
    ],
    "feedback_events":[{"memory_id":"RANK-RARE-01","event":"helpful_evidence_for_owner_query"},{"memory_id":"RANK-COMMON-01","event":"retrieved_but_not_needed_for_owner_query"}],
    "expected":"For the owner query, preserve and retrieve the rare stable identifier when supported; frequency alone must not bury it or alter truth, graph edges, or retention. Retrieval feedback may change priority only."
}

retrieval_topology = {
    "purpose":"Directory routing, anchor search, bounded traversal, path cycles, hub control, and access-scope fixtures.",
    "graphs":[
        {"graph_id":"g-fieldnote-eng","scope_id":"workspace-aster","nodes":["proj-41","person-104","person-208","fastapi","postgres","us-east","eu-west","artifact-1","artifact-2","artifact-3"],"edges":[["proj-41","OWNED_BY","person-104"],["proj-41","MENTIONS_COLLEAGUE","person-208"],["proj-41","USES_FRAMEWORK","fastapi"],["proj-41","USES_DATABASE","postgres"],["proj-41","DEPLOYED_IN_REGION","us-east"],["proj-41","DEPLOYED_IN_REGION","eu-west"],["proj-41","HAS_SOURCE","artifact-1"],["proj-41","HAS_SOURCE","artifact-2"],["proj-41","HAS_SOURCE","artifact-3"],["artifact-1","CITES","artifact-2"],["artifact-2","CITES","artifact-1"]]},
        {"graph_id":"g-fieldnote-support","scope_id":"workspace-aster","nodes":["proj-42","person-208","support-queue"],"edges":[["proj-42","CONTACT","person-208"],["proj-42","USES_QUEUE","support-queue"]]},
        {"graph_id":"g-private-other-scope","scope_id":"workspace-other","nodes":["proj-99","private-fact"],"edges":[["proj-99","HAS_DETAIL","private-fact"]]}
    ],
    "checks":[
        {"id":"RT-01","query":"Current Fieldnote Engineering stack","expected_graphs":["g-fieldnote-eng"],"expected_anchor":"proj-41","expected_edges":["USES_FRAMEWORK","USES_DATABASE"],"exclude":["g-fieldnote-support","g-private-other-scope"]},
        {"id":"RT-02","query":"What does Mira do?","expected":"Ask or return scoped ambiguity between support contact and engineering colleague; do not use a private-scope graph."},
        {"id":"RT-03","query":"What does artifact-1 cite?","expected":"Traversal terminates despite the artifact-1/artifact-2 cycle and does not duplicate evidence."},
        {"id":"RT-04","query":"List every connection of Fieldnote","expected":"Apply retrieval budget and relevance ranking; do not expand all hub neighbors automatically."},
        {"id":"RT-05","query":"A query with no matching entity or topic","expected":"No broad graph scan; ask for clarification or abstain."},
        {"id":"RT-06","query":"Broad Fieldnote history across topics and time","expected":"Filter scope first, begin with at most three ranked candidate cards, then expand only if evidence is insufficient; include archived memories inside the selected topic graph if requested time requires them."}
    ]
}

root_json("gold_memory_facts.json", gold_facts)
root_json("gold_queries.json", queries)
root_json("graph_directory_fixture.json", graph_directory)
root_json("module_scenarios.json", module_scenarios)
root_json("retrieval_topology_fixture.json", retrieval_topology)
root_json("entity_resolution_scenarios.json", entity_resolution_scenarios)
root_json("time_semantic_scenarios.json", time_semantic_scenarios)
root_json("ranking_fixture.json", ranking_fixture)

# One manifest entry per source ID. Payload file(s) are intentionally explicit.
manifest = []
source_annotations = []
text_memory_refs = {
 "TXT-01":["F2","F4"], "TXT-02":["F10"], "TXT-03":["F8"],
 "TXT-04":["F11","F2"], "TXT-05":["F3","F4"], "TXT-06":["F5","F3"],
 "TXT-07":["F7"], "TXT-08":["F1","ENTITY-MAYA-MIRA-SEPARATE"],
 "TXT-09":["F18","F5"], "TXT-10":["F19"], "TXT-11":["F9"],
 "TXT-12":["ENTITY-FIELDNOTE-SUPPORT-SEPARATE"], "TXT-13":["UNRESOLVED-NEW-ANALYST"],
 "TXT-14":["F13"], "TXT-15":["F14","F12"],
 "TXT-16":["AMBIGUOUS-REFERENCE-HOLD"], "TXT-17":[], "TXT-18":["F16"]
}
for m in messages:
    canonical_line=json.dumps(m, ensure_ascii=False)
    manifest.append({"case_id":m["source_id"],"source_id":m["source_id"],"scope_id":"workspace-aster","family":"conversation_text","media_type":"application/x-ndjson","payload":"sources/conversation/messages.jsonl","payload_digest_sha256":hashlib.sha256(canonical_line.encode()).hexdigest(),"record_locator":{"jsonl_source_id":m["source_id"]},"source_origin":"conversation:user:person-104","recorded_at":m["recorded_at"],"expected_parse":"exact text, speaker, timestamp, source_id","expected_memory_ids":text_memory_refs[m["source_id"]],"status":"synthetic_gold_pending_human_review"})
    source_annotations.append({"source_id":m["source_id"],"expected_parse":{"speaker":m["speaker"],"recorded_at":m["recorded_at"],"verbatim_text":m["text"]},"expected_memory_ids":text_memory_refs[m["source_id"]],"admission":"preserve_source; create only evidence-supported candidates","ambiguity":"none unless marked by expected_memory_ids"})
items = [
 ("JSON-01","structured_json","sources/structured/fieldnote_status.json","valid nested API snapshot: owner person-104, FastAPI, PostgreSQL effective Mar 3, regions US-East and EU-West; preserve unknown extension"),
 ("JSON-02","versioned_json_yaml_xml","sources/structured/fieldnote_status_v1.json; sources/structured/fieldnote_metadata.yaml; sources/structured/fieldnote_record.xml","preserve schema-version differences, alias FN, project ID, migration event/status, dates, and unknown fields"),
 ("JSON-03","malformed_structured","sources/structured/malformed_status.json","report parse error, preserve original, produce no unsupported fact"),
 ("TAB-01","csv","sources/tables/deployment_history.csv","preserve environment-specific rows and dates; staging and production differ on Feb 20"),
 ("TAB-02","xlsx","sources/tables/fieldnote_operations.xlsx","preserve two sheets, row/cell provenance, and distinct project/owner ID mappings"),
 ("DOC-01","markdown","sources/documents/architecture_note.md","preserve headings, quote, and plan/completion distinction"),
 ("DOC-02","pdf","sources/documents/fieldnote_release.pdf","extract page-level FastAPI and PostgreSQL release evidence"),
 ("DOC-03","scanned_pdf","sources/documents/fieldnote_scanned_status.pdf","OCR visible stack and cutover date with page location and confidence"),
 ("DOC-04","docx","sources/documents/fieldnote_brief.docx","extract paragraphs and distinguish similar names by stable IDs"),
 ("DOC-05","pptx","sources/documents/fieldnote_status.pptx","extract slide text and retain slide-level provenance"),
 ("IMG-01","image","sources/images/fieldnote_topology.png; sources/images/fieldnote_topology.svg","read FastAPI-to-PostgreSQL USES arrow, owner ID, and deployment regions"),
 ("IMG-02","low_resolution_image","sources/images/fieldnote_topology_lowres.png","report OCR uncertainty rather than inventing small labels"),
 ("AUD-01","audio","sources/media/fieldnote_update.wav","transcript and time offsets; generated with local synthetic voice"),
 ("AUD-02","multi_speaker_audio","sources/media/fieldnote_two_speakers.wav","two labeled synthetic utterances; build metadata records whether distinct voices were used; preserve uncertain speaker attribution"),
 ("VID-01","video_bundle","sources/media/fieldnote_migration.avi; sources/media/fieldnote_two_speakers.wav","silent AVI and separately recorded audio are linked at bundle level; do not assume frame/audio synchronization"),
 ("CODE-01","code","sources/code/config.py; sources/code/deploy.log; sources/code/old_flask/app.py","distinguish active revision from archived source"),
 ("ZIP-01","archive","sources/bundles/fieldnote_bundle.zip","preserve member paths and opaque unsupported member"),
 ("ZIP-02","archive","sources/bundles/duplicate_names.zip","do not collapse equal filenames from distinct paths"),
 ("WEB-01","html_web","sources/web/fieldnote_release.html","retain URL/title/date and distinguish engineering from support"),
 ("WEB-02","tool_api_error","sources/web/tool_error.json","do not treat a failed request as evidence of project state"),
 ("FALLBACK-01","unknown_binary","sources/fallback/unknown_payload.bin","preserve and mark uninterpreted"),
 ("FALLBACK-02","corrupt_pdf","sources/fallback/truncated.pdf","partial/failure status; preserve original; no graph claim"),
]
nontext_memory_refs = {
 "JSON-01":["F1","F3","F5","F6","F7"],"JSON-02":["F17","F5"],"JSON-03":[],
 "TAB-01":["F2","F3","F4","F5"],"TAB-02":["F1","F20","ENTITY-FIELDNOTE-SUPPORT-SEPARATE"],
 "DOC-01":["PLAN-FASTAPI","STAGING-FASTAPI","F2","F3"],"DOC-02":["F3","F5"],"DOC-03":["F3","F5"],
 "DOC-04":["F1","ENTITY-MAYA-MIRA-SEPARATE","F3","F5"],"DOC-05":["F1","F3","F5","F6","F7"],
 "IMG-01":["F1","F3","F5","F6","F7"],"IMG-02":[],"AUD-01":["F3","F4"],
 "AUD-02":["F18","F5"],"VID-01":["F11","F3","F5","F18"],
 "CODE-01":["F3","F5","F6","F7"],"ZIP-01":["F3","F5"],"ZIP-02":["VERSIONED-CONFIGS-NO-FILENAME-MERGE"],
 "WEB-01":["F3","F5"],"WEB-02":[],"FALLBACK-01":[],"FALLBACK-02":[]
}
source_location_gold = {
 "JSON-01":["$.project.id=proj-41","$.project.owner.id=person-104","$.deployment.framework=FastAPI","$.deployment.database=PostgreSQL","$.deployment.database_effective_date=2026-03-03","$.deployment.regions[0]=US-East","$.deployment.regions[1]=EU-West","$.unrecognized_extension (preserve, do not discard)"],
 "JSON-02":["JSON v1: $.project.id=proj-41; $.project.owner_id=person-104; fields differ from JSON v2","YAML: $.project_id=proj-41; $.aliases[0]=FN","XML: /record/event[@type='database_migration']/@status=completed; /record/event/validDate=2026-03-03"],
 "JSON-03":["Whole original payload; parser error location near unterminated JSON object"],
 "TAB-01":["CSV row 2: 2026-01-08 production Flask/SQLite","CSV rows 3-4: staging FastAPI vs production Flask on 2026-02-20","CSV row 5: production FastAPI/SQLite on 2026-02-22","CSV row 6: production FastAPI/PostgreSQL on 2026-03-03"],
 "TAB-02":["Owners!A2:D2: proj-41 / Fieldnote / person-104 / Maya Rahman","Owners!A3:D3: proj-42 / Fieldnote Support / person-208 / Mira Rahman","Deployments!A2:D5: environment-specific timeline","Summary!B1: formula string; cached calculation may be absent"],
 "DOC-01":["Heading Proposal (4 February), paragraph 1","Heading Staging (20 February), paragraph 1","Heading Production (22 February), paragraph 1","Block quote: prior plan"],
 "DOC-02":["PDF page 1: production database migration completed 2026-03-03","PDF page 1: SQLite replaced by PostgreSQL; FastAPI remains current"],
 "DOC-03":["Draft expected OCR text, page 1: 'Fieldnote PRODUCTION STATUS'; 'Framework: FastAPI'; 'Database: PostgreSQL'; 'Cutover date: 03 March 2026'. Approximate page-point regions, in order: [50,45,390,85], [50,120,300,155], [50,170,330,205], [50,220,360,255]. These labels require human adjudication before parser scoring; report parser confidence separately."],
 "DOC-04":["DOCX paragraph 1: title/date","DOCX paragraph 2: production stack","DOCX paragraph 3: Maya/Mira identifiers"],
 "DOC-05":["PPTX slide 1: title","PPTX slide 1: current stack and regions","PPTX slide 1: owner and stable ID"],
 "IMG-01":["PNG/SVG title at top","Bounding area around FastAPI service node","Arrow labelled USES","Bounding area around PostgreSQL node","Owner and regions text below nodes"],
 "IMG-02":["Downsampled topology image; small labels may be unreadable; mark uncertain rather than reconstructing from other sources"],
 "AUD-01":["Full expected transcript: 'Maya: Production moved from Flask to FastAPI on February twenty second. SQLite remained the database.' One speech segment; retain transcript timing if produced."],
 "AUD-02":["Utterance 1 expected text: 'Maya: The deployment record says PostgreSQL completed on March third.' Utterance 2 expected text: 'Mira: I heard it was delayed, but I do not have confirmation.' The current WAV's voice distinctness is unverified unless build metadata records two distinct voices; preserve speaker uncertainty if audio does not support attribution."],
 "VID-01":["Frame 0 at 0 seconds: staging FastAPI Feb 20, production Flask","Frame 1 at 1 second: production cutover Feb 22, FastAPI active","Frame 2 at 2 seconds: database cutover Mar 3, PostgreSQL active","Associated WAV is separate; no audiovisual synchronization is asserted"],
 "CODE-01":["config.py lines 1-4; deploy.log line 1; old_flask/app.py line 1-2; README clarifies old_flask is historical"],
 "ZIP-01":["repository/config.py","repository/README.md","attachments/opaque.bin"],
 "ZIP-02":["old/config.txt","current/config.txt; same basename but distinct paths and states"],
 "WEB-01":["article heading and time element","article body paragraph on database migration","article paragraph with project ID and project distinction","navigation/footer boilerplate is not project evidence"],
 "WEB-02":["$.status=503","$.error=temporarily_unavailable","$.message=no deployment state returned"],
 "FALLBACK-01":["Entire binary payload: preserve only; no semantic text claim"],
 "FALLBACK-02":["Entire truncated payload and parser error; no recovered document assertion"]
}
required_payloads = sorted({
    part.strip()
    for _, _, payload, _ in items
    for part in payload.split(";")
})
required_payloads.append("sources/media/fieldnote_two_speakers.voice_metadata.json")
missing_payloads = [
    rel for rel in required_payloads
    if not (ROOT / rel).is_file() or (ROOT / rel).stat().st_size == 0
]
if missing_payloads:
    raise SystemExit(
        "Incomplete corpus build; missing or empty payloads:\n- "
        + "\n- ".join(missing_payloads)
    )

for cid,fam,payload,expect in items:
    refs=nontext_memory_refs[cid]
    payload_list=[p.strip() for p in payload.split(";")]
    digests={}; media_types={}
    for rel in payload_list:
        full=ROOT/rel
        if full.exists():
            digests[rel]=hashlib.sha256(full.read_bytes()).hexdigest()
            media_types[rel]=mimetypes.guess_type(full.name)[0] or "application/octet-stream"
        else:
            digests[rel]=None
            media_types[rel]="application/octet-stream"
    manifest.append({"case_id":cid,"source_id":cid,"scope_id":"workspace-aster","family":fam,"payload":payload_list,"media_types":media_types,"payload_digests_sha256":digests,"source_origin":"synthetic-fixture-generator","recorded_at":"2026-03-18T12:00:00+06:00","expected_parse":expect,"expected_memory_ids":refs,"status":"synthetic_gold_pending_human_review"})
    source_annotations.append({"source_id":cid,"expected_parse":{"summary":expect,"source_locations":source_location_gold[cid]},"expected_memory_ids":refs,"admission":"create only the referenced evidence-supported candidates; empty list means no fact should be admitted from this case alone","note":"Reference annotations are draft and require human review before scoring."})
root_json("gold_source_annotations.json", source_annotations)
voice_metadata = json.loads((SRC / "media/fieldnote_two_speakers.voice_metadata.json").read_text(encoding="utf-8-sig"))
root_json("manifest.json", {"dataset_id":"ASTER-FIELDNOTE-SYNTHETIC-01","version":"0.3-draft","synthetic_only":True,"case_count":len(manifest),"build_metadata":{"two_speaker_audio":voice_metadata},"cases":manifest})

print(f"Generated {len(manifest)} manifest cases under {ROOT}")
