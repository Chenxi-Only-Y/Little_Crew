"""Windows text recognition for PDF pages without a usable text layer. No files or network."""
from __future__ import annotations

import asyncio
import re
import sys

from little_crew.runtime.document_import import DocumentError, MAX_TEXT


def recognize(data,indices):
    if sys.platform!="win32":
        raise DocumentError("扫描页需要 Windows 本机 OCR，或先把 PDF 转成可复制的文字。")
    try:
        return asyncio.run(asyncio.wait_for(_pages(data,indices),timeout=120))
    except ImportError:
        raise DocumentError("未安装 Windows OCR 接口。请使用带识别组件的桌面版。") from None
    except TimeoutError:
        raise DocumentError("扫描页识别超时，请把 PDF 分成较小的文件。") from None
    except DocumentError:
        raise
    except Exception:
        raise DocumentError("扫描页识别失败，请检查 Windows 语言包或改用含文字的 PDF。") from None


async def _pages(data,indices):
    from winrt.windows.data.pdf import PdfDocument, PdfPageRenderOptions
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    import winrt.windows.foundation.collections
    import winrt.windows.globalization
    langs=list(OcrEngine.available_recognizer_languages)
    if not langs:
        raise DocumentError("Windows 未安装文字识别语言包，请先安装对应语言的 OCR 功能。")
    lang=next((l for l in langs if l.language_tag.startswith("zh")),langs[0])
    engine=OcrEngine.try_create_from_language(lang)
    if engine is None:
        raise DocumentError("无法启用 Windows 文字识别。")
    src=InMemoryRandomAccessStream()
    try:
        writer=DataWriter(src)
        writer.write_bytes(data)
        await writer.store_async()
        writer.detach_stream()
        writer.close()
        src.seek(0)
        pdf=await PdfDocument.load_from_stream_async(src)
        results={}
        total=0
        for i in indices:
            page=pdf.get_page(i)
            image=InMemoryRandomAccessStream()
            try:
                opt=PdfPageRenderOptions()
                scale=min(2600,OcrEngine.max_image_dimension)/max(page.size.width,page.size.height)
                opt.destination_width=max(1,round(scale*page.size.width))
                opt.destination_height=max(1,round(scale*page.size.height))
                await page.render_to_stream_async(image,opt)
                image.seek(0)
                decoder=await BitmapDecoder.create_async(image)
                bitmap=await decoder.get_software_bitmap_async()
                try:
                    result=await engine.recognize_async(bitmap)
                    text="\n".join(line.text for line in result.lines)
                    text=re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])","",text)
                    text=re.sub(r" +(?=[。！？；，、：）])","",text)
                    total+=len(text)
                    if total>MAX_TEXT:
                        raise DocumentError("扫描正文超过 30 万字，请分卷导入。")
                    results[i]=text
                finally:
                    bitmap.close()
            finally:
                image.close()
                page.close()
        return results
    finally:
        src.close()
