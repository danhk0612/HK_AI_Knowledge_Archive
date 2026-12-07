import json
import unittest
from contextlib import nullcontext
from io import BytesIO
from unittest.mock import patch

from psycopg.types.json import Jsonb

from test_archive import ArchiveFixture
from archive.ai import call, PrivacyBlocked
from archive.desktop import stage_protected_export
from archive.lifecycle import apply
from archive.commands import list_preview
from archive.privacy import Filter, preset, Excluded, read_policy
from archive.web import app


class Privacy(ArchiveFixture, unittest.TestCase):
    def test_model_status_on_settings_and_badge(self):
        self.db.execute("INSERT INTO member VALUES(2,true)")
        cfg=preset("strong")
        cfg["engine"]="local"
        for key in cfg["rules"]:
            cfg["rules"][key].update(store="keep",ai="keep")
        with (app.test_client() as browser, patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch("archive.local_pii.installed") as installed):
            with browser.session_transaction() as session:
                session.update(uid=2)
            for available,action,label in [(True,"keep","설치됨 · 모델 지원 유형 모두 허용 (모델 미사용)"),
                                           (True,"mask","설치됨 · AI 분석 시 사용"),(False,"mask","미설치")]:
                cfg["rules"]["email"]["ai"]=action
                self.db.execute("UPDATE installation SET privacy_policy=%s",(Jsonb(cfg),))
                installed.return_value=available
                html=browser.get("/admin/privacy").get_data(as_text=True)
                self.assertIn(f'aria-label="민감정보 AI · {label}"',html)
                self.assertIn(f"저장된 설정의 로컬 모델 상태 · {label}",html)

    def test_types_and_overlap(self):
        cfg=preset("strong")
        filt=Filter(cfg,"ai")
        cases={"phone":"010-1234-5678","email":"test@example.org","rrn":"001231-3123456",
               "token":"ghp_"+"a"*32,"serial":"Serial: DEMO-123","password":"비번 1234",
               "license":"등록키: DEMO-777","person":"담당자: 홍길동","address":"주소: 가상로 1"}
        for kind,sample in cases.items():
            with self.subTest(kind=kind):
                self.assertNotEqual(filt.text(sample),sample)
        self.assertNotIn("two words",filt.text('password="two words"'))
        self.assertEqual(filt.text("담당자: 홍길동"),filt.text("담당자: 홍길동"))
        cfg["custom"]=[dict(label="제품",pattern="TEST-####",enabled=True,store="remove",ai="block")]
        self.assertEqual(Filter(cfg,"store").text("등록키: TEST-1234"),"등록키: ")
        with self.assertRaises(Excluded):
            Filter(cfg,"ai").text("등록키: TEST-1234")
        cfg["rules"]["email"]["enabled"]=False
        self.assertEqual(Filter(cfg,"ai").text(cases["email"]),cases["email"])

    def policy(self,level):
        policy=preset(level)
        self.db.execute("UPDATE installation SET privacy_policy=%s",(Jsonb(policy),))
        return policy

    def test_optional_model_respects_type_and_stage(self):
        cfg=preset("strong")
        cfg["engine"]="local"
        for row in cfg["rules"].values():
            row["store"]="keep"
        cfg["rules"]["address"]["enabled"]=False
        with patch("archive.local_pii.spans",return_value=[("person",0,3),("address",4,7)]) as detect:
            self.assertEqual(Filter(cfg,"store").text("홍길동 가상로"),"홍길동 가상로")
            detect.assert_not_called()
            self.assertEqual(Filter(cfg,"ai").text("홍길동 가상로"),"[사람 1] 가상로")
            cfg["level"]="off"
            self.assertEqual(Filter(cfg,"ai").text("홍길동 가상로"),"홍길동 가상로")
            detect.assert_called_once()

    def test_double_check_and_shared_secret_policy(self):
        cfg=preset("strong")
        text="비번은 Qv9!mA42"
        with patch("archive.local_pii.spans",return_value=[("secret",5,len(text))]) as detect:
            self.assertEqual(Filter(cfg,"ai").text(text),text)
            detect.assert_not_called()
            cfg["engine"]="local"
            cfg["rules"]["password"]["ai"]="replace"
            cfg["rules"]["token"]["ai"]="block"
            self.assertEqual(Filter(cfg,"ai").text(text),"비번은 [비밀번호]")
            cfg["rules"]["password"]["enabled"]=False
            self.assertEqual(Filter(cfg,"ai").text(text),text)
            detect.return_value=[("secret",0,8)]
            with self.assertRaises(Excluded):
                Filter(cfg,"ai").text("X12ab345")
            cfg["rules"]["token"]["ai"]="mask"
            detect.return_value=[("secret",5,13)]
            self.assertEqual(Filter(cfg,"ai").text("연동키는 X12ab345"),"연동키는 ••••45")
            for kind in ("email","phone","rrn"):
                cfg["rules"][kind]["ai"]="remove"
                detect.return_value=[(kind,0,3)]
                self.assertEqual(Filter(cfg,"ai").text("가상값 test@example.org")," ")

    def test_settings_and_preview(self):
        self.db.execute("INSERT INTO member VALUES(2,true),(3,false)")
        with (app.test_client() as browser,patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True)):
            with browser.session_transaction() as cookie:
                cookie.update(uid=3,csrf="test")
            self.assertEqual(browser.get("/admin/privacy").status_code,403)
            with browser.session_transaction() as cookie:
                cookie.update(uid=2)
            data=dict(csrf="test",action="preview",level="standard",sample="PROD-ABCD-4321",
                custom_row="custom_1",custom_1_label="상품 등록",custom_1_pattern="PROD-@@@@-####",
                custom_1_enabled="on",custom_1_store="keep",custom_1_ai="replace")
            response=browser.post("/admin/privacy",data=data)
            self.assertEqual(response.status_code,200)
            self.assertIn("[상품 등록]",response.get_data(as_text=True))
            self.assertTrue(response.cache_control.no_store)
            inline=browser.post("/admin/privacy",data=data,headers={"Accept":"application/json"})
            self.assertEqual(inline.json["results"],[[data["sample"],[]],["[상품 등록]",["상품 등록"]]])
            self.assertTrue(inline.cache_control.no_store)
            self.assertEqual(read_policy(self.db)["level"],"off")
            self.assertEqual(browser.post("/admin/privacy",data={**data,"action":"save"}).status_code,302)
            self.assertNotIn(data["sample"],str(read_policy(self.db)))
            self.assertEqual(Filter(read_policy(self.db),"store").text(data["sample"]),data["sample"])
            self.assertEqual(Filter(read_policy(self.db),"ai").text(data["sample"]),"[상품 등록]")

    def test_collection_blocks_edits_and_uninspected_files(self):
        self.policy("strong")
        secret="sk-"+"x"*24
        apply(self.db,-7,1,1,author=2,body=f"결정 금요일 {secret}",
              metadata={"contact":{"first_name":"홍길동","phone_number":"010-1234-5678"}},
              files=[("sample.pdf",BytesIO(b"private"))],root=self.root)
        row=self.db.execute("SELECT body,metadata FROM message WHERE id=1").fetchone()
        self.assertNotIn(secret,row["body"])
        self.assertIn("금요일",row["body"])
        self.assertNotIn("홍길동",str(row["metadata"]))
        self.assertFalse(list(self.root.glob("*.blob")))
        self.assertFalse(apply(self.db,-7,1,2,author=2,body="-----BEGIN PRIVATE KEY-----\nfixture"))
        self.assertTrue(self.db.execute("SELECT deleted FROM message WHERE id=1").fetchone()["deleted"])

    def test_staged_import_has_no_original_secret(self):
        cfg=self.policy("strong")
        raw={"id":7,"type":"private_group","messages":[{"id":8,"type":"message","from_id":"user2",
             "text":["비번 ","1234"],"text_entities":[{"text":"비번 1234"}],"date_unixtime":"1"}]}
        output=BytesIO()
        stage_protected_export(self.db,BytesIO(json.dumps(raw).encode()),output,cfg)
        self.assertNotIn(b"1234",output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["messages"][0]["id"],8)

    def test_gateway_payload_and_auth_header(self):
        cfg=self.policy("custom")
        cfg["rules"]["token"].update(enabled=True,store="keep",ai="remove")
        cfg["rules"]["private_key"].update(enabled=True,store="keep",ai="block")
        self.db.execute("UPDATE installation SET privacy_policy=%s",(Jsonb(cfg),))
        self.db.execute("INSERT INTO ai_policy(role,model,provider,gateway) VALUES('summary','fixture','OpenAI','openai'),('embedding','fixture','OpenAI','openai')")
        secret="sk-"+"a"*24
        apply(self.db,-7,1,1,author=2,body=secret)
        self.assertEqual(self.db.execute("SELECT body FROM message WHERE id=1").fetchone()["body"],secret)
        self.assertIn(secret,list_preview(self.db,-7,term=secret))
        with (patch("archive.ai.connect",lambda:nullcontext(self.db)),
              patch.dict("os.environ",{"ENABLE_OPENAI":"1","OPENAI_API_KEY":"transport-fixture"}),
              patch("archive.ai.requests.post") as post):
            post.return_value.json.return_value={"choices":[{}],"data":[{}]}
            call("embedding",{"input":"검색 "+secret})
            self.assertEqual(post.call_args.kwargs["json"]["input"],"검색 ")
            sources=[{"text":"-----BEGIN PRIVATE KEY-----\nfixture"},{"text":"배포 "+secret}]
            call("summary",{"messages":[{"role":"user","content":json.dumps({"sources":sources})}]})
            sent=post.call_args.kwargs
            self.assertEqual(sent["headers"]["Authorization"],"Bearer transport-fixture")
            self.assertEqual(json.loads(sent["json"]["messages"][0]["content"])["sources"],[{"text":"배포 "}])
            with self.assertRaises(PrivacyBlocked):
                call("summary",{"messages":[{"role":"user","content":[{"type":"image_url"}]}]})
            self.assertEqual(post.call_count,2)
