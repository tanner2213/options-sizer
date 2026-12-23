"""Screen capture + Windows built-in OCR (no Tesseract install needed)."""
import asyncio
from dataclasses import dataclass

import mss
from PIL import Image
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
from winrt.windows.storage.streams import DataWriter


@dataclass
class Word:
    text: str
    x: float  # screen coords (left)
    y: float  # screen coords (top)
    w: float
    h: float

    @property
    def cx(self):
        return self.x + self.w / 2

    @property
    def cy(self):
        return self.y + self.h / 2


class ScreenOCR:
    def __init__(self, scale: float = 2.0):
        self.engine = OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise RuntimeError("Windows OCR is not available. Install an OCR language pack "
                               "(Settings > Time & language > Language > English > Optional features).")
        self.scale = scale
        self.sct = mss.mss()
        self.loop = asyncio.new_event_loop()

    def grab(self, region):
        """region = (left, top, width, height) in screen pixels."""
        left, top, w, h = region
        shot = self.sct.grab({"left": left, "top": top, "width": w, "height": h})
        return Image.frombytes("RGB", shot.size, shot.rgb)

    def ocr_image(self, img: Image.Image, offset=(0, 0), scale=None):
        s = scale or self.scale
        if s != 1:
            img = img.resize((int(img.width * s), int(img.height * s)), Image.LANCZOS)
        bgra = img.convert("RGBA").tobytes("raw", "BGRA")
        dw = DataWriter()
        dw.write_bytes(bgra)
        sb = SoftwareBitmap.create_copy_from_buffer(
            dw.detach_buffer(), BitmapPixelFormat.BGRA8, img.width, img.height, BitmapAlphaMode.PREMULTIPLIED)
        result = self.loop.run_until_complete(self.engine.recognize_async(sb))
        ox, oy = offset
        words = []
        for line in result.lines:
            for wd in line.words:
                r = wd.bounding_rect
                words.append(Word(wd.text, ox + r.x / s, oy + r.y / s, r.width / s, r.height / s))
        return words

    def read_region(self, region):
        img = self.grab(region)
        return self.ocr_image(img, offset=(region[0], region[1]))
