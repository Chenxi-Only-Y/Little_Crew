"""Offline acceptance for the document adapters, with no production runs or office automation."""
import base64
import io
import json
from pathlib import Path
import zipfile

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import document_import as docs, workflow_text_artifacts as text


def archive(files):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as doc:
        for name,content in files.items():
            doc.writestr(name,content)
    return stream.getvalue()


WORD=archive({"word/document.xml":"""<w:document xmlns:w="urn:word"><w:body>
<w:p><w:r><w:t>01　白塔 ｜ 00–03 秒</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>阿青</w:t></w:r><w:r><w:t>（低声）　我看见了。</w:t></w:r></w:p>
<w:p><w:del><w:r><w:t>删除的段落</w:t></w:r></w:del></w:p>
<w:p><w:pPr><w:pStyle w:val="Heading3"/></w:pPr><w:r><w:t>02　渡口 ｜ 03–06 秒</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>道具</w:t></w:r></w:p></w:tc>
<w:tc><w:p><w:r><w:t>铜铃</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
</w:body></w:document>"""})


@pytest.mark.parametrize("ext",["txt","text","md","MARKDOWN","srt","vtt","csv","tsv","fountain"])
@pytest.mark.parametrize("encoding",["utf-8","utf-8-sig","gb18030","utf-16","utf-32"])
def test_encodings(ext,encoding):
    source="人物设定\r\n阿青：我看见了。"
    assert docs.parse("人物设定."+ext,source.encode(encoding))["text"]==source.replace("\r","")


def test_upload_or_path_identical(tmp_path,monkeypatch):
    pytest.importorskip("defusedxml")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR",str(tmp_path/"runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT",str(tmp_path/"out"))
    api=ApiServer()
    file=tmp_path/"本集剧本.DOCX"
    file.write_bytes(WORD)
    code,data=api.route("POST","/v1/script-file/parse",{"name":file.name,"data":base64.b64encode(WORD).decode()})
    assert code==200 and data["category"]=="script"
    code,local=api.route("POST","/v1/script-file/read",{"path":str(file)})
    assert code==200 and local==dict(data,path=str(file))
    assert "删除的段落" not in data["text"] and "道具\t铜铃" in data["text"]
    scenes=text.script_for_edit(data["text"],"E02")["scenes"]
    assert len(scenes)==2 and scenes[0]["dialogue"]==[{"character":"阿青","line":"我看见了。"}]
    assert not api.runs.all() and file.read_bytes()==WORD


def test_word_without_password(tmp_path):
    pytest.importorskip("defusedxml")
    with pytest.raises(docs.DocumentError,match="密码"):
        docs.parse("test.docx",b"\xd0\xcf\x11\xe0password")
    with pytest.raises(docs.DocumentError):
        docs.parse("test.docx",archive({"word/document.xml":'<!DOCTYPE root [<!ENTITY a "test">]><root>&a;</root>'}))


def test_pptx_order():
    pytest.importorskip("defusedxml")
    sample=archive({"ppt/presentation.xml":'<presentation xmlns:r="urn:r"><sldIdLst><sldId r:id="b"/><sldId r:id="a"/></sldIdLst></presentation>',
        "ppt/_rels/presentation.xml.rels":'<rels><r Id="a" Target="slides/slide1.xml"/><r Id="b" Target="slides/slide2.xml"/></rels>',
        "ppt/slides/slide1.xml":"<s><p><r><t>片尾</t></r></p></s>",
        "ppt/slides/slide2.xml":"<s><p><r><t>开场</t></r></p></s>"})
    assert docs.parse("故事线.pptx",sample)["text"]=="开场\n\n片尾"


def test_xlsx_strings_and_formula():
    pytest.importorskip("defusedxml")
    sample=archive({"xl/workbook.xml":'<w xmlns:r="urn:r"><sheets><sheet name="人物" r:id="a"/><sheet state="hidden" name="隐藏" r:id="b"/></sheets></w>',
        "xl/_rels/workbook.xml.rels":'<rels><r Id="a" Target="worksheets/sheet2.xml"/></rels>',
        "xl/sharedStrings.xml":"<sst><si><t>阿青</t></si></sst>",
        "xl/worksheets/sheet2.xml":'<w><row><c t="s"><v>0</v></c><c><f>SUM(2,2)</f><v>4</v></c></row></w>'})
    assert docs.parse("人物.xlsx",sample)["text"]=="## 人物\n阿青\t4"


def test_other_formats():
    pytest.importorskip("defusedxml")
    odt=archive({"content.xml":"<doc><body><p>海边<span>旧址</span></p></body></doc>"})
    assert docs.parse("海边.odt",odt)["text"]=="海边旧址"
    fdx='<FinalDraft><Content><Paragraph Type="Scene Heading"><Text>码头</Text></Paragraph><Paragraph Type="Character"><Text>小林</Text></Paragraph><Paragraph Type="Dialogue"><Text>再见。</Text></Paragraph></Content></FinalDraft>'
    assert docs.parse("剧本.fdx",fdx.encode())["text"]=="[场1] 码头\n小林：再见。"


def test_markup_and_rtf():
    html="<body><p>白塔</p><script>do_not_import</script><div>花 &amp; 树</div></body>"
    assert docs.parse("正文.html",html.encode())["text"]=="白塔\n花 & 树"
    pytest.importorskip("striprtf")
    raw=br"{\rtf1\ansi\ansicpg936 \'d5\'be\'cc\'a8}"
    assert docs.parse("场景.rtf",raw)["text"]==docs.parse("场景.doc",raw)["text"]=="站台"


def test_pdf_pages_and_ocr_mapping(monkeypatch):
    pdf=pytest.importorskip("pypdf")
    from little_crew.runtime import document_ocr
    writer=pdf.PdfWriter()
    for _ in range(3):
        page=writer.add_blank_page(width=100,height=100)
        page[pdf.generic.NameObject("/Contents")]=pdf.generic.DecodedStreamObject()
    stream=io.BytesIO()
    writer.write(stream)
    monkeypatch.setattr(document_ocr,"recognize",lambda data,indices:{0:"第一页",1:"",2:"第三页"})
    doc=docs.parse("示例.pdf",stream.getvalue())
    assert doc["text"]=="第一页\n\n第三页" and doc["pages"]==3
    assert doc["ocrPages"]==[1,3] and doc["blankPages"]==[2]


@pytest.mark.parametrize("name,data",[("empty.txt",b""),("null.md",b"\0"*8),("a.txt",b"PK\x03\x04bad"),
                                      ("x.exe",b"plain"),("x.docx",b"wrong"),("invalid.pdf",b"no pdf"),
                                      pytest.param("too.txt",b"a"*300001,id="too-long"),("bad.doc",b"garbage")])
def test_invalid(name,data):
    with pytest.raises(docs.DocumentError):
        docs.parse(name,data)


def test_restrict_uploads(monkeypatch):
    monkeypatch.setattr(docs,"MAX_BYTES",64)
    with pytest.raises(docs.DocumentError):
        docs.upload({"name":"file.txt","data":"!!!!"})
    with pytest.raises(docs.DocumentError):
        docs.upload({"name":"file.txt","data":"x"*90})
    with pytest.raises(docs.DocumentError):
        docs.parse("file.txt",b"x"*65)


def test_document_filters_agree():
    root=Path(__file__).resolve().parents[1]
    line=next(line for line in (root/"frontend/src/shared/api/documents.ts").read_text("utf8").splitlines()
              if line.startswith("export const documentAccept ="))
    assert set(json.loads(line.partition(" = ")[-1].strip(";")).split(","))==set(docs.EXTENSIONS)
