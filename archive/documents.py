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
    if suffix == ".pdf":
        from pypdf import PdfReader
        chunks = (page.extract_text() or "" for page in PdfReader(path).pages)
        for chunk in chunks:
            parts.append(chunk[:LIMIT-size])
            size += len(chunk)+1
            if size >= LIMIT:
                break
    elif suffix in PARTS:
        with ZipFile(path) as archive:
            for member in archive.infolist():
                if not re.fullmatch(PARTS[suffix],member.filename) or member.file_size > 16*1024**2:
                    continue
                with archive.open(member) as stream:
                    for _, node in ElementTree.iterparse(stream,events=("end",)):
                        if node.tag.rsplit("}",1)[-1] in ("t","v") and node.text:
                            parts.append(node.text[:LIMIT-size])
                            size += len(node.text)+1
                        node.clear()
                        if size >= LIMIT:
                            break
                if size >= LIMIT:
                    break
    return " ".join(parts)[:LIMIT].replace("\x00","")


def index_documents(db, root=FILES):
    rows = db.execute("""SELECT object_key,filename FROM attachment WHERE search_text IS NULL
        ORDER BY object_key LIMIT 25 FOR UPDATE SKIP LOCKED""").fetchall()
    for row in rows:
        suffix = Path(row["filename"]).suffix.lower()
        text = ""
        if suffix in PARTS or suffix == ".pdf":
            try:
                result = subprocess.run([sys.executable,"-m","archive.documents",str(root/f"{row['object_key']}.blob"),suffix],
                                        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=18)
                if result.returncode == 0:
                    text = result.stdout.decode("utf8")
            except subprocess.TimeoutExpired:
                pass
        db.execute("UPDATE attachment SET search_text=%s WHERE object_key=%s",(text,row["object_key"]))


if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_AS,(384*1024**2,384*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU,(12,12))
    sys.stdout.buffer.write(extract(Path(sys.argv[1]),sys.argv[2]).encode("utf8"))
