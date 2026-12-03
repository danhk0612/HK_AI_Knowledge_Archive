"""Bounded local extraction. Run parsers in a separately limited process."""
import re
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from archive.lifecycle import FILES

PARTS = {
    ".docx": r"word/(document|header\d+|footer\d+)\.xml",
    ".pptx": r"ppt/slides/slide\d+\.xml",
    ".xlsx": r"xl/(sharedStrings|worksheets/sheet\d+)\.xml",
}
LIMIT = 120000


def extract(path, suffix):
    parts = []
    size = 0
    skipped = False
    if suffix in (".txt",".md",".csv",".tsv",".json"):
        with path.open("rb") as source:
            data = source.read(32001)
            text = data[:32000].decode("utf8",errors="replace").replace("\x00","")
            return text + ("\n[추출 한도 도달]" if len(data)>32000 else "")
    if suffix == ".pdf":
        from pypdf import PdfReader
        chunks = (page.extract_text() or "" for page in PdfReader(path).pages)
        for page,chunk in enumerate(chunks,1):
            chunk = f"\n[PDF {page}쪽]\n" + chunk if chunk.strip() else ""
            parts.append(chunk[:LIMIT-size])
            size += len(chunk)+1
            if size >= LIMIT:
                break
    elif suffix in PARTS:
        with ZipFile(path) as archive:
            for member in archive.infolist():
                if not re.fullmatch(PARTS[suffix],member.filename):
                    continue
                if member.file_size > 16*1024**2:
                    skipped = True
                    continue
                number = re.search(r"(sheet|slide)([0-9]+)\.xml$",member.filename)
                if number:
                    label = "시트" if number[1]=="sheet" else "슬라이드"
                    marker = f"\n[{label} {number[2]}]\n"
                    parts.append(marker)
                    size += len(marker)+1
                with archive.open(member) as stream:
                    for _, node in ElementTree.iterparse(stream,events=("end",)):
                        tag = node.tag.rsplit("}",1)[-1]
                        if tag=="pStyle" and any(v.startswith(("Heading","Title","제목")) for v in node.attrib.values()):
                            parts.append("\n[제목] ")
                            size += 6
                        if tag in ("t","v") and node.text:
                            parts.append(node.text[:LIMIT-size])
                            size += len(node.text)+1
                        if tag in ("p","row"):
                            parts.append("\n")
                            size += 2
                        node.clear()
                        if size >= LIMIT:
                            break
                if size >= LIMIT:
                    break
    text = " ".join(parts).replace("\x00","").strip()
    if size>=LIMIT or skipped:
        return text[:LIMIT-12]+"\n[추출 한도 도달]"
    return text[:LIMIT]


def index_documents(db, root=FILES):
    rows = db.execute("""SELECT object_key,filename FROM attachment WHERE search_text IS NULL OR refresh_text
        ORDER BY object_key LIMIT 25 FOR UPDATE SKIP LOCKED""").fetchall()
    for row in rows:
        suffix = Path(row["filename"]).suffix.lower()
        text = None
        if suffix in PARTS or suffix in (".pdf",".txt",".md",".csv",".tsv",".json"):
            try:
                result = subprocess.run([sys.executable,"-m","archive.documents",str(root/f"{row['object_key']}.blob"),suffix],
                                        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=18)
                if result.returncode == 0:
                    text = result.stdout.decode("utf8")
            except subprocess.TimeoutExpired:
                pass
        db.execute("UPDATE attachment SET search_text=coalesce(%s,search_text,''),refresh_text=false WHERE object_key=%s",(text,row["object_key"]))


if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_AS,(384*1024**2,384*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU,(12,12))
    sys.stdout.buffer.write(extract(Path(sys.argv[1]),sys.argv[2]).encode("utf8"))
