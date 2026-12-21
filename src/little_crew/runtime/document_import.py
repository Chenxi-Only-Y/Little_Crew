"""Local-only document adapters. The director and the canvas still receive plain text."""
from __future__ import annotations

import base64
import binascii
import codecs
from dataclasses import dataclass
from html.parser import HTMLParser
import io
from pathlib import Path
import re
from threading import BoundedSemaphore
import zipfile

MAX_BYTES = 24 * 1024**2
MAX_TEXT = 300_000
MAX_XML = 32 * 1024**2
EXTENSIONS = (".docx",".doc",".pdf",".txt",".md",".markdown",".text",".rtf",".odt",
              ".pptx",".xlsx",".csv",".tsv",".srt",".vtt",".html",".htm",".fdx",".fountain")
_SLOTS = BoundedSemaphore(2)


class DocumentError(ValueError):
    pass


@dataclass
class Extracted:
    text: str
    pages: int = 0
    ocr: tuple[int,...] = ()
    blank: tuple[int,...] = ()


def _decode(data):
    if data.startswith((codecs.BOM_UTF32_LE,codecs.BOM_UTF32_BE)):
        return data.decode("utf-32")
    if data.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    if b"\0" in data:
        if len(data)%2==0:
            head=data[:2048]
            for side,encoding in [(1,"utf-16-le"),(0,"utf-16-be")]:
                if head[side::2].count(0)>len(head)//8:
                    return data.decode(encoding)
        raise DocumentError("文件不像纯文本，请核对文件格式。")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def _clean(text):
    return text.replace("\r\n","\n").replace("\r","\n").replace("\u2028","\n").replace("\u2029","\n").lstrip("\ufeff").strip()


def _bounded(lines):
    total=0
    out=[]
    for line in lines:
        total+=len(line)+1
        if total>MAX_TEXT+1:
            raise DocumentError("文档正文超过 30 万字，请分卷导入。")
        out.append(line)
    return "\n".join(out)


def _xml(data):
    from defusedxml import ElementTree as ET
    if len(data)>MAX_XML:
        raise DocumentError("文档解压后的正文过大，请拆分文件。")
    return ET.fromstring(data,forbid_dtd=True)


def tag(element):
    return element.tag.rsplit("}",1)[-1]


def _word(root):
    """Preserve paragraphs (including table cells) and split Word runs, skipping deletions."""
    def visible(node):
        name=tag(node)
        if name in ("del","moveFrom","instrText","delText","pict","object","drawing","rPr","pPr"):
            return
        if name=="t":
            yield node.text or ""
        elif name in ("br","cr"):
            yield "\n"
        elif name=="tab":
            yield "\t"
        else:
            for child in node:
                yield from visible(child)

    def walk(node):
        name=tag(node)
        if name in ("del","moveFrom","object","drawing","pict"):
            return
        if name=="p":
            text="".join(visible(node)).strip()
            if not text:
                return
            style=node.find("./{*}pPr/{*}pStyle")
            if style is not None and not text.startswith("#"):
                key=next((v for k,v in style.attrib.items() if k.rsplit("}",1)[-1]=="val"),"")
                level=re.fullmatch(r"(?:Heading|标题)\s*([1-6])",key,re.I)
                if level:
                    text="#"*int(level[1])+" "+text
            first=node.find("{*}r")
            if first is not None and first.find("./{*}rPr/{*}b") is not None:
                who="".join(visible(first)).strip()
                rest=text[len(who):] if text.startswith(who) else ""
                if re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{1,16}",who) and re.match(r"[（(\s].+",rest):
                    text=f"**{who}**"+rest
            yield text
        elif name=="tr":
            cells=[" ".join(walk(c)) for c in node if tag(c)=="tc"]
            if any(cells):
                yield "\t".join(cells)
        else:
            for child in node:
                yield from walk(child)
    yield from walk(root)


def _odt(root):
    def inline(el):
        yield el.text or ""
        for child in el:
            name=tag(child)
            if name=="s":
                yield " "*min(255,int(next(iter(child.attrib.values()),"1")))
            elif name in ("line-break","tab"):
                yield "\n" if name=="line-break" else "\t"
            elif name not in ("annotation","tracked-changes","deletion"):
                yield from inline(child)
            yield child.tail or ""
    def walk(el):
        if tag(el) in ("annotation","tracked-changes","deletion"):
            return
        if tag(el) in ("h","p"):
            yield "".join(inline(el))
        else:
            for c in el:
                yield from walk(c)
    body=root.find(".//{*}body")
    if body is not None:
        yield from walk(body)


def _spreadsheet(root,strings):
    for row in root.iterfind(".//{*}row"):
        values=[]
        total=0
        for cell in row.findall("{*}c"):
            kind=cell.get("t","")
            raw=cell.findtext("{*}v","") or ""
            if kind=="s" and raw:
                i=int(raw)
                if not 0<=i<len(strings):
                    raise DocumentError("工作表文字索引无效。")
                raw=strings[i]
            elif kind=="inlineStr":
                raw="".join(t.text or "" for t in cell.iterfind(".//{*}t"))
            total+=len(raw)+1
            if total>MAX_TEXT:
                raise DocumentError("表格行过长，请拆分。")
            values.append(raw)
        if any(values):
            yield "\t".join(values)


def _office(data,ext):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries=archive.infolist()
        if len(entries)>5000:
            raise DocumentError("文档内的文件过多，请拆分。")
        names=set(archive.namelist())
        if len(names)!=len(entries) or any(e.flag_bits&1 for e in entries):
            raise DocumentError("文档加密或结构异常，请另存为无密码副本。")
        remaining=MAX_XML
        def xml(path):
            nonlocal remaining
            if path not in names:
                raise DocumentError("文档内容与扩展名不符，请用原软件重新另存。")
            if archive.getinfo(path).file_size>remaining:
                raise DocumentError("文档解压后的正文过大，请拆分文件。")
            payload=archive.read(path)
            remaining-=len(payload)
            return _xml(payload)

        if ext==".docx":
            return _bounded(_word(xml("word/document.xml")))
        if ext==".odt":
            return _bounded(_odt(xml("content.xml")))
        if ext==".pptx":
            presentation=xml("ppt/presentation.xml")
            parts=xml("ppt/_rels/presentation.xml.rels")
            slide_map={p.get("Id"):p.get("Target","") for p in parts if p.get("TargetMode")!="External"}
            def slides():
                for slide in presentation.iterfind(".//{*}sldId"):
                    rid=next((v for k,v in slide.attrib.items() if k.endswith("}id")),"")
                    target=slide_map.get(rid,"").removeprefix("/ppt/")
                    if not re.fullmatch(r"slides/slide\d+\.xml",target):
                        raise DocumentError("幻灯片引用无效，请另存为 PPTX。")
                    data=xml("ppt/"+target)
                    for p in data.iterfind(".//{*}p"):
                        yield "".join(t.text or "" for t in p.iterfind(".//{*}t"))
                    yield ""
            return _bounded(slides())
        strings=[]
        if "xl/sharedStrings.xml" in names:
            strings=["".join(t.text or "" for t in row.iterfind(".//{*}t"))
                     for row in xml("xl/sharedStrings.xml").findall("{*}si")]
        workbook=xml("xl/workbook.xml")
        mapping={p.get("Id"):p.get("Target","") for p in xml("xl/_rels/workbook.xml.rels")
                 if p.get("TargetMode")!="External"}
        def sheets():
            for sheet in workbook.iterfind(".//{*}sheet"):
                if sheet.get("state","visible")!="visible":
                    continue
                rid=next((v for k,v in sheet.attrib.items() if k.endswith("}id")),"")
                target=mapping.get(rid,"").removeprefix("/xl/")
                if re.fullmatch(r"worksheets/sheet\d+\.xml",target):
                    yield "## "+sheet.get("name","工作表")
                    yield from _spreadsheet(xml("xl/"+target),strings)
        return _bounded(sheets())


class _HTML(HTMLParser):
    skip={"script","style","template","head","iframe","object","noscript","svg"}
    breaks={"p","div","li","tr","br","article","section","h1","h2","h3","h4","h5","h6"}
    def __init__(self):
        super().__init__()
        self.hide=0
        self.parts=[]
    def handle_starttag(self,name,attrs):
        if name in self.skip:
            self.hide+=1
        if not self.hide and name in self.breaks:
            self.parts.append("\n")
    def handle_endtag(self,name):
        if name in self.skip:
            self.hide=max(0,self.hide-1)
        if not self.hide and name in ("td","th"):
            self.parts.append("\t")
        if not self.hide and name in self.breaks:
            self.parts.append("\n")
    def handle_data(self,value):
        if not self.hide:
            self.parts.append(value)


def _html(data):
    parser=_HTML()
    parser.feed(_decode(data))
    parser.close()
    return _bounded(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())


def _fdx(data):
    body=_xml(data).find("Content")
    if body is None:
        raise DocumentError("不是有效的 Final Draft 剧本。")
    def lines():
        number=0
        speaker=""
        for para in body.findall("Paragraph"):
            text="".join(t.text or "" for t in para.iter("Text")).strip()
            kind=para.get("Type")
            if kind=="Scene Heading":
                speaker=""
                number+=1
                yield f"[场{number}] {text}"
            elif kind=="Character":
                speaker=text
            elif kind=="Dialogue" and speaker:
                yield speaker+"："+text
            elif text:
                yield text
    return _bounded(lines())


def _rtf(data):
    from striprtf.striprtf import rtf_to_text
    if not data.lstrip().startswith(b"{\\rtf"):
        raise DocumentError("不是有效的 RTF 文档。")
    match=re.search(rb"\\ansicpg(\d{2,5})",data[:512])
    enc="cp"+match[1].decode("ascii") if match else "cp1252"
    return rtf_to_text(data.decode(enc),encoding=enc)


def _word_binary(data):
    """Read the main story of an unencrypted Word 97–2003 file. Ignore embedded objects."""
    import olefile
    import struct
    with olefile.OleFileIO(io.BytesIO(data),raise_defects=olefile.DEFECT_INCORRECT) as doc:
        if doc.exists("EncryptedPackage"):
            raise DocumentError("请先解除文档密码，再上传无密码副本。")
        main=doc.openstream("WordDocument").read()
        flags=struct.unpack_from("<H",main,10)[0]
        if flags & 0x8100:
            raise DocumentError("请先解除 Word 文档密码。")
        if main[:2]!=b"\xec\xa5" or len(main)<426:
            raise DocumentError("旧版 Word 格式不兼容，请另存为 DOCX。")
        count=struct.unpack_from("<I",main,76)[0]
        if count>MAX_TEXT*2:
            raise DocumentError("文档过长，请分卷导入。")
        stream=doc.openstream("1Table" if flags & 0x0200 else "0Table").read()
        offset,size=struct.unpack_from("<II",main,418)
        table=stream[offset:offset+size]
        pos=0
        while table[pos]==1:
            pos+=3+struct.unpack_from("<H",table,pos+1)[0]
        length=struct.unpack_from("<I",table,pos+1)[0]
        if table[pos]!=2 or length<4 or (length-4)%12 or length>len(table)-pos-5:
            raise DocumentError("无法读取旧版 Word 正文，请另存为 DOCX。")
        pieces=(length-4)//12
        if not 0<pieces<=100000:
            raise DocumentError("文档正文结构过于复杂，请另存为 DOCX。")
        idx=pos+5
        out=[]
        covered=0
        for i in range(pieces):
            start,end=struct.unpack_from("<II",table,idx+i*4)
            if start!=covered or end<start:
                raise DocumentError("旧版 Word 的正文段落不连续。")
            if start>=count:
                break
            loc=struct.unpack_from("<I",table,idx+(pieces+1)*4+i*8+2)[0]
            compressed=bool(loc&0x40000000)
            at=(loc&0x3fffffff)//(2 if compressed else 1)
            n=(min(end,count)-start)*(1 if compressed else 2)
            if at+n>len(main):
                raise DocumentError("旧版 Word 文档不完整。")
            out.append(main[at:at+n].decode("cp1252" if compressed else "utf-16-le"))
            covered=end
        if covered<count:
            raise DocumentError("旧版 Word 正文未读完，请另存为 DOCX。")
    # A field may contain a file address or a command. Retain its displayed result only.
    text="".join(out)
    text=re.sub(r"\x13[^\x14\x15]*[\x14\x15]","",text)
    text=text.replace("\x07","\t").replace("\x0b","\n").replace("\x0c","\n")
    return re.sub(r"[\x00-\x08\x0e-\x1f]","",text)


def _pdf(data):
    from pypdf import PdfReader
    if b"%PDF-" not in data[:1024]:
        raise DocumentError("文件内容不是 PDF。")
    reader=PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise DocumentError("PDF 已加密，请先解除密码再上传。")
    if not 1<=len(reader.pages)<=500:
        raise DocumentError("单份 PDF 支持 1–500 页，请按章节拆分。")
    pages=[]
    scanned=[]
    total=0
    for index,page in enumerate(reader.pages):
        raw=_clean(page.extract_text() or "")
        if (not raw and page.get("/Contents") is not None or raw.count("\ufffd")>len(raw)//10
                or re.fullmatch(r"[-—\s]*\d{1,5}[-—\s]*",raw) and page.get("/Resources") and page["/Resources"].get("/XObject")):
            scanned.append(index)
        total+=len(raw)
        if total>MAX_TEXT:
            raise DocumentError("文档正文超过 30 万字，请分卷导入。")
        pages.append(raw)
    if scanned:
        if len(scanned)>60:
            raise DocumentError("单次扫描识别支持 60 页，请先分卷或导出可复制文字的 PDF。")
        from little_crew.runtime.document_ocr import recognize
        result=recognize(data,scanned)
        for i in scanned:
            pages[i]=_clean(result[i])
    blank=tuple(i+1 for i,row in enumerate(pages) if not row)
    return Extracted(_bounded(pages),len(pages),tuple(i+1 for i in scanned if pages[i]),blank)


def _extract(data,ext):
    if ext==".pdf":
        return _pdf(data)
    if ext in (".docx",".odt",".xlsx",".pptx"):
        if data.startswith(b"\xd0\xcf\x11\xe0"):
            raise DocumentError("文档已加密或实际为旧版 Office 文件，请另存为无密码副本。")
        text=_office(data,ext)
    elif ext in (".doc",".rtf"):
        if data.lstrip().startswith(b"{\\rtf"):
            text=_rtf(data)
        elif ext==".doc" and data.lstrip()[:128].lower().startswith((b"<html",b"<!doctype html")):
            text=_html(data)
        elif ext==".doc" and data.startswith(b"PK"):
            text=_office(data,".docx")
        elif ext==".doc":
            text=_word_binary(data)
        else:
            raise DocumentError("文件内容不是 RTF。")
    elif ext in (".html",".htm"):
        text=_html(data)
    elif ext==".fdx":
        text=_fdx(data)
    else:
        if data.startswith((b"PK\x03\x04",b"%PDF-",b"\xd0\xcf\x11\xe0")):
            raise DocumentError("文件扩展名与正文格式不符，请使用原扩展名。")
        text=_decode(data)
    return Extracted(text)


def parse(name,data):
    if not isinstance(name,str) or not 1<=len(name)<=512 or "\x00" in name:
        raise DocumentError("文档名称无效。")
    ext=Path(name).suffix.lower()
    if ext not in EXTENSIONS:
        raise DocumentError("不支持该文档格式，请选择 Word、PDF、TXT、Markdown 等文件。")
    if not data or len(data)>MAX_BYTES:
        raise DocumentError("请选择非空且不超过 24 MB 的文档。")
    if not _SLOTS.acquire(blocking=False):
        raise DocumentError("正在读取其他文档，请稍后再试。")
    try:
        result=_extract(data,ext)
        text=_clean(result.text)
        if ext in (".doc",".docx",".pdf",".odt",".rtf"):
            # Render a numbered, timed scene line using the existing screenplay syntax.
            from little_crew.agent.manuscript import TIMED_SECTION
            text="\n".join("### "+line if line[:1].isdigit() and TIMED_SECTION.fullmatch("### "+line)
                           else line for line in text.split("\n"))
        if not text:
            raise DocumentError("没有识别到正文。请检查空白页、图片清晰度或导出含文字的版本。")
        if len(text)>MAX_TEXT:
            raise DocumentError("文档正文超过 30 万字，请分卷导入。")
        if "\0" in text or re.search(r"[\x01-\x08\x0e-\x1a\x1c-\x1f]",text):
            raise DocumentError("文档包含无法识别的二进制内容。")
        from little_crew.runtime.director_knowledge import describe, LABELS
        category=describe({"kind":"text","name":name,"text":text})["category"]
        return {"text":text,"format":ext[1:],"pages":result.pages,
                "category":category,"label":LABELS[category],
                "ocrPages":list(result.ocr),"blankPages":list(result.blank)}
    except DocumentError:
        raise
    except ImportError:
        raise DocumentError("当前环境缺少该格式的解析组件，请更新桌面端或安装文档依赖。") from None
    except UnicodeError:
        raise DocumentError("正文编码无法识别，请另存为 UTF-8 或中文 GB18030。") from None
    except Exception:
        raise DocumentError("无法完整读取文档，请检查格式、密码和文件完整性。") from None
    finally:
        _SLOTS.release()


def upload(body):
    payload=body.get("data")
    if not isinstance(payload,str) or len(payload)>4*((MAX_BYTES+2)//3):
        raise DocumentError("文档数据无效或超过 24 MB。")
    try:
        data=base64.b64decode(payload,validate=True)
    except (binascii.Error,ValueError):
        raise DocumentError("上传的文档数据不完整。") from None
    return parse(body.get("name"),data)
