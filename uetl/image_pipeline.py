"""Turn a texture with baked text into a translated texture.

The heavy work is split in small steps so it can be tested without a game:
OCR -> group lines -> translate -> clean the old text -> draw the new text ->
composite the crop back into a copy of the full texture.
"""
from __future__ import annotations

import difflib
import math
import os
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .messages import msg
from .ocr import OcrEngine, OcrLine, OcrResult, count_scripts, is_source_text

def _recover_alpha(rgb: np.ndarray) -> Image.Image:
    """Rebuild alpha for a dump that lost it (HDR export, canvas render target).

    Both paths clear to black before drawing, so black **connected to the
    border** was transparency.  Black that is not connected to the border is
    content (a dark glyph drawn on a label) and stays opaque; turning every
    dark pixel transparent squared off rounded corners and erased black text.
    """
    image = Image.fromarray(rgb, "RGB")
    dark = (rgb.max(axis=2) < 8).astype(np.uint8) * 255
    if dark.any():
        import cv2  # type: ignore

        flood = dark.copy()
        mask = np.zeros((flood.shape[0] + 2, flood.shape[1] + 2), np.uint8)
        height, width = dark.shape
        for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
            if dark[y, x]:
                cv2.floodFill(flood, mask, (x, y), 128)
        transparent = mask[1:-1, 1:-1] > 0
        if transparent.any():
            alpha = np.where(transparent, 0, 255).astype(np.uint8)
            alpha_image = Image.fromarray(alpha, "L").filter(ImageFilter.GaussianBlur(1))
            image = image.convert("RGBA")
            image.putalpha(alpha_image)
    return image


def load_image(path: str) -> Image.Image:
    """Load a PNG/JPG or the HDR files written by KismetRenderingLibrary."""
    if path.lower().endswith((".hdr", ".exr")):
        import cv2  # type: ignore

        # cv2.imread cannot open a non-ASCII path on Windows (game installed in
        # a folder like テスト); reading the bytes first avoids the codec path.
        buffer = np.fromfile(path, dtype=np.uint8)
        array = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED) if buffer.size else None
        if array is None:
            raise ValueError(f"could not read HDR image: {path}")
        if array.ndim == 2:
            array = np.stack([array, array, array], axis=2)
        array = np.clip(array.astype(np.float32), 0.0, None)
        scale = max(1.0, float(np.percentile(array, 99.5)))
        array = np.clip(array / scale, 0.0, 1.0) ** (1.0 / 2.2)
        rgb = (array[:, :, ::-1] * 255.0).astype(np.uint8)  # BGR -> RGB
        # ExportTexture2D writes HDR and drops alpha.
        return _recover_alpha(rgb)
    image = Image.open(path)
    if image.mode == "RGBA":
        image.load()
        alpha_min, alpha_max = image.getchannel("A").getextrema()
        if alpha_max == 0 and image.convert("RGB").getextrema() != ((0, 0), (0, 0), (0, 0)):
            # Canvas render targets do not write alpha: every pixel arrives with
            # A=0 even though RGB holds the texture. Treated as-is, the whole
            # image would count as transparent and the translation would vanish.
            return _recover_alpha(np.asarray(image.convert("RGB")))
    return image


def downscale_for_ocr(image: Image.Image,
                      max_side: int = 2048) -> tuple[Image.Image, float, float]:
    """Return a small working copy and its x/y scale factors.

    OCR and drawing are cheap at 2K even when the source is 4K/8K.  The
    translated crop can then be scaled back and pasted over the original, so
    detail outside the text is untouched.
    """
    width, height = image.size
    longest = max(width, height)
    if max_side <= 0 or longest <= max_side:
        return image, 1.0, 1.0
    scale = max_side / float(longest)
    work_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    work = image.resize(work_size, Image.Resampling.LANCZOS)
    return work, work.width / float(width), work.height / float(height)


def _paste_rect(work: Image.Image, block: TextBlock, target_lang: str,
                font_path: str | None) -> tuple[int, int, int, int]:
    """Area of ``work`` pasted back into the original image.

    It includes the widened draw box (cutting at the OCR bbox plus a small pad
    cut the sides of translations drawn wider than the original label) and the
    area the erase may reach (outline, shadow and glow around the text, IM1).
    """
    x0, y0, x1, y1 = block.bbox
    pad = max(4, int(round(max(block.width, block.height) * 0.12)), _erase_margin(block) + 2)
    left = max(0, int(math.floor(x0 - pad)))
    top = max(0, int(math.floor(y0 - pad)))
    right = min(work.width, int(math.ceil(x1 + pad)))
    bottom = min(work.height, int(math.ceil(y1 + pad)))
    if block.translation:
        draw_left, draw_top, draw_right, draw_bottom, _px, _py = _draw_box(
            work, block, block.translation, target_lang, font_path)
        left = min(left, draw_left)
        top = min(top, draw_top)
        right = max(right, draw_right)
        bottom = max(bottom, draw_bottom)
    return left, top, right, bottom


def _paste_scaled_blocks(original: Image.Image, work: Image.Image,
                         rendered: Image.Image, blocks: list[TextBlock],
                         target_lang: str = "en",
                         font_path: str | None = None) -> Image.Image:
    if original.size == work.size:
        return rendered
    out = original.copy()
    if out.mode not in ("RGB", "RGBA"):
        out = out.convert("RGBA")
    sx = out.width / float(work.width)
    sy = out.height / float(work.height)
    for block in blocks:
        if not block.translation:
            continue
        left, top, right, bottom = _paste_rect(work, block, target_lang, font_path)
        if right <= left or bottom <= top:
            continue
        patch = rendered.crop((left, top, right, bottom))
        dest_size = (max(1, int(round((right - left) * sx))),
                     max(1, int(round((bottom - top) * sy))))
        patch = patch.resize(dest_size, Image.Resampling.LANCZOS)
        dest = (int(round(left * sx)), int(round(top * sy)))
        # No mask (IM17): where the old text was erased the patch is transparent, and
        # pasting with its own alpha as the mask left the original showing through.
        out.paste(patch.convert(out.mode), dest)
    return out


def _preview_pair(original: Image.Image, rendered: Image.Image,
                  max_side: int = 1600) -> Image.Image:
    def thumb(image: Image.Image) -> Image.Image:
        image = image.convert("RGB")
        if max(image.size) > max_side:
            image = image.copy()
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        return image

    left = thumb(original)
    right = thumb(rendered)
    height = max(left.height, right.height)
    preview = Image.new("RGB", (left.width + right.width + 8, height), (20, 20, 24))
    preview.paste(left, (0, 0))
    preview.paste(right, (left.width + 8, 0))
    return preview


BLUR_GRADIENT_LIMIT = 60.0


def edge_strength(image: Image.Image) -> float:
    """Strongest edges of the picture (99.9th percentile of the gradient) on a 1024 px copy.

    A sharp 2K dump with text gives ~200; the blurred low mip of a streaming texture, scaled up,
    gives ~20, because its edges are spread over many pixels.
    """
    gray = image.convert("L")
    gray.thumbnail((1024, 1024))
    a = np.asarray(gray, dtype=float)
    if a.shape[0] < 2 or a.shape[1] < 2:
        return 255.0
    grad = np.hypot(np.diff(a, axis=1)[:-1], np.diff(a, axis=0)[:, :-1])
    return float(np.percentile(grad, 99.9))


def is_blurry_dump(image: Image.Image) -> bool:
    """True for a big dump whose edges are all soft: the texture was still streaming its low mip."""
    return max(image.size) >= 1024 and edge_strength(image) < BLUR_GRADIENT_LIMIT


def is_uniform_dump(image: Image.Image) -> bool:
    """True when every channel is flat: the render target came out empty.

    A PNG of an empty render target still has the right size and ~8 KB, so the
    Lua size check lets it through; here the whole image is uniform and there is
    nothing to OCR.
    """
    array = np.asarray(image.convert("RGBA"), dtype=np.float32)
    return all(float(array[..., channel].std()) < 1.0 for channel in range(array.shape[2]))


def white_border_recommended(image: Image.Image) -> bool:
    """True when the dump looks like an HDR export whose transparency is white.

    The border is the part that was transparent in almost every UI texture, so a
    border that is white (>= 90% of its pixels) and uniform means "white is the
    background"; the /Settings/ path used to decide this, which only worked for
    one game.
    """
    rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    if height < 8 or width < 8:
        return False
    ring = 2
    border = np.concatenate([
        rgb[:ring, :, :].reshape(-1, 3),
        rgb[-ring:, :, :].reshape(-1, 3),
        rgb[:, :ring, :].reshape(-1, 3),
        rgb[:, -ring:, :].reshape(-1, 3),
    ])
    white = border.min(axis=1) > 245
    if float(white.mean()) < 0.90:
        return False
    return float(border[white].std()) < 6.0


def make_white_border_transparent(image: Image.Image) -> Image.Image:
    """Recover alpha for UI labels whose HDR export turned transparency white.

    The pixels connected to the texture border are background; white text inside
    the gray label is not connected to the border and stays opaque.
    """
    try:
        import cv2  # type: ignore

        rgb = np.asarray(image.convert("RGB"))
        white = ((rgb.min(axis=2) > 245).astype(np.uint8) * 255)
        flood = white.copy()
        mask = np.zeros((flood.shape[0] + 2, flood.shape[1] + 2), np.uint8)
        height, width = white.shape
        seeds = [(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)]
        for x, y in seeds:
            if white[y, x]:
                cv2.floodFill(flood, mask, (x, y), 128)
        transparent = mask[1:-1, 1:-1] > 0
        alpha = np.where(transparent, 0, 255).astype(np.uint8)
        if "A" in image.getbands():
            # Keep the alpha recovered from the dump (black background): this
            # pass only adds transparency, it does not hand everything back.
            alpha = np.minimum(alpha, np.asarray(image.getchannel("A")))
        alpha_image = Image.fromarray(alpha, "L").filter(ImageFilter.GaussianBlur(1))
        out = image.convert("RGBA")
        out.putalpha(alpha_image)
        return out
    except Exception:
        return image


WINDOWS_FONTS = {
    "en": [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"],
    "ja": [r"C:\Windows\Fonts\YuGothM.ttc", r"C:\Windows\Fonts\NotoSansJP-VF.ttf", r"C:\Windows\Fonts\meiryo.ttc"],
    "zh": [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc"],
    "ko": [r"C:\Windows\Fonts\malgun.ttf"],
    "pt": [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"],
}


@dataclass
class TextBlock:
    lines: list[OcrLine]
    text: str
    bbox: tuple[float, float, float, float]
    translation: str = ""
    # Rows split from one legend share a font size, so they read as one list.
    max_size: int = 0
    # Where the translation sits in its box: "left", "center" or "right" (IM12).
    align: str = "center"

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass
class ImageResult:
    source: str
    output: str
    width: int
    height: int
    blocks: list[TextBlock] = field(default_factory=list)
    triage_lines: int = 0
    final_lines: int = 0
    skipped_reason: str = ""
    # The OCR lines (in the coordinates of the working copy) and its longest side: a
    # retry, a language change or new overrides redo the translation and the drawing
    # from these, without OCR (IM3).
    lines: list = field(default_factory=list)
    work_side: int = 0
    # Some labels came back without a translation; the PNG has the rest (IM3).
    incomplete: bool = False
    translation_error: str = ""


def lines_to_data(lines: Iterable[OcrLine]) -> list[dict]:
    """OCR lines as JSON-friendly dicts (for ``results.json``)."""
    return [
        {"text": item.text, "score": round(float(item.score), 4),
         "bbox": [round(float(value), 2) for value in item.bbox],
         "box": [[round(float(x), 2), round(float(y), 2)] for x, y in (item.box or [])]}
        for item in lines
    ]


def lines_from_data(data) -> list[OcrLine]:
    """Inverse of :func:`lines_to_data`; entries it cannot read are left out."""
    out: list[OcrLine] = []
    for item in data or []:
        try:
            bbox = tuple(float(value) for value in item["bbox"])
            if len(bbox) != 4:
                continue
            out.append(OcrLine(text=str(item.get("text") or ""), score=float(item.get("score") or 0.0),
                               box=[[float(x), float(y)] for x, y in (item.get("box") or [])],
                               bbox=bbox))  # type: ignore[arg-type]
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _union(boxes: Iterable[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    boxes = list(boxes)
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _box_iou(first: tuple[float, float, float, float],
             second: tuple[float, float, float, float]) -> float:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    intersection = (x1 - x0) * (y1 - y0)
    area_first = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
    area_second = max(0.0, second[2] - second[0]) * max(0.0, second[3] - second[1])
    return intersection / max(1.0, area_first + area_second - intersection)


def _prefer_cheap(cheap: OcrLine, final: OcrLine) -> bool:
    """Pick between two OCR readings of the same box.

    The final recognizer wins when it is clearly more confident (it is much
    better at small text).  Otherwise the Japanese-specific cheap model is
    preferred when it has more kana or a more complete string; this fixes
    common katakana misreads such as "モ一ド" (kanji 一 instead of ー).
    """
    if final.score >= cheap.score + 0.15:
        return False
    cheap_kana = count_scripts(cheap.text)["kana"]
    final_kana = count_scripts(final.text)["kana"]
    if final_kana > cheap_kana and final.score >= cheap.score - 0.10:
        return False
    if cheap_kana > final_kana:
        return True
    if len(cheap.text) >= len(final.text) and cheap.score >= final.score - 0.15:
        return True
    return final.score <= cheap.score + 0.05


def merge_lines(cheap: list[OcrLine], final: list[OcrLine]) -> list[OcrLine]:
    """Merge the cheap Japanese pass and the final pass, keeping full coverage."""
    merged = list(cheap)
    final_boxes = [line.bbox for line in final]
    for line in final:
        overlaps = [
            item for item in merged if _box_iou(line.bbox, item.bbox) >= 0.20
        ]
        if not overlaps:
            merged.append(line)
            continue
        cheapest = max(overlaps, key=lambda item: _box_iou(line.bbox, item.bbox))
        if not _prefer_cheap(cheapest, line):
            merged = [item for item in merged if _box_iou(line.bbox, item.bbox) < 0.20]
            merged.append(line)
    # A low-confidence cheap reading the final pass did not confirm is noise:
    # romaji under a name came out as "143に1" and was painted over the art.
    merged = [
        item for item in merged
        if item.score >= 0.7 or any(_box_iou(item.bbox, box) >= 0.20 for box in final_boxes)
    ]
    merged.sort(key=lambda item: (item.bbox[1], item.bbox[0]))
    return merged


def _scale_line(item: OcrLine, fx: float, fy: float) -> OcrLine:
    return OcrLine(
        text=item.text,
        score=item.score,
        box=[[point[0] * fx, point[1] * fy] for point in item.box],
        bbox=(item.bbox[0] * fx, item.bbox[1] * fy, item.bbox[2] * fx, item.bbox[3] * fy),
    )


def _contained(inner: tuple[float, float, float, float],
               outer: tuple[float, float, float, float]) -> float:
    """Share of ``inner``'s area that lies inside ``outer``."""
    ix = _overlap(inner[0], inner[2], outer[0], outer[2])
    iy = _overlap(inner[1], inner[3], outer[1], outer[3])
    area = max(1e-6, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return (ix * iy) / area


def add_missing_lines(base: list[OcrLine], extra: list[OcrLine],
                      min_score: float = 0.8) -> list[OcrLine]:
    """Add lines from ``extra`` that cover text ``base`` did not find.

    ``extra`` comes from overlapping tiles, so it holds edge fragments ("ム",
    "ゲー") and the same word more than once.  Longer readings go first; a line
    that sits mostly inside an accepted one is a fragment or a duplicate.
    """
    accepted = list(base)
    ordered = sorted(extra, key=lambda line: (-len(line.text), -line.score))
    for line in ordered:
        if line.score < min_score:
            continue
        if any(_contained(line.bbox, item.bbox) >= 0.3 or _contained(item.bbox, line.bbox) >= 0.3
               for item in accepted):
            continue
        accepted.append(line)
    accepted.sort(key=lambda item: (item.bbox[1], item.bbox[0]))
    return accepted


def tiled_lines(engine, image: Image.Image, tile: int = 520, upscale: int = 3) -> list[OcrLine]:
    """OCR ``image`` in overlapping, upscaled tiles; boxes in image coordinates.

    The detector shrinks its input to 1600 px.  On a 1920x1080 texture small
    thin labels (a status panel with a few short labels) vanish in that shrink and
    upscaling the whole image does not help.  520 px tiles at 3x stay under the
    limit.  The step leaves 25% overlap so a short label is whole in one tile.
    """
    step = max(1, tile * 3 // 4)
    xs = list(range(0, max(1, image.width - tile), step)) + [max(0, image.width - tile)]
    ys = list(range(0, max(1, image.height - tile), step)) + [max(0, image.height - tile)]
    found: list[OcrLine] = []
    for y in sorted(set(ys)):
        for x in sorted(set(xs)):
            crop = image.crop((x, y, min(image.width, x + tile), min(image.height, y + tile)))
            if is_uniform_dump(crop):
                continue  # one colour (IM4): a background tile has no text to read
            crop = crop.resize((crop.width * upscale, crop.height * upscale), Image.Resampling.LANCZOS)
            for line in engine.read(crop).lines:
                bbox = (x + line.bbox[0] / upscale, y + line.bbox[1] / upscale,
                        x + line.bbox[2] / upscale, y + line.bbox[3] / upscale)
                box = [[x + px / upscale, y + py / upscale] for px, py in line.box]
                found.append(OcrLine(text=line.text, score=line.score, box=box, bbox=bbox))
    return found


def group_lines(lines: list[OcrLine]) -> list[TextBlock]:
    """Group OCR lines into labels/paragraphs.

    Lines on the same baseline are merged; nearby lines with horizontal overlap
    are merged into a paragraph.  Separate menu entries stay separate because
    they usually have a visible vertical gap and no horizontal overlap.
    """
    if not lines:
        return []
    heights = sorted(line.height for line in lines)
    median_height = max(1.0, heights[len(heights) // 2])
    ordered = sorted(
        lines,
        key=lambda line: (round(line.bbox[1] / (median_height * 0.6)), line.bbox[0]),
    )
    blocks: list[list[OcrLine]] = []
    for line in ordered:
        placed = False
        for block in blocks:
            bbox = _union(item.bbox for item in block)
            block_height = max(1.0, bbox[3] - bbox[1])
            line_height = max(1.0, line.height)
            horizontal = _overlap(bbox[0], bbox[2], line.bbox[0], line.bbox[2])
            min_width = max(1.0, min(bbox[2] - bbox[0], line.width))
            vertical_gap = max(0.0, max(bbox[1], line.bbox[1]) - min(bbox[3], line.bbox[3]))
            same_band = _overlap(bbox[1], bbox[3], line.bbox[1], line.bbox[3]) > 0.35 * min(block_height, line_height)
            nearby = vertical_gap <= 0.9 * max(block_height, line_height)
            block_line_height = max(item.height for item in block)
            smallest_line_height = min(item.height for item in block)
            similar_size = max(block_line_height, line_height) <= 2.2 * min(smallest_line_height, line_height)
            horizontal_gap = max(0.0, max(bbox[0], line.bbox[0]) - min(bbox[2], line.bbox[2]))
            adjacent = same_band and horizontal_gap <= 1.0 * min(block_height, line_height)
            if ((same_band and (horizontal >= 0.15 * min_width or adjacent))
                    or (nearby and similar_size and horizontal >= 0.15 * min_width)):
                block.append(line)
                placed = True
                break
        if not placed:
            blocks.append([line])

    # A block grows as lines join it, so a label read early ("クリック") can end
    # up sitting inside a block that grew later.  Drawing both would paint one
    # translation over the other.
    merged = True
    while merged:
        merged = False
        for i in range(len(blocks)):
            outer = _union(item.bbox for item in blocks[i])
            for j in range(len(blocks)):
                if i != j and _contained(_union(item.bbox for item in blocks[j]), outer) >= 0.5:
                    blocks[i].extend(blocks.pop(j))
                    merged = True
                    break
            if merged:
                break

    result: list[TextBlock] = []
    for group in blocks:
        rows = _rows(group)
        if _is_list(rows):
            # Rows of a key/controls legend are separate labels.  Translated as
            # one paragraph they come back as a long run-on sentence that has
            # to be shrunk to fit; row by row each one keeps its own place.
            heights = sorted(line.height for line in group)
            shared = max(8, int(heights[len(heights) // 2] / 1.18))
            for row in rows:
                result.append(TextBlock(lines=row, text=_row_text(row),
                                        bbox=_union(line.bbox for line in row), max_size=shared))
            continue
        min_height = max(1.0, min(line.height for line in group))
        group.sort(key=lambda line: (round(line.bbox[1] / (min_height * 0.6)), line.bbox[0]))
        # Pieces of one visual row are one line of text (IM10: "音量" and "小中大" side
        # by side read "音量小中大", not two lines); "\n" only between rows.
        text = "\n".join(_row_text(row) for row in rows)
        result.append(TextBlock(lines=group, text=text, bbox=_union(line.bbox for line in group)))
    result.sort(key=lambda block: (block.bbox[1], block.bbox[0]))
    return result


def _rows(lines: list[OcrLine]) -> list[list[OcrLine]]:
    """Split a block into visual rows; fragments of one row are joined left to right."""
    rows: list[list[OcrLine]] = []
    for line in sorted(lines, key=lambda item: (item.bbox[1] + item.bbox[3]) / 2):
        for row in rows:
            band = _union(item.bbox for item in row)
            shared = _overlap(band[1], band[3], line.bbox[1], line.bbox[3])
            if shared > 0.5 * min(max(1.0, band[3] - band[1]), max(1.0, line.height)):
                row.append(line)
                break
        else:
            rows.append([line])
    out: list[list[OcrLine]] = []
    for row in rows:
        row.sort(key=lambda item: item.bbox[0])
        # The OCR sometimes reads a glyph twice: "右ボタン" plus a stray "ン"
        # inside it.  Drop a fragment that is inside a longer reading.
        kept = [
            line for line in row
            if not any(other is not line and len(other.text) > len(line.text)
                       and line.text.strip() in other.text
                       and _contained(line.bbox, other.bbox) >= 0.8 for other in row)
        ]
        out.append(kept or row)
    out.sort(key=lambda row: min(line.bbox[1] for line in row))
    return out


def _row_text(row: list[OcrLine]) -> str:
    texts = [line.text.strip() for line in row if line.text.strip()]
    if any(_has_cjk(text) for text in texts):
        return "".join(texts)
    return " ".join(texts)


def _is_list(rows: list[list[OcrLine]]) -> bool:
    """True for a stack of separate labels, False for a wrapped paragraph.

    A wrapped paragraph fills every line but the last to the same width; a
    legend ("右ボタン" / "ドラッグ：カメラを回転" / ...) has ragged rows.  Two
    rows are too few to tell, so they stay one block.
    """
    if len(rows) < 3:
        return False
    widths = [_union(line.bbox for line in row) for row in rows[:-1]]
    widths = [box[2] - box[0] for box in widths]
    return max(widths) > 1.15 * max(1.0, min(widths))


def _font_candidates(target_lang: str) -> list[str]:
    code = (target_lang or "en").lower()
    if code.startswith("ja"):
        return WINDOWS_FONTS["ja"]
    if code.startswith("zh"):
        return WINDOWS_FONTS["zh"]
    if code.startswith("ko"):
        return WINDOWS_FONTS["ko"]
    if code.startswith("pt"):
        return WINDOWS_FONTS["pt"]
    return WINDOWS_FONTS["en"]


FONT_DIR = os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts")
_FONT_FILES = (".ttf", ".otf", ".ttc")
# A code point no font maps: what a font draws for it is its "missing glyph" box.
_MISSING_PROBE = "\U0010fffd"
_GLYPHS: dict[tuple[str, str], bool] = {}
_PROBE_FONTS: dict[str, object] = {}
_FONT_FOR: dict[tuple[str, str, str], str | None] = {}
_SYSTEM_FONTS: list[str] | None = None
# Scripts written right to left: without the raqm layout engine Pillow draws them in
# the wrong order with unjoined letters, which is worse than leaving the original.
_RTL = re.compile("[\u0590-\u05ff\u0600-\u06ff\u0700-\u08ff\ufb1d-\ufdff\ufe70-\ufeff]")


def _probe_font(path: str):
    font = _PROBE_FONTS.get(path)
    if font is None:
        try:
            font = ImageFont.truetype(path, 24)
        except OSError:
            font = False
        _PROBE_FONTS[path] = font
    return font or None


def _font_has(path: str, char: str) -> bool:
    """Does the font at *path* have a glyph for *char*? (its drawing is not the missing-glyph box)."""
    key = (path, char)
    if key not in _GLYPHS:
        font = _probe_font(path)
        if font is None:
            _GLYPHS[key] = False
        else:
            try:
                drawn = font.getmask(char)
                missing = font.getmask(_MISSING_PROBE)
                _GLYPHS[key] = not (drawn.size == missing.size and bytes(drawn) == bytes(missing))
            except Exception:  # noqa: BLE001 - a font Pillow cannot draw covers nothing
                _GLYPHS[key] = False
    return _GLYPHS[key]


def _system_fonts() -> list[str]:
    global _SYSTEM_FONTS
    if _SYSTEM_FONTS is None:
        try:
            names = sorted(os.listdir(FONT_DIR))
        except OSError:
            names = []
        _SYSTEM_FONTS = [os.path.join(FONT_DIR, name) for name in names
                         if name.lower().endswith(_FONT_FILES)]
    return _SYSTEM_FONTS


def needs_layout_engine(text: str) -> bool:
    """True for text Pillow cannot lay out here (right-to-left script without raqm)."""
    if not _RTL.search(text or ""):
        return False
    try:
        from PIL import features  # noqa: PLC0415

        return not features.check("raqm")
    except Exception:  # noqa: BLE001
        return True


def font_for(text: str, target_lang: str, font_path: str | None = None) -> str | None:
    """The font file that has every letter of *text*, or ``None`` when no font here does (IM11).

    The language's usual fonts come first (the player's ``--font`` before them), then
    every font of the system. Without a font that covers the text, drawing it would
    give boxes, so the caller keeps the original instead.
    """
    chars = "".join(sorted({char for char in (text or "")
                            if not char.isspace() and ord(char) >= 0x20}))
    key = (chars, (target_lang or "en").lower(), font_path or "")
    if key in _FONT_FOR:
        return _FONT_FOR[key]
    preferred = [font_path] if font_path else []
    preferred += _font_candidates(target_lang)
    found: str | None = None
    seen: set[str] = set()
    for candidate in preferred + _system_fonts():
        if not candidate or candidate in seen or not os.path.isfile(candidate):
            continue
        seen.add(candidate)
        if all(_font_has(candidate, char) for char in chars):
            found = candidate
            break
        if not chars:
            found = candidate
            break
    _FONT_FOR[key] = found
    return found


def load_font(size: int, target_lang: str, font_path: str | None = None,
              text: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """The font to draw *text* with at *size*: one that has its letters when *text* is given."""
    candidates = [font_path] if font_path else []
    candidates += _font_candidates(target_lang)
    if text:
        covering = font_for(text, target_lang, font_path)
        if covering:
            candidates = [covering] + candidates
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _has_cjk(text: str) -> bool:
    return any(ord(char) >= 0x2E80 for char in text)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int,
          break_words: bool = True) -> list[str]:
    """Wrap text, breaking by spaces first and by character for CJK.

    With ``break_words=False`` a Latin word is never cut ("Ches" + "t"); a line
    that is still too wide makes the caller pick a smaller font instead.
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    out: list[str] = []
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if " " in paragraph or not _has_cjk(paragraph):
            words = paragraph.split(" ")
            current = ""
            for word in words:
                candidate = word if not current else current + " " + word
                if draw.textlength(candidate, font=font) <= max_width:
                    current = candidate
                else:
                    if current:
                        out.append(current)
                    current = word
                    while (break_words and draw.textlength(current, font=font) > max_width
                           and len(current) > 1):
                        cut = len(current) - 1
                        while cut > 1 and draw.textlength(current[:cut], font=font) > max_width:
                            cut -= 1
                        out.append(current[:cut])
                        current = current[cut:]
            if current:
                out.append(current)
        else:
            current = ""
            for char in paragraph:
                candidate = current + char
                if draw.textlength(candidate, font=font) <= max_width:
                    current = candidate
                else:
                    if current:
                        out.append(current)
                    current = char
            if current:
                out.append(current)
    return out


def _fit_text(text: str, box_width: int, box_height: int, target_lang: str,
              font_path: str | None = None,
              max_size: int = 0) -> tuple[ImageFont.ImageFont, list[str], int]:
    """Pick the largest font size whose wrapped text fits the box."""
    box_width = max(8, box_width)
    box_height = max(8, box_height)
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    # Whole words first; cutting words is the last resort for very narrow boxes.
    for break_words in (False, True):
        best: tuple[ImageFont.ImageFont, list[str], int] | None = None
        # The box height is the ceiling (IM19: a fixed 160 px drew a 400 px title small).
        low, high = 8, max(8, min(box_height, max_size or box_height))
        while low <= high:
            size = (low + high) // 2
            font = load_font(size, target_lang, font_path, text)
            lines = _wrap(probe, text, font, box_width, break_words)
            if not lines:
                return font, [], size
            line_height = max(1, int(font.size * 1.18)) if hasattr(font, "size") else size + 2
            total_height = line_height * len(lines)
            widest = max(probe.textlength(line, font=font) for line in lines)
            if total_height <= box_height and widest <= box_width:
                best = (font, lines, size)
                low = size + 1
            else:
                high = size - 1
        if best:
            return best
    font = load_font(8, target_lang, font_path, text)
    return font, _wrap(probe, text, font, box_width), 8


def _median_color(pixels: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    if not pixels:
        return (255, 255, 255, 255)
    channels = list(zip(*pixels))
    return tuple(int(sorted(channel)[len(channel) // 2]) for channel in channels)  # type: ignore[return-value]


def _background_color(crop: Image.Image) -> tuple[int, int, int]:
    rgba = crop.convert("RGBA")
    pixels = np.asarray(rgba)
    border = np.concatenate([
        pixels[0, :, :], pixels[-1, :, :], pixels[:, 0, :], pixels[:, -1, :],
    ])
    if len(border) == 0:
        return (0, 0, 0)
    return tuple(int(v) for v in np.median(border[:, :3], axis=0))  # type: ignore[return-value]


def _dominant_text_color(crop: Image.Image, mask: Image.Image,
                         background: tuple[int, int, int] | None = None) -> tuple[int, int, int, int]:
    """Pick a text color that contrasts with the fill background.

    The original text color is used when it is clearly readable; otherwise the
    darkest (on a light background) or brightest (on a dark background) pixels
    from the original text mask are chosen.
    """
    background = background or _background_color(crop)
    pixels = np.asarray(crop.convert("RGBA")).reshape(-1, 4)
    selected = pixels[np.asarray(mask).reshape(-1) > 0]
    if len(selected) == 0:
        return (0, 0, 0, 255) if sum(background) > 380 else (255, 255, 255, 255)

    background_array = np.array(background, dtype=float)
    background_luma = float(np.dot(background, (0.299, 0.587, 0.114)))
    distances = np.linalg.norm(selected[:, :3].astype(float) - background_array, axis=1)
    if len(distances) and float(distances.max()) >= 40.0:
        cutoff = float(np.percentile(distances, 75))
        candidates = selected[distances >= cutoff]
    else:
        candidates = selected
    if len(candidates) == 0:
        return (0, 0, 0, 255) if background_luma > 140 else (255, 255, 255, 255)
    color = _median_color([tuple(int(v) for v in row) for row in candidates])
    return color[0], color[1], color[2], 255


def _text_mask(crop: Image.Image, block: TextBlock,
               origin: tuple[int, int] = (0, 0)) -> Image.Image:
    """Build a mask of the text strokes inside the block, not the whole box."""
    rgba = np.asarray(crop.convert("RGBA")).astype(float)
    mask = np.zeros((crop.height, crop.width), dtype=np.uint8)
    background = np.array(_background_color(crop), dtype=float)
    transparent = _transparent_crop(crop)
    origin_x, origin_y = origin
    for line in block.lines:
        x0, y0, x1, y1 = line.bbox
        x0 -= origin_x
        y0 -= origin_y
        x1 -= origin_x
        y1 -= origin_y
        pad = max(2, int(line.height * 0.10))
        left = max(0, int(x0) - pad)
        top = max(0, int(y0) - pad)
        right = min(crop.width, int(x1) + pad)
        bottom = min(crop.height, int(y1) + pad)
        if right <= left or bottom <= top:
            continue
        sub = rgba[top:bottom, left:right, :]
        if sub.size == 0:
            continue
        distances = np.linalg.norm(sub[:, :, :3] - background, axis=2)
        alpha = sub[:, :, 3]
        if transparent:
            selected = alpha > 32
        else:
            threshold = max(30.0, float(np.percentile(distances, 60)))
            selected = distances > threshold
        coverage = float(selected.mean()) if selected.size else 0.0
        if coverage < 0.01 or coverage > 0.75:
            selected = np.ones_like(selected, dtype=bool)
        current = mask[top:bottom, left:right]
        mask[top:bottom, left:right] = np.maximum(current, (selected * 255).astype(np.uint8))
    image = Image.fromarray(mask, "L")
    grow = max(3, int(max(line.height for line in block.lines) * 0.12))
    return image.filter(ImageFilter.MaxFilter(grow if grow % 2 == 1 else grow + 1))


def _transparent_crop(crop: Image.Image) -> bool:
    if crop.mode != "RGBA":
        return False
    alpha = np.asarray(crop.getchannel("A"))
    border = np.concatenate([alpha[0, :], alpha[-1, :], alpha[:, 0], alpha[:, -1]])
    return float(np.median(border)) < 48


def _clean_crop(crop: Image.Image, mask: Image.Image) -> Image.Image:
    """Remove the old text under *mask*: clear the alpha, or paint the background back.

    On a transparent texture the text is cleared. On an opaque one the masked pixels
    are rebuilt from the pixels around them (``cv2.inpaint``, IM1 c), so a gradient
    or a pattern keeps going instead of getting a flat patch of one colour.
    """
    if _transparent_crop(crop):
        out = crop.convert("RGBA")
        alpha = out.getchannel("A")
        cleared = Image.composite(Image.new("L", out.size, 0), alpha, mask)
        out.putalpha(cleared)
        return out

    rgba = crop.convert("RGBA")
    array = np.asarray(rgba).copy()
    selected = np.asarray(mask) > 0
    if not selected.any():
        return rgba
    try:
        import cv2  # type: ignore  # noqa: PLC0415

        radius = max(3, int(round(min(crop.size) * 0.04)))
        rgb = np.ascontiguousarray(array[:, :, :3])
        array[:, :, :3] = cv2.inpaint(rgb, selected.astype(np.uint8) * 255, radius, cv2.INPAINT_TELEA)
        array[selected, 3] = np.maximum(array[selected, 3], 255)
    except Exception:  # noqa: BLE001 - no OpenCV: the old flat fill
        border = np.concatenate([
            array[0, :, :], array[-1, :, :], array[:, 0, :], array[:, -1, :],
        ])
        background = np.median(border[:, :3], axis=0)
        array[selected] = [int(background[0]), int(background[1]), int(background[2]), 255]
    return Image.fromarray(array, "RGBA")


def _erase_margin(block: TextBlock, wide: bool = True) -> int:
    """How far past the OCR box the erase may follow the ink: outline, shadow and glow (IM1).

    One line height on a transparent texture (``wide``: only ink connected to the
    text is there, so following it further is safe; a soft glow reaches that far),
    0.6 of it on an opaque one.
    """
    heights = [line.height for line in block.lines] or [block.height]
    return int(math.ceil((1.0 if wide else 0.6) * max(heights))) + 1


def _ink_mask(crop: Image.Image, block: TextBlock, origin: tuple[int, int],
              avoid: list[tuple[float, float, float, float]]) -> np.ndarray:
    """The pixels of the original text, its outline, shadow and glow (IM1 a).

    Seeds are the text pixels inside the OCR boxes. From them the mask grows over
    every connected "ink" pixel (alpha above zero on a transparent texture; a colour
    away from the background on an opaque one) up to :func:`_erase_margin` past the
    box, never into another block. On an opaque texture, ink that fills most of the
    area is the art itself, not an effect of the text: then only the strokes go.
    """
    rgba = np.asarray(crop.convert("RGBA")).astype(np.int16)
    height, width = rgba.shape[:2]
    ox, oy = origin
    transparent = _transparent_crop(crop)
    if transparent:
        ink = rgba[:, :, 3] > 8
    else:
        background = np.array(_background_color(crop), dtype=np.float32)
        distance = np.linalg.norm(rgba[:, :, :3].astype(np.float32) - background, axis=2)
        ink = distance > 28.0

    inside = np.zeros((height, width), dtype=bool)
    seeds = np.zeros((height, width), dtype=bool)
    for line in block.lines:
        x0, y0, x1, y1 = line.bbox
        left, top = max(0, int(x0) - ox), max(0, int(y0) - oy)
        right, bottom = min(width, int(math.ceil(x1)) - ox), min(height, int(math.ceil(y1)) - oy)
        if right <= left or bottom <= top:
            continue
        inside[top:bottom, left:right] = True
        box_ink = ink[top:bottom, left:right]
        coverage = float(box_ink.mean()) if box_ink.size else 0.0
        if coverage < 0.01 or (coverage > 0.75 and not transparent):
            box_ink = np.ones_like(box_ink)  # no text pixels told apart: the whole box
        seeds[top:bottom, left:right] |= box_ink

    margin = _erase_margin(block, wide=transparent)
    region = np.zeros((height, width), dtype=bool)
    bx0, by0, bx1, by1 = block.bbox
    region[max(0, int(by0) - oy - margin):max(0, int(math.ceil(by1)) - oy + margin),
           max(0, int(bx0) - ox - margin):max(0, int(math.ceil(bx1)) - ox + margin)] = True
    for other in avoid:  # another label nearby keeps its own pixels
        x0, y0, x1, y1 = other
        region[max(0, int(y0) - oy):max(0, int(math.ceil(y1)) - oy),
               max(0, int(x0) - ox):max(0, int(math.ceil(x1)) - ox)] = False
    region |= inside

    candidates = ink & region
    mask = seeds.copy()
    if candidates.any() and seeds.any():
        try:
            import cv2  # type: ignore  # noqa: PLC0415

            count, labels = cv2.connectedComponents((candidates | seeds).astype(np.uint8), connectivity=8)
            touched = np.unique(labels[seeds])
            touched = touched[touched > 0]
            if count > 1 and touched.size:
                grown = np.isin(labels, touched) & (candidates | seeds)
                if transparent or grown.sum() <= 0.6 * max(1, int(region.sum())):
                    mask |= grown
        except Exception:  # noqa: BLE001 - no OpenCV: the strokes only
            pass
    if transparent:
        mask |= inside  # on a transparent texture everything in the OCR box is text
    grow = max(3, int(max([line.height for line in block.lines] or [block.height]) * 0.06))
    if grow % 2 == 0:
        grow += 1
    image = Image.fromarray(mask.astype(np.uint8) * 255, "L").filter(ImageFilter.MaxFilter(grow))
    return np.asarray(image) > 0


def _text_colors(crop: Image.Image, strokes: np.ndarray, background) -> tuple[tuple, tuple | None]:
    """(fill, outline) of the original text; outline is ``None`` for one-colour text (IM1 b).

    The stroke pixels are split in two colours. When they are far apart and the
    thin ring just around the pixels of one colour is almost all of the other
    colour (and opaque), the text had an outline, and the translation gets one
    too. A drop shadow darkens one side only and does not count.
    """
    fill = _dominant_text_color(crop, Image.fromarray(strokes.astype(np.uint8) * 255, "L"), background)
    rgba = np.asarray(crop.convert("RGBA"))
    solid = strokes & (rgba[:, :, 3] > 200)
    if int(solid.sum()) < 40:
        return fill, None
    try:
        import cv2  # type: ignore  # noqa: PLC0415

        pixels = rgba[solid][:, :3].astype(np.float32)
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
        _compact, labels, centers = cv2.kmeans(pixels, 2, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
        labels = labels.reshape(-1)
        counts = np.bincount(labels, minlength=2)
        if float(np.linalg.norm(centers[0] - centers[1])) < 90.0 or counts.min() < 0.15 * counts.sum():
            return fill, None
        cluster = np.full(solid.shape, -1, dtype=np.int8)
        cluster[solid] = labels
        radius = max(2, int(round(0.03 * crop.height)))
        kernel = np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)
        best = (0.0, 0, 1)
        for core, edge in ((0, 1), (1, 0)):
            inner = (cluster == core).astype(np.uint8)
            ring = (cv2.dilate(inner, kernel) > 0) & (inner == 0)
            if not ring.any():
                continue
            share = float((cluster[ring] == edge).mean())
            best = max(best, (share, core, edge))
        share, core, edge = best
        if share < 0.7:
            return fill, None  # two colours, but not one all around the other
        as_color = lambda center: (int(center[0]), int(center[1]), int(center[2]), 255)  # noqa: E731
        return as_color(centers[core]), as_color(centers[edge])
    except Exception:  # noqa: BLE001
        return fill, None


def _free_span(base: Image.Image, bbox: tuple[float, float, float, float],
               limit: int) -> tuple[int, int]:
    """Plain background (no strokes, frames or other text) left/right of bbox.

    A column is plain when every pixel in the text's row band stays close to
    the band's median (paper texture passes; outlines and glyphs do not).
    """
    x0, y0, x1, y1 = (int(round(value)) for value in bbox)
    y0, y1 = max(0, y0), min(base.height, max(y0 + 1, y1))
    band = np.asarray(base.convert("L").crop((0, y0, base.width, y1)), dtype=np.int16)
    if band.size == 0:
        return 0, 0
    level = int(np.median(band))
    plain = (np.abs(band - level).max(axis=0) < 45)
    gap = 2  # keep a little air next to the original text
    left = 0
    for x in range(max(0, x0 - gap) - 1, max(-1, x0 - gap - limit - 1), -1):
        if not plain[x]:
            break
        left += 1
    right = 0
    for x in range(min(base.width, x1 + gap), min(base.width, x1 + gap + limit)):
        if not plain[x]:
            break
        right += 1
    return left, right


def infer_alignment(base: Image.Image, blocks: list[TextBlock]) -> None:
    """Set ``block.align`` from the layout (IM12): a list of labels keeps its edge.

    Labels of similar height whose left (or right) edges line up are a list aligned
    on that edge; centres that line up keep the text centred. A label alone is
    aligned to the side where it has no room (a frame or an icon right next to it).
    """
    for block in blocks:
        tolerance = max(3.0, 0.25 * block.height)
        votes = {"left": 0, "center": 0, "right": 0}
        for other in blocks:
            if other is block or not (0.6 <= other.height / max(1.0, block.height) <= 1.6):
                continue
            if abs(other.bbox[0] - block.bbox[0]) <= tolerance:
                votes["left"] += 1
            if abs(other.bbox[2] - block.bbox[2]) <= tolerance:
                votes["right"] += 1
            if abs((other.bbox[0] + other.bbox[2]) - (block.bbox[0] + block.bbox[2])) / 2 <= tolerance:
                votes["center"] += 1
        best = max(votes.values())
        if best:
            # The same widths line up every way: centred is the safe reading of that.
            block.align = "center" if votes["center"] == best else ("left" if votes["left"] >= votes["right"] else "right")
            continue
        free_left, free_right = _free_span(base, block.bbox, int(block.height * 3))
        if free_left < 0.5 * block.height <= 1.5 * block.height <= free_right:
            block.align = "left"
        elif free_right < 0.5 * block.height <= 1.5 * block.height <= free_left:
            block.align = "right"
        else:
            block.align = "center"


def _widen_for_text(base: Image.Image, block: TextBlock, translation: str,
                    target_lang: str, font_path: str | None) -> tuple[float, float, float, float]:
    """Grow the draw box sideways when the translation needs room.

    "剣" is one glyph wide; "Sword" at the same height is not.  The box grows
    only over plain background, never more than three line heights per side: the
    same amount on both sides for centred text, only to the right (left) for text
    aligned to the left (right).
    """
    x0, y0, x1, y1 = block.bbox
    height = max(1.0, y1 - y0)
    if "\n" in translation.strip():
        return block.bbox
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    font = load_font(max(8, int(height * 0.8)), target_lang, font_path, translation)
    extra = probe.textlength(translation.strip(), font=font) - (x1 - x0)
    if extra <= 0:
        return block.bbox
    free_left, free_right = _free_span(base, block.bbox, int(height * 3))
    if block.align == "left":
        grow = min(extra, free_right)
        return block.bbox if grow <= 0 else (x0, y0, x1 + grow, y1)
    if block.align == "right":
        grow = min(extra, free_left)
        return block.bbox if grow <= 0 else (x0 - grow, y0, x1, y1)
    grow = min(extra / 2.0, free_left, free_right)
    if grow <= 0:
        return block.bbox
    return (x0 - grow, y0, x1 + grow, y1)


def _draw_box(base: Image.Image, block: TextBlock, translation: str, target_lang: str,
              font_path: str | None) -> tuple[int, int, int, int, int, int]:
    """(left, top, right, bottom, pad_x, pad_y) of the area a translation is drawn in."""
    x0, y0, x1, y1 = _widen_for_text(base, block, translation, target_lang, font_path)
    pad_x = max(3, int(block.height * 0.10))
    pad_y = max(2, int(block.height * 0.12))
    left = max(0, int(math.floor(x0)) - pad_x)
    top = max(0, int(math.floor(y0)) - pad_y)
    right = min(base.width, int(math.ceil(x1)) + pad_x)
    bottom = min(base.height, int(math.ceil(y1)) + pad_y)
    return left, top, right, bottom, pad_x, pad_y


def _fit_size(base: Image.Image, block: TextBlock, translation: str, target_lang: str,
              font_path: str | None) -> int:
    """Font size the translation would be drawn at."""
    left, top, right, bottom, pad_x, pad_y = _draw_box(base, block, translation, target_lang, font_path)
    _font, _lines, size = _fit_text(
        translation, max(8, right - left - 2 * pad_x), max(8, bottom - top - 2 * pad_y),
        target_lang, font_path, block.max_size,
    )
    return size


def _natural_size(block: TextBlock) -> float:
    """Font size of the original text (one OCR line is about 1.18 font sizes tall)."""
    heights = sorted(line.height for line in block.lines) or [block.height]
    return max(8.0, heights[len(heights) // 2] / 1.18)


@dataclass
class _Paint:
    """A block ready to draw: where, in which colours, and the erased background."""
    block: TextBlock
    translation: str
    box: tuple[int, int, int, int, int, int]
    color: tuple[int, int, int, int]
    clean: Image.Image
    mask: Image.Image
    # Top-left corner of ``clean``/``mask`` in the image (the erase area is not the draw box).
    origin: tuple[int, int] = (0, 0)
    outline: tuple[int, int, int, int] | None = None


def _plan_block(base: Image.Image, block: TextBlock, translation: str, target_lang: str,
                font_path: str | None = None,
                avoid: list[tuple[float, float, float, float]] | None = None) -> _Paint | None:
    """Read colours and build the erased background from the untouched image.

    ``None`` when there is nothing to draw, or when no font here can draw the
    translation (boxes or letters in the wrong order would replace a readable
    original, IM11).
    """
    if not translation.strip():
        return None
    if font_for(translation, target_lang, font_path) is None or needs_layout_engine(translation):
        return None
    box = _draw_box(base, block, translation, target_lang, font_path)
    left, top, right, bottom, _pad_x, _pad_y = box
    if right <= left or bottom <= top:
        return None

    margin = _erase_margin(block)
    erase_left = max(0, int(math.floor(block.bbox[0])) - margin)
    erase_top = max(0, int(math.floor(block.bbox[1])) - margin)
    erase_right = min(base.width, int(math.ceil(block.bbox[2])) + margin)
    erase_bottom = min(base.height, int(math.ceil(block.bbox[3])) + margin)
    area = base.crop((erase_left, erase_top, erase_right, erase_bottom))
    ink = _ink_mask(area, block, (erase_left, erase_top), avoid or [])
    mask = Image.fromarray(ink.astype(np.uint8) * 255, "L")
    clean = _clean_crop(area, mask)

    crop = base.crop((left, top, right, bottom))
    strokes = np.asarray(_text_mask(crop, block, (left, top))) > 0
    background = _background_color(area if _transparent_crop(area) else crop)
    color, outline = _text_colors(crop, strokes, background)
    return _Paint(block, translation, box, color, clean, mask, (erase_left, erase_top), outline)


def _erase(base: Image.Image, plan: _Paint) -> None:
    """Paste only the erased pixels, so a neighbour's new text is never covered."""
    base.paste(plan.clean.convert(base.mode), plan.origin, plan.mask)


def _paint(base: Image.Image, plan: _Paint, target_lang: str, font_path: str | None = None) -> None:
    left, top, right, bottom, pad_x, pad_y = plan.box
    font, lines, _size = _fit_text(
        plan.translation,
        max(8, right - left - 2 * pad_x),
        max(8, bottom - top - 2 * pad_y),
        target_lang,
        font_path,
        plan.block.max_size,
    )
    if not lines:
        return
    size = int(getattr(font, "size", 12))
    stroke = max(1, int(round(size * 0.05))) if plan.outline else 0
    line_height = int(size * 1.18)
    total_height = line_height * len(lines)
    draw = ImageDraw.Draw(base)
    y = top + max(pad_y, (bottom - top - total_height) // 2)
    for line in lines:
        width = draw.textlength(line, font=font)
        if plan.block.align == "left":
            x = left + pad_x
        elif plan.block.align == "right":
            x = right - pad_x - width
        else:
            x = left + max(pad_x, (right - left - width) / 2)
        if stroke:
            draw.text((x, y), line, font=font, fill=plan.color, stroke_width=stroke,
                      stroke_fill=plan.outline)
        else:
            draw.text((x, y), line, font=font, fill=plan.color)
        y += line_height


def plan_blocks(base: Image.Image, blocks: list[TextBlock], target_lang: str,
                font_path: str | None = None) -> list[_Paint]:
    """The erase and drawing plan of every translated block, read from the untouched image."""
    plans = []
    for block in blocks:
        avoid = [other.bbox for other in blocks if other is not block]
        plan = _plan_block(base, block, block.translation, target_lang, font_path, avoid)
        if plan is not None:
            plans.append(plan)
    return plans


def draw_blocks(base: Image.Image, blocks: list[TextBlock], target_lang: str,
                font_path: str | None = None) -> list[TextBlock]:
    """Erase every original text first, then draw every translation.

    Rows of a dense legend sit a few pixels apart; drawing block by block let
    each erase wipe the text just drawn above it. Returns the translated blocks
    left as they were because no font here can draw them (IM11).
    """
    infer_alignment(base, blocks)
    plans = plan_blocks(base, blocks, target_lang, font_path)
    for plan in plans:
        _erase(base, plan)
    for plan in plans:
        _paint(base, plan, target_lang, font_path)
    drawn = {id(plan.block) for plan in plans}
    return [block for block in blocks if block.translation.strip() and id(block) not in drawn]


DECORATION_CHARS = "-–—~～"

# There is no built-in list of labels or of misread words: an entry of such a
# list only fits the game (and the target language) it came from, and the next
# game brings new ones.  A label is translated, in this order, by the overrides,
# the game's own text translations (translations.json, matched also in a
# normalized form), the profile's glossary and the translator, which is told
# that the lines come from OCR.  Below are only rules of the writing system,
# the same in every game; the misreadings of one game's font go in its profile
# (``ocr_fixes`` / ``ocr_whole_fixes``).

_KATAKANA = "ァ-ヺー"  # ァ..ヺ plus the long-vowel mark ー
# Katakana that never begin a word: whatever comes right before them belongs
# to the same katakana word.
_NON_INITIAL = "ッァィゥェォャュョヮ"
# Glyphs drawn like a katakana.  The OCR may pick the wrong twin; next to
# katakana it was the katakana.
_HIRAGANA_TWINS = {"へ": "ヘ", "べ": "ベ", "ぺ": "ペ"}
_KANJI_TWINS = {"口": "ロ", "工": "エ", "力": "カ", "夕": "タ", "卜": "ト", "二": "ニ", "八": "ハ"}
# What a "[" opening a "[...]" label is misread as.
_OPEN_BRACKET_TWINS = "！!|｜"


def fix_lookalikes(text: str) -> str:
    """Put back the katakana the OCR read as a glyph of the same shape.

    - 一 (kanji "one") between katakana is the long-vowel mark ー (モ一ド);
    - a kanji twin (口 工 力 夕 卜 二 八) before ー, ッ or a small kana is the
      katakana (力ード, 口ック): no word starts with those;
    - へ べ ぺ before ッ or a small katakana is the katakana (べッド); べ and ぺ
      are not particles, so next to any katakana they are the katakana too.
      へ next to katakana is often the particle (サーバーへアクセス) and stays.
    """
    text = re.sub(f"(?<=[{_KATAKANA}])一(?=[{_KATAKANA}])", "ー", text)
    text = re.sub(f"[{''.join(_KANJI_TWINS)}](?=[ー{_NON_INITIAL}])",
                  lambda match: _KANJI_TWINS[match.group()], text)
    text = re.sub(f"[{''.join(_HIRAGANA_TWINS)}](?=[{_NON_INITIAL}])",
                  lambda match: _HIRAGANA_TWINS[match.group()], text)
    text = re.sub(f"(?<=[{_KATAKANA}])[べぺ]|[べぺ](?=[{_KATAKANA}])",
                  lambda match: _HIRAGANA_TWINS[match.group()], text)
    return text


def fix_ocr_text(text: str, fixes: dict[str, str] | None = None,
                 whole_fixes: dict[str, str] | None = None) -> str:
    """Fix what the OCR misreads: the rules of the script, then the game's own fixes.

    ``fixes`` (substring -> right text) and ``whole_fixes`` (whole text -> right text)
    come from the game's profile.  A whole-text fix is only safe for the whole
    label (はし -> はい would break はしご), so it wins and ends the fixing.
    """
    whole = text.strip()
    if whole_fixes and whole in whole_fixes:
        return whole_fixes[whole]
    text = fix_lookalikes(text)
    for wrong, right in (fixes or {}).items():
        text = text.replace(wrong, right)
    stripped = text.strip()
    # A label in brackets whose "[" was read as "！" or "|": the "]" is still there.
    if (len(stripped) > 2 and stripped[0] in _OPEN_BRACKET_TWINS and stripped[-1] in "]］"
            and "[" not in stripped and "［" not in stripped):
        text = ("[" if stripped[-1] == "]" else "［") + stripped[1:]
    return text


def _glossary_key(text: str) -> str:
    """The form two readings of the same label share: no decorations, no spaces, no twin glyphs."""
    text = (text or "").strip().strip(DECORATION_CHARS + " 　")
    text = text.replace(" ", "").replace("　", "")
    return fix_lookalikes(text)


def _glossary_lookup(text: str, glossary: dict[str, str] | None = None) -> str:
    """Rendering of a label in the game's own glossary (the profile's), exact or nearly."""
    key = _glossary_key(text)
    if not key or not glossary:
        return ""
    glossary = {_glossary_key(term): value for term, value in glossary.items() if _glossary_key(term)}
    if key in glossary:
        return glossary[key]
    # Fuzzy matching only for real labels: with two characters almost anything
    # resembles an entry (音質/画像 used to become "Graphics Settings").
    if len(key) < 3:
        return ""
    matches = difflib.get_close_matches(key, glossary.keys(), n=1, cutoff=0.9)
    if matches:
        return glossary[matches[0]]
    return ""


def _decorations(text: str) -> tuple[str, str]:
    text = text.strip()
    leading = ""
    trailing = ""
    for char in text:
        if char in DECORATION_CHARS:
            leading += char
        else:
            break
    for char in reversed(text):
        if char in DECORATION_CHARS:
            trailing = char + trailing
        else:
            break
    return leading, trailing


def _apply_decorations(source: str, translation: str) -> str:
    if not translation.strip():
        return translation
    leading, trailing = _decorations(source)
    result = translation.strip()
    if leading and not result.startswith(leading):
        result = leading + " " + result
    if trailing and not result.rstrip().endswith(trailing):
        result = result.rstrip() + " " + trailing
    return result


def _accepts_context(translator) -> bool:
    """AI translators use ``context``; Google/Opus-MT translate line by line.

    The translator says so itself (``supports_context``): every backend takes
    the argument, only some do anything with it.
    """
    return bool(getattr(translator, "supports_context", False))


def image_context(blocks: list[TextBlock]) -> str:
    """Tell the model the lines are labels painted on one game screen."""
    labels = " | ".join(block.text.strip() for block in blocks if block.text.strip())
    return (
        "every line below is a short label painted on the SAME image of the game's "
        "user interface (a menu, button or status screen). Translate them as concise, "
        "consistent UI labels that make sense together; a person's name is "
        "romanized, not translated. The lines were read by OCR, so a character may "
        "have been misread as a similar-looking one: translate the word that was "
        "clearly meant. All labels on this image: " + labels
    )


def translate_blocks(blocks: list[TextBlock], translator, store, source_lang: str,
                     target_lang: str, overrides: dict[str, str] | None = None,
                     image_data: dict | None = None,
                     errors: list[str] | None = None) -> dict[str, str]:
    """Translate block texts, reusing the existing text store when possible.

    Order: the overrides, the game's text translations (exact, then in the
    normalized form of ``_glossary_key``), the profile's glossary, then the
    translator.  ``image_data`` is the profile's data (``profiles.image_data``):
    its OCR fixes and glossary.  The glossary is the user's, written in the
    profile's target language, so it counts for any target language.

    With ``errors`` (a list), a translator that fails does not raise: what it gave
    before failing (``exc.partial``) is used and the error goes in the list (IM3).
    """
    data = image_data or {}
    translations: dict[str, str] = {}
    known = store.translations() if store is not None else {}
    known_keys: dict[str, str] | None = None  # built on the first miss
    missing: list[TextBlock] = []
    for block in blocks:
        text = fix_ocr_text(block.text.strip(), data.get("ocr_fixes"), data.get("ocr_whole_fixes"))
        block.text = text
        if not text:
            continue
        # Manual overrides win over everything, including the text store.
        if overrides and text in overrides:
            translations[text] = _apply_decorations(text, overrides[text])
            continue
        exact = known.get(text)
        if not exact and known:
            # The same label as a game text, read with a decoration, a space or a twin glyph.
            if known_keys is None:
                known_keys = {}
                for source, target in known.items():
                    key = _glossary_key(source)
                    if key and (key not in known_keys or source.strip() == key):
                        known_keys[key] = target
            exact = known_keys.get(_glossary_key(text))
        if exact:
            translations[text] = _apply_decorations(text, exact)
            continue
        term = _glossary_lookup(text, data.get("glossary"))
        if term:
            translations[text] = _apply_decorations(text, term)
            continue
        missing.append(block)

    if missing and translator is not None:
        entries = [
            SimpleNamespace(id=str(index), source=block.text.strip(), max_chars=0)
            for index, block in enumerate(missing)
        ]
        kwargs = {"ignore_limit": True}
        if _accepts_context(translator):
            kwargs["context"] = image_context(blocks)
        try:
            result = translator.translate_all(entries, **kwargs)
        except Exception as exc:  # noqa: BLE001 - said in errors, or raised
            if errors is None:
                raise
            errors.append(str(exc) or type(exc).__name__)
            result = dict(getattr(exc, "partial", None) or {})
        for index, block in enumerate(missing):
            translated = result.get(str(index), "")
            if translated:
                translations[block.text.strip()] = _apply_decorations(block.text.strip(), translated)

    for block in blocks:
        block.translation = translations.get(block.text.strip(), "")
    return translations


# Below this share of the original font size a translation counts as crowded.
CROWDED_RATIO = 0.5

def shorten_crowded(base: Image.Image, blocks: list[TextBlock], translator,
                    target_lang: str, font_path: str | None = None) -> int:
    """Shorten translations that only fit by shrinking the font a lot.

    Dense screens (legends, status panels) leave little room, and a literal
    translation is often twice as long as the Japanese.  An AI translator is
    asked again for a version within a character budget.  Google and Opus-MT
    cannot follow a length limit, so for them the font shrinks.  There is no
    word list for any target language (IM25: the old English pass dropped
    "the"/"please" and only served English).  An AI version is kept only when
    it is drawn larger.  Returns how many blocks changed.
    """
    crowded: list[tuple[TextBlock, int]] = []
    changed: set[int] = set()
    for block in blocks:
        text = block.translation.strip()
        if not text:
            continue
        natural = _natural_size(block)
        size = _fit_size(base, block, text, target_lang, font_path)
        if size < CROWDED_RATIO * natural:
            # Area grows with the square of the font size.
            budget = int(len(block.translation) * (size / (0.85 * natural)) ** 2)
            crowded.append((block, max(4, budget)))

    if crowded and translator is not None and _accepts_context(translator):
        entries = [
            SimpleNamespace(id=str(index), source=block.text.strip(), max_chars=budget)
            for index, (block, budget) in enumerate(crowded)
        ]
        context = image_context(blocks) + (
            ". These labels are crowded on the image and the usual translation does not "
            "fit: keep each one within its 'max' characters. Use the shortest natural UI "
            "wording, drop filler words and abbreviate when needed; never add explanations."
        )
        try:
            result = translator.translate_all(entries, context=context)
        except Exception:  # noqa: BLE001 - keep the long translation
            result = {}
        for index, (block, _budget) in enumerate(crowded):
            candidate = (result.get(str(index)) or "").strip()
            if not candidate or len(candidate) >= len(block.translation):
                continue
            candidate = _apply_decorations(block.text.strip(), candidate)
            before = _fit_size(base, block, block.translation, target_lang, font_path)
            if _fit_size(base, block, candidate, target_lang, font_path) > before:
                block.translation = candidate
                changed.add(id(block))
    return len(changed)


class ImageProcessor:
    """Reusable OCR/translation pipeline for texture files."""

    def __init__(self, source_lang: str = "ja", target_lang: str = "en",
                 translator=None, store=None, threads: int = 2,
                 font_path: str | None = None, overrides: dict[str, str] | None = None,
                 logger=None, max_work_side: int = 2048, deep_work_side: int = 4096,
                 tile_min_side: int = 1000, image_data: dict | None = None):
        self.source_lang = source_lang or "ja"
        self.target_lang = target_lang or "en"
        self.translator = translator
        self.store = store
        self.threads = threads
        self.font_path = font_path
        self.overrides = overrides or {}
        self.image_data = image_data or {}
        self.logger = logger or (lambda _message: None)
        self.max_work_side = max_work_side
        # Deep scan only: OCR at up to 4K and, on large textures, a tiled pass
        # for small labels.  Several times slower, so it is opt-in per scan.
        self.deep_work_side = deep_work_side
        self.tile_min_side = tile_min_side
        self._triage: OcrEngine | None = None
        self._final: OcrEngine | None = None

    def _engines(self) -> tuple[OcrEngine, OcrEngine]:
        if self._triage is None:
            self._triage = OcrEngine("triage", self.source_lang, self.threads, logger=self.logger)
        if self._final is None:
            self._final = OcrEngine("final", self.source_lang, self.threads, logger=self.logger)
        return self._triage, self._final

    def triage(self, image: Image.Image) -> tuple[OcrResult, float, float]:
        """Cheap OCR; also returns the scale of the working copy it read.

        Boxes in the result are in the coordinates of the reduced copy: divide
        by ``sx``/``sy`` to map them back to ``image``.  Callers that merge the
        cheap pass with a full-resolution pass must do that first.
        """
        triage, _final = self._engines()
        work, sx, sy = downscale_for_ocr(image, self.max_work_side)
        return triage.read(work), sx, sy

    def process(self, path: str, output: str, *, force_final: bool = True,
                save_preview: bool = False, alpha_mode: str = "auto",
                target_size: tuple[int, int] | None = None, deep: bool = False,
                lines: list[OcrLine] | None = None, work_side: int = 0) -> ImageResult:
        """OCR, translate and draw one dump into *output*.

        With ``lines`` (the OCR lines a previous pass kept, in the coordinates of a
        copy whose longest side is ``work_side``) the OCR is skipped: only the
        translation and the drawing are done again (IM3, IM20).
        """
        image = load_image(path)
        if is_uniform_dump(image):
            return ImageResult(path, "", image.width, image.height,
                               skipped_reason="render target empty")
        if alpha_mode == "white_border" or (
            alpha_mode == "auto" and white_border_recommended(image)
        ):
            image = make_white_border_transparent(image)
        image.load()
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA")
        width, height = image.size
        side = int(work_side or (self.deep_work_side if deep else self.max_work_side))
        work, _sx, _sy = downscale_for_ocr(image, side)
        if work.size != image.size:
            self.logger(msg("log_img_downscale", width=work.width, height=work.height,
                            original_width=width, original_height=height))
        if lines is not None:
            found = list(lines)
            triage_count = len(found)
        else:
            triage, triage_sx, triage_sy = self.triage(work)
            if triage_sx != 1.0 or triage_sy != 1.0:
                # The cheap pass read a reduced copy; the final pass reads `work`.
                # Without this the two box scales mixed and the same label could be
                # drawn twice (or in the wrong place).
                triage.lines = [
                    _scale_line(item, 1.0 / triage_sx, 1.0 / triage_sy) for item in triage.lines
                ]
            # A deep scan does not trust an empty triage: small labels are exactly
            # what the cheap pass misses.
            if not triage.lines and not deep:
                reason = "blurry dump (mips not loaded)" if is_blurry_dump(image) else "no source text"
                return ImageResult(path, "", width, height, skipped_reason=reason, work_side=side)

            final = triage
            if force_final:
                _triage, final_engine = self._engines()
                final = final_engine.read(work)
                if final.lines:
                    final.lines = merge_lines(triage.lines, final.lines)
                else:
                    final = triage
                if deep and self.tile_min_side and max(work.size) >= self.tile_min_side:
                    before = len(final.lines)
                    final.lines = add_missing_lines(final.lines, tiled_lines(final_engine, work))
                    if len(final.lines) > before:
                        self.logger(msg("log_img_tiled", count=len(final.lines) - before))
            found = list(final.lines)
            triage_count = len(triage.lines)

        blocks = group_lines(found)
        if not blocks:
            # IM4: nothing to translate is an answer, not a failure to try again.
            return ImageResult(path, "", width, height, [], triage_count, len(found),
                               skipped_reason="no source text", lines=found, work_side=side)
        errors: list[str] = []
        translate_blocks(
            blocks, self.translator, self.store, self.source_lang, self.target_lang,
            self.overrides, self.image_data, errors=errors,
        )
        error = "; ".join(errors)
        if not any(block.translation for block in blocks):
            return ImageResult(
                path, "", width, height, blocks, triage_count, len(found),
                skipped_reason="translator unavailable" if error else "no translation",
                lines=found, work_side=side, translation_error=error,
            )

        shortened = shorten_crowded(work, blocks, self.translator, self.target_lang, self.font_path)
        if shortened:
            self.logger(msg("log_img_shortened", count=shortened))

        rendered_work = work.copy()
        undrawn = draw_blocks(rendered_work, blocks, self.target_lang, self.font_path)
        for block in undrawn:
            if needs_layout_engine(block.translation):
                self.logger(msg("log_img_kept_no_raqm", text=repr(block.text)))
            else:
                self.logger(msg("log_img_kept_no_font", text=repr(block.text)))
        rendered = _paste_scaled_blocks(image, work, rendered_work, blocks,
                                        self.target_lang, self.font_path)
        target_width, target_height = target_size or image.size
        target_width = max(1, int(target_width))
        target_height = max(1, int(target_height))
        if rendered.size != (target_width, target_height):
            rendered = rendered.resize((target_width, target_height), Image.Resampling.LANCZOS)

        save_png(rendered, output)
        if save_preview:
            save_png(_preview_pair(image, rendered), os.path.splitext(output)[0] + ".preview.png")
        missing = [block for block in blocks
                   if not block.translation and is_source_text(block.text, self.source_lang)]
        return ImageResult(
            path, output, target_width, target_height, blocks,
            triage_count, len(found), lines=found, work_side=side,
            incomplete=bool(missing), translation_error=error,
        )


def save_png(image: Image.Image, path: str) -> None:
    """Write *path* whole or not at all (IM24): the game may import it at any moment."""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(folder, exist_ok=True)
    temporary = os.path.join(folder, f".{os.path.basename(path)}.{os.getpid()}.tmp")
    try:
        image.save(temporary, format="PNG")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def summarize(result: ImageResult) -> dict:
    return {
        "source": result.source,
        "output": result.output,
        "width": result.width,
        "height": result.height,
        "triage_lines": result.triage_lines,
        "final_lines": result.final_lines,
        "skipped_reason": result.skipped_reason,
        "lines": lines_to_data(result.lines),
        "work_side": result.work_side,
        "incomplete": result.incomplete,
        "translation_error": result.translation_error,
        "blocks": [
            {
                "text": block.text,
                "translation": block.translation,
                "bbox": [round(value, 1) for value in block.bbox],
            }
            for block in result.blocks
        ],
    }
