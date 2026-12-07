import contextlib
import json
import unittest
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from archive.access import eligible
from archive.consent import receive_event
from archive.desktop import desktop_import
from archive.import_job import enqueue, process_job
from archive.documents import extract, index_documents
from archive.daily import process_one, reindex_one
from archive.lifecycle import apply
from archive.web import app
from test_archive import ArchiveFixture


class Desktop(ArchiveFixture, unittest.TestCase):
    def test_background_upload(self):
        self.db.execute("INSERT INTO member VALUES(7,true)")
        payload=json.dumps({"id":7,"type":"private_group","messages":[
            {"id":n,"type":"message","date_unixtime":"123","text":"fixture","from_id":"user90"}
            for n in range(1,1001)]}).encode()
        with (app.test_client() as client,
              patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.import_job.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch("archive.views.enqueue",lambda *args:enqueue(*args,root=self.root))):
            with client.session_transaction() as session:
                session.update(uid=7,csrf="fixture")
            def post(action):
                return client.post("/admin",data={"csrf":"fixture","action":action,"confirmed":"yes",
                    "archive":(BytesIO(payload),"result.json")})
            self.assertEqual(post("desktop_preview").json["selected"],1000)
            self.assertEqual(post("desktop_import").location,"/admin/data#desktop-job")
            self.assertIsNone(self.db.execute("SELECT 1 FROM message").fetchone())
            self.assertEqual(post("desktop_preview").status_code,200)
            self.assertEqual(post("desktop_import").status_code,409)
            process_job(self.root)
            self.assertEqual(self.db.execute("SELECT count(*) n FROM message").fetchone()["n"],1000)
            self.assertIn("추가 1000건",client.get("/admin/data").get_data(as_text=True))
            self.assertFalse(list(self.root.glob("desktop-*")))

    def test_background_failure(self):
        self.db.execute("INSERT INTO member VALUES(7,true)")
        enqueue(self.db,BytesIO(b"invalid"),None,None,False,7,1000,root=self.root)
        with patch("archive.import_job.connect",lambda:contextlib.nullcontext(self.db)):
            process_job(self.root)
        self.assertTrue(self.db.execute("SELECT error FROM desktop_import_job").fetchone()["error"])
        self.assertIsNone(self.db.execute("SELECT 1 FROM message").fetchone())
        self.assertFalse(list(self.root.glob("desktop-*")))

    def test_supergroup_signed_history(self):
        chat = -1000000000007
        self.db.execute("UPDATE connection SET chat=%s",(chat,))
        record = {"id":7,"type":"private_supergroup","messages":[
            {"id":rid,"from_id":"user90","date_unixtime":"123","type":"message","text":str(rid)}
            for rid in (-1,1,0)]}
        def run(save):
            return desktop_import(self.db,BytesIO(json.dumps(record).encode()),None,None,False,save=save,root=self.root)
        preview = run(False)
        self.assertEqual((preview["selected"],preview["unsupported"]),(2,1))
        self.assertEqual(run(True)["added"],2)
        legacy = self.db.execute("SELECT id FROM message WHERE body='-1'").fetchone()["id"]
        self.assertNotEqual(legacy,1<<20)
        apply(self.db,chat,legacy,124,deleted=True)
        self.assertEqual(run(True)["duplicate"],2)
        self.assertEqual(self.db.execute("SELECT id FROM message WHERE NOT deleted").fetchall(),[{"id":1<<20}])

    def test_pdf_and_office_text(self):
        pdf = BytesIO(b"")
        pdf.write(b"%PDF-1.4\n")
        body = b"BT /F1 12 Tf 20 30 Td (archive fixture) Tj ET"
        objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
                   b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
                   b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
                   b"<</Length "+str(len(body)).encode()+b">>\nstream\n"+body+b"\nendstream"]
        offsets=[]
        for i,obj in enumerate(objects,1):
            offsets.append(pdf.tell())
            pdf.write(f"{i} 0 obj\n".encode()+obj+b"\nendobj\n")
        xref=pdf.tell()
        pdf.write(b"xref\n0 6\n0000000000 65535 f \n")
        for offset in offsets:
            pdf.write(f"{offset:010d} 00000 n \n".encode())
        pdf.write(f"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF".encode())
        path=self.root/"fixture.blob"
        path.write_bytes(pdf.getvalue())
        self.assertIn("archive fixture",extract(path,".pdf"))
        for suffix,part in ((".xlsx","xl/sharedStrings.xml"),(".pptx","ppt/slides/slide1.xml")):
            with ZipFile(path,"w") as z:
                z.writestr(part,"<root><t>회의 결과</t></root>")
            self.assertIn("회의 결과",extract(path,suffix))
    def test_preview_import_search_and_deletion(self):
        record = {"id":7,"type":"private_group","name":"시험","messages":[
            {"id":3,"from_id":"user90","date_unixtime":"123","type":"message","text":["원",{"text":"문"}],
             "file":"files/agenda.docx"},
            {"id":4,"from_id":"user90","date_unixtime":"124","type":"message","text":"","photo":"missing.jpg"}]}
        payload, document = BytesIO(),BytesIO()
        with ZipFile(document,"w") as z:
            z.writestr("word/document.xml","<document><t>합성검색어</t></document>")
        with ZipFile(payload,"w") as z:
            z.writestr("bundle/result.json",json.dumps({"chats":{"list":[record,{**record,"id":8}]}}))
            z.writestr("bundle/files/agenda.docx",document.getvalue())
        self.db.execute("INSERT INTO member VALUES(7,true)")
        with (app.test_client() as client,
              patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch("archive.views.desktop_import",lambda *a,**k:desktop_import(*a,**k,root=self.root))):
            with client.session_transaction() as session:
                session.update(uid=7,csrf="fixture")
            def post(action,**extra):
                return client.post("/admin",data={"csrf":"fixture","action":action,"attachments":"yes",
                    "archive":(BytesIO(payload.getvalue()),"archive.zip"),**extra})
            self.assertEqual(post("desktop_import",confirmed="yes").status_code,400)
            self.assertEqual(post("desktop_preview").json["selected"],2)
            self.assertEqual(post("desktop_import").status_code,400)
            self.assertEqual(post("desktop_import",confirmed="yes").status_code,302)
            self.assertIsNone(eligible(self.db,90))
            self.assertIsNone(self.db.execute("SELECT 1 FROM ai_source").fetchone())
            first = self.db.execute("SELECT id FROM message WHERE body='원문'").fetchone()["id"]
            index_documents(self.db,self.root)
            for url in ("/library","/timeline"):
                self.assertIn(f"/source/{first}",client.get(url,query_string={"q":"합성검색어"}).get_data(as_text=True))
            apply(self.db,-7,first,1,deleted=True)
            result = desktop_import(self.db,BytesIO(payload.getvalue()),None,None,True,save=True,root=self.root)
            self.assertEqual((result["added"],result["missing"],result["duplicate"]),(0,1,2))
            self.assertNotIn(f"/source/{first}",client.get("/library?q=합성검색어").get_data(as_text=True))

    def test_contact_visibility_and_command_help(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,42,1,to_timestamp(1))")
        self.db.execute("INSERT INTO collection_consent VALUES(-7,42,0)")
        msg = {"chat_id":-7,"id":5,"date":10,"sender_id":{"user_id":42},
               "content":{"@type":"messageContact","contact":{"first_name":"시험","phone_number":"01012345678"}}}
        replies=[]
        def send(method,**params):
            replies.append((method,params))
        receive_event(self.db,{"@type":"updateNewMessage","message":msg},-7,send)
        self.assertIn("01012345678",str(self.db.execute("SELECT metadata FROM message").fetchone()))
        self.assertNotIn("01012345678",str(self.db.execute("SELECT * FROM ai_source").fetchone()))
        msg.update(id=6,content={"@type":"messageText","text":{"text":"/help"}})
        receive_event(self.db,{"@type":"updateNewMessage","message":msg},-7,send)
        self.assertIn("/ask",str(replies))

    def test_tags_and_model_change(self):
        db=self.db
        db.execute("INSERT INTO service_consent VALUES(-7,42,1,to_timestamp(1))")
        db.execute("UPDATE analysis_control SET ready=true")
        db.execute("INSERT INTO ai_policy VALUES('embedding','old','fixture',1,0.01)")
        apply(db,-7,1,1,author=42,sent_at="2026-01-01",body="합성 일정")
        def invoke(role,data):
            if role=="embedding":
                model=db.execute("SELECT model FROM ai_policy WHERE role='embedding'").fetchone()["model"]
                return model,{"data":[{"embedding":[0.2,0.8]}]}
            return "fixture",{"choices":[{"message":{"content":json.dumps({
                "summary":"요약","new_topic":"일정","tags":["회의","일정","회의"]})}}]}
        self.assertTrue(process_one(db,invoke))
        self.assertEqual(db.execute("SELECT tags FROM topic").fetchone()["tags"],["회의","일정"])
        db.execute("UPDATE ai_policy SET model='new' WHERE role='embedding'")
        self.assertIsNotNone(db.execute("SELECT 1 FROM outdated_embedding").fetchone())
        db.execute("UPDATE classification SET reindex_requested=true,manual=true")
        self.assertTrue(reindex_one(db,invoke))
        self.assertFalse(reindex_one(db,invoke))
        self.assertEqual(db.execute("SELECT model,manual,summary FROM classification").fetchone(),
                         {"model":"new","manual":True,"summary":"요약"})
