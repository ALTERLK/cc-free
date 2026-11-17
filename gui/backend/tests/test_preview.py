"""G10+: file previews (preview.py): the conversions, which files may be served, the files a turn made, the API."""
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import docfixtures  # noqa: E402
from support import ServerEnv, is_, until  # noqa: E402
from ccgui import preview  # noqa: E402
from ccgui.preview import PreviewError  # noqa: E402


class Convert(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="pv-"))      # macOS: the temp folder is behind a link
        docfixtures.all_in(self.d)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def build(self, name):
        return preview.build(os.path.join(self.d, name), self.d)

    def test_word(self):
        r = self.build("report.docx")
        self.assertEqual((r["kind"], r["label"], r["path"]), ("docx", "Word 文档", "report.docx"))
        h = r["html"]
        for want in ('<h1 class="pv-title">季度报告</h1>', "<h2>一、概况</h2>", "<b>加粗</b>", "color:#C00000", "<ul><li>要点一</li><li>要点二</li></ul>",
                     '<table class="pv-table">', "<td><p>1,200</p></td>", '<img class="pv-img" alt="" src="data:image/png;base64,',
                     '<hr class="pv-pb">'):
            self.assertIn(want, h)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", h, "the document's text is always escaped")
        self.assertNotIn("<script", h)

    def test_a_document_with_entity_declarations_is_refused(self):
        docfixtures.docx(os.path.join(self.d, "evil.docx"), evil=True)
        with self.assertRaises(PreviewError) as cm:
            self.build("evil.docx")
        self.assertEqual(cm.exception.code, "bad_doc")
        with open(os.path.join(self.d, "fake.docx"), "w") as f:
            f.write("not a zip")
        with self.assertRaises(PreviewError) as cm:
            self.build("fake.docx")
        self.assertEqual(cm.exception.status, 422)

    def test_excel_powerpoint_csv_markdown(self):
        x = self.build("data.xlsx")["sheets"]
        self.assertEqual([s["name"] for s in x], ["汇总", "明细"])
        self.assertEqual(x[0]["rows"], [["城市", "人数", "", ""], ["北京", "2189", "", "TRUE"], ["上海", "0.3", "", ""]])
        self.assertEqual(x[1]["rows"], [])
        sl = self.build("deck.pptx")["slides"]
        self.assertEqual([(s["title"], s["lines"]) for s in sl], [("开场", ["第一点", "第二点"]), ("结论", ["谢谢"])])
        self.assertEqual(len(sl[0]["images"]), 1)
        self.assertEqual(self.build("table.csv")["rows"], [["名字", "分数"], ["甲", "90"], ["乙", "85"]])
        self.assertIn("# 笔记", self.build("notes.md")["text"])
        for n in ("paper.pdf", "chart.png", "page.html"):
            self.assertTrue(self.build(n)["raw"], n)
        with open(os.path.join(self.d, "tool.exe"), "wb") as f:
            f.write(b"MZ")
        with self.assertRaises(PreviewError) as cm:
            self.build("tool.exe")
        self.assertEqual(cm.exception.status, 415)
        self.assertFalse(preview.info(os.path.join(self.d, "tool.exe"))["openable"], "never started by 用默认程序打开")

    def test_which_files_may_be_served(self):
        other = os.path.realpath(tempfile.mkdtemp(prefix="pv-out-"))
        self.addCleanup(shutil.rmtree, other, True)
        with open(os.path.join(other, "x.pdf"), "w") as f:
            f.write("x")
        with open(os.path.join(self.d, "endpoint.env"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(self.d, "sub"))
        self.assertEqual(preview.resolve([self.d], "report.docx"), os.path.join(os.path.realpath(self.d), "report.docx"))
        self.assertEqual(preview.resolve([self.d], os.path.join(self.d, "paper.pdf")), os.path.join(self.d, "paper.pdf"))
        self.assertEqual(preview.resolve([self.d, other], os.path.join(other, "x.pdf")), os.path.join(other, "x.pdf"), "a granted folder")
        for bad, code in ((os.path.join(other, "x.pdf"), "outside"), ("../" + os.path.basename(other) + "/x.pdf", "outside"),
                          ("endpoint.env", "secret"), ("nope.pdf", "missing"), ("sub", "not_file"), ("", "bad_path"), ("a\x00b", "bad_path")):
            with self.assertRaises(PreviewError, msg=bad) as cm:
                preview.resolve([self.d], bad)
            self.assertEqual(cm.exception.code, code, bad)

    def test_the_files_a_turn_made(self):
        t0 = time.time()
        old = t0 - 3600
        for n in os.listdir(self.d):
            os.utime(os.path.join(self.d, n), (old, old))
        os.makedirs(os.path.join(self.d, "out"))
        os.makedirs(os.path.join(self.d, "node_modules"))
        docfixtures.pdf(os.path.join(self.d, "out", "new.pdf"))
        docfixtures.pdf(os.path.join(self.d, "node_modules", "skip.pdf"))
        with open(os.path.join(self.d, "main.py"), "w") as f:
            f.write("x = 1")                                   # code: the 改动 panel shows it, not a card
        os.utime(os.path.join(self.d, "report.docx"), (t0 + 1, t0 + 1))
        got = preview.recent(self.d, t0 - 1)
        self.assertEqual([g["path"] for g in got], ["report.docx", "out/new.pdf"], "newest first; no code, no node_modules")
        self.assertEqual(len(preview.recent(self.d, 0, limit=3)), 3)


class Api(unittest.TestCase):
    def setUp(self):
        self.env = ServerEnv()
        self.api = self.env.api
        self.cwd = os.path.join(self.env.root, "work", "pv")
        docfixtures.all_in(self.cwd)
        old = time.time() - 3600                                # made long before any turn here
        for n in os.listdir(self.cwd):
            os.utime(os.path.join(self.cwd, n), (old, old))

    def tearDown(self):
        self.env.close()

    def create(self):
        st, js = self.api.post("/api/sessions", {"cwd": self.cwd})
        self.assertEqual(st, 201, js)
        sid = js["id"]
        self.assertTrue(until(lambda: self.api.get("/api/sessions/" + sid)[1]["state"] == "idle", 20))
        return sid

    def q(self, sid, what, path):
        return "/api/sessions/%s/%s?path=%s" % (sid, what, urllib.parse.quote(path))

    def test_preview_raw_and_open(self):
        sid = self.create()
        st, js = self.api.get(self.q(sid, "preview", "report.docx"))
        self.assertEqual((st, js["kind"]), (200, "docx"), js)
        self.assertIn("<h2>一、概况</h2>", js["html"])
        st, hd, body = self.api.req("GET", self.q(sid, "raw", "paper.pdf"))
        self.assertEqual((st, hd["content-type"], body[:5]), (200, "application/pdf", b"%PDF-"))
        st, hd, body = self.api.req("GET", self.q(sid, "raw", "page.html"))
        self.assertEqual(st, 200)
        self.assertIn("sandbox allow-scripts", hd["content-security-policy"], "a web page runs with no origin")
        self.assertNotIn("allow-same-origin", hd["content-security-policy"])
        self.assertEqual(self.api.req("GET", self.q(sid, "raw", "report.docx"))[0], 415)
        self.assertEqual(self.api.req("GET", self.q(sid, "raw", "paper.pdf"), cookie=False)[0], 401)
        self.assertEqual(self.api.get(self.q(sid, "preview", "../../x.pdf"))[0], 403)
        with open(os.path.join(self.cwd, "run.bat"), "w") as f:
            f.write("echo hi")
        doc = os.path.join(os.path.realpath(self.cwd), "report.docx")
        with unittest.mock.patch("os.startfile", create=True) as sf, unittest.mock.patch("subprocess.Popen") as po:
            self.assertEqual(self.api.post("/api/sessions/%s/open" % sid, {"path": "report.docx"})[0], 200)
            if os.name == "nt":
                self.assertEqual(sf.call_args[0][0], doc)
            else:                                                  # macOS: `open <file>` (the document's own app)
                self.assertEqual(po.call_args[0][0], ["open", doc])
            opened = sf.call_count + po.call_count
            st, js = self.api.post("/api/sessions/%s/open" % sid, {"path": "run.bat"})
            self.assertEqual((st, js["error"]["code"]), (403, "not_openable"), "never starts a program")
            self.assertEqual(sf.call_count + po.call_count, opened)
            self.assertEqual(self.api.post("/api/sessions/%s/open" % sid, {"path": "run.bat", "reveal": True})[0], 200)
            self.assertEqual(po.call_args[0][0][:2], ["explorer.exe", "/select,"] if os.name == "nt" else ["open", "-R"])
            self.assertEqual(self.api.req("POST", "/api/sessions/%s/open" % sid, {"path": "report.docx"}, csrf=False)[0], 403)

    def test_a_turn_that_made_documents_shows_cards(self):
        sid = self.create()
        sse = self.env.sse(sid)
        future = time.time() + 30                               # "changed while the turn ran"
        os.utime(os.path.join(self.cwd, "deck.pptx"), (future, future))
        self.api.post("/api/sessions/%s/message" % sid, {"text": "[[say: done]] make a deck"})
        ev = sse.read_until(is_("files"), 20)
        self.assertEqual([f["path"] for f in ev["files"]], ["deck.pptx"])
        self.assertEqual(ev["files"][0]["label"], "PowerPoint 演示文稿")
        sse.close()


if __name__ == "__main__":
    unittest.main()
