"""把静态图片或动图预处理为视觉模型可用的 JPEG 帧。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from io import BytesIO

from PIL import Image

from qq_bot.video.types import VideoFrame

_MAX_DECODE_FRAMES = 240
_DEFAULT_FRAME_MS = 100
_SIGNATURE_SIZE = (32, 32)
_JPEG_QUALITY = 88
_CHANGE_THRESHOLD = 0.06
_PEAK_CHANGE_THRESHOLD = 0.30
_MIN_COMPLEX_FRAMES = 3


@dataclass(frozen=True)
class PreparedMedia:
    """预处理后的媒体信息。``frames`` 始终是 JPEG，原始字节由调用方保留。"""

    mime: str
    width: int
    height: int
    frame_count: int
    duration_ms: int
    frames: list[VideoFrame]


def _actual_mime(image: Image.Image) -> str:
    fmt = (image.format or "").upper()
    if fmt and fmt in Image.MIME:
        return Image.MIME[fmt]
    fallback = {
        "GIF": "image/gif",
        "WEBP": "image/webp",
        "PNG": "image/png",
        "JPEG": "image/jpeg",
        "MPO": "image/jpeg",
        "BMP": "image/bmp",
        "TIFF": "image/tiff",
        "AVIF": "image/avif",
    }
    return fallback.get(fmt, "image/jpeg")


def _target_size(width: int, height: int, frame_width: int) -> tuple[int, int]:
    """限制最长边且绝不放大；竖图/横图使用同一像素预算。"""
    width = max(1, int(width or 1))
    height = max(1, int(height or 1))
    limit = max(1, int(frame_width or 1))
    longest = max(width, height)
    if longest <= limit:
        return width, height
    scale = limit / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def _to_rgb(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """转成 RGB；透明区域铺白底，再按目标尺寸缩放。"""
    has_alpha = image.mode in {"RGBA", "LA", "PA"} or (
        "transparency" in image.info and image.mode != "RGB"
    )
    if has_alpha:
        rgba = image.convert("RGBA")
        if rgba.size != size:
            rgba = rgba.resize(size, Image.Resampling.LANCZOS)
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background

    rgb = image.convert("RGB")
    if rgb.size != size:
        rgb = rgb.resize(size, Image.Resampling.LANCZOS)
    return rgb


def _encode_jpeg(rgb: Image.Image) -> bytes:
    buffer = BytesIO()
    rgb.save(buffer, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def _signature(rgb: Image.Image) -> bytes:
    return rgb.convert("L").resize(_SIGNATURE_SIZE, Image.Resampling.BILINEAR).tobytes()


def _visual_diff(left: bytes, right: bytes) -> float:
    if not left or len(left) != len(right):
        return 0.0
    total = sum(abs(a - b) for a, b in zip(left, right, strict=True))
    return total / (len(left) * 255.0)


def _frame_duration_ms(image: Image.Image, fallback: int) -> int:
    raw = image.info.get("duration", fallback)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = float(fallback)
    if not math.isfinite(value) or value <= 0:
        value = float(_DEFAULT_FRAME_MS)
    return max(1, round(value))


def _candidate_indices(total_frames: int) -> tuple[list[int], bool]:
    if total_frames <= _MAX_DECODE_FRAMES:
        return list(range(total_frames)), False
    count = _MAX_DECODE_FRAMES
    indices = [round(i * (total_frames - 1) / (count - 1)) for i in range(count)]
    return list(dict.fromkeys(indices)), True


def _is_complex(signatures: list[bytes], default_frames: int) -> bool:
    if len(signatures) < _MIN_COMPLEX_FRAMES:
        return False
    diffs = [
        _visual_diff(signatures[i], signatures[i + 1])
        for i in range(len(signatures) - 1)
    ]
    significant = sum(diff >= _CHANGE_THRESHOLD for diff in diffs)
    peak = max(diffs, default=0.0)
    return (
        significant >= max(_MIN_COMPLEX_FRAMES, default_frames - 1)
        or peak >= _PEAK_CHANGE_THRESHOLD
    )


def _choose_indices(
    starts_ms: list[int],
    signatures: list[bytes],
    *,
    default_frames: int,
    max_frames: int,
    total_duration_ms: int,
) -> list[int]:
    """保留首尾，再按时间间隔与画面变化联合挑选代表帧。"""
    count = len(starts_ms)
    if count <= 1:
        return [0]

    max_allowed = max(1, int(max_frames))
    if max_allowed == 1:
        return [0]
    default_allowed = min(max(1, int(default_frames)), max_allowed)
    target = (
        max_allowed if _is_complex(signatures, default_allowed) else default_allowed
    )
    target = min(count, max(target, min(2, count)))
    if target >= count:
        return list(range(count))

    selected = [0, count - 1]
    duration = max(1, int(total_duration_ms))
    while len(selected) < target:
        best_index = -1
        best_score = -1.0
        for index in range(1, count - 1):
            if index in selected:
                continue
            time_distance = min(
                abs(starts_ms[index] - starts_ms[other]) / duration
                for other in selected
            )
            visual_distance = min(
                _visual_diff(signatures[index], signatures[other]) for other in selected
            )
            score = 0.65 * time_distance + 0.35 * visual_distance
            if score > best_score:
                best_score = score
                best_index = index
        if best_index < 0:
            break
        selected.append(best_index)
    return sorted(selected)


def prepare_media(
    data: bytes,
    *,
    default_frames: int = 4,
    max_frames: int = 8,
    frame_width: int = 768,
) -> PreparedMedia:
    """读取图片/动图并生成 JPEG 帧，不修改调用方持有的原始字节。

    - MIME 与动画帧数以 Pillow 实际解析结果为准（GIF/WebP/APNG）；
    - 静态图只生成 1 张 JPEG；
    - 动图按真实每帧时长计算一个循环的总时长，保留首尾并挑选时间/变化代表帧；
    - 尺寸只缩小不放大，透明区域铺白底，处理帧数有上限。
    """
    with Image.open(BytesIO(data)) as image:
        mime = _actual_mime(image)
        source_width, source_height = image.size
        width, height = _target_size(source_width, source_height, frame_width)

        animated = bool(getattr(image, "is_animated", False))
        raw_frames = int(getattr(image, "n_frames", 1) or 1)
        total_frames = max(1, raw_frames)

        if not animated or total_frames <= 1:
            image.seek(0)
            rgb = _to_rgb(image, (width, height))
            return PreparedMedia(
                mime=mime,
                width=width,
                height=height,
                frame_count=1,
                duration_ms=0,
                frames=[VideoFrame(timestamp=0.0, jpeg=_encode_jpeg(rgb))],
            )

        indices, estimated_timing = _candidate_indices(total_frames)
        jpegs: list[bytes] = []
        signatures: list[bytes] = []
        durations: list[int] = []
        last_duration = _DEFAULT_FRAME_MS
        for index in indices:
            image.seek(index)
            duration = _frame_duration_ms(image, last_duration)
            last_duration = duration
            durations.append(duration)
            rgb = _to_rgb(image, (width, height))
            signatures.append(_signature(rgb))
            jpegs.append(_encode_jpeg(rgb))

        if estimated_timing:
            # 超长动画只解码均匀抽样的有限帧；总时长按样本均值估计。
            average = sum(durations) / max(1, len(durations))
            duration_ms = max(1, round(average * total_frames))
            starts_ms = [
                round(index * duration_ms / max(1, total_frames)) for index in indices
            ]
        else:
            duration_ms = sum(durations)
            starts_ms = []
            elapsed = 0
            for duration in durations:
                starts_ms.append(elapsed)
                elapsed += duration

        selected = _choose_indices(
            starts_ms,
            signatures,
            default_frames=default_frames,
            max_frames=max_frames,
            total_duration_ms=duration_ms,
        )
        frames = [
            VideoFrame(timestamp=starts_ms[index] / 1000.0, jpeg=jpegs[index])
            for index in selected
        ]
        return PreparedMedia(
            mime=mime,
            width=width,
            height=height,
            frame_count=total_frames,
            duration_ms=duration_ms,
            frames=frames,
        )
