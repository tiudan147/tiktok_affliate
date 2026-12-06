"""Modular Chinese on-screen text detector for filtering burned-in captions.

Isolated behind `video_filter.reject_chinese_text` so it can be cleanly disabled
or removed once downstream editing supports text removal/inpainting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


@dataclass(slots=True)
class ChineseTextCheckResult:
    """Inspection summary for burned-in Chinese text on sampled video frames."""

    has_chinese_text: bool
    sampled_frames: int = 0
    frames_with_text: int = 0
    total_cjk_chars: int = 0
    max_frame_cjk_chars: int = 0
    sample_texts: list[str] = field(default_factory=list)
    error: str = ""


def extract_cjk_chars(text: str) -> str:
    """Return only CJK Han ideographs found in `text`."""
    if not text:
        return ""
    return "".join(_CJK_CHAR_RE.findall(text))


def evaluate_ocr_frame_detections(
    detections: list[tuple[str, float]],
    *,
    min_confidence: float = 0.55,
) -> tuple[int, list[str]]:
    """Count confident CJK characters and snippets from a single frame's OCR detections."""
    cjk_count = 0
    snippets: list[str] = []
    for text, conf in detections:
        if conf < min_confidence:
            continue
        cjk_only = extract_cjk_chars(text)
        if not cjk_only:
            continue
        cjk_count += len(cjk_only)
        clean = text.strip()
        if clean:
            snippets.append(clean)
    return cjk_count, snippets


def decide_chinese_text_detected(
    frame_cjk_counts: list[int],
    *,
    min_chars_per_frame: int = 3,
    min_frames: int = 2,
) -> tuple[bool, int, int, int]:
    """Decide whether sampled frames indicate burned-in Chinese text overlays.

    Triggers if either `frames_with_text >= min_frames` (each >= `min_chars_per_frame`)
    or a single frame carries a strong title/caption (`>= max(6, min_chars_per_frame * 2)`).
    """
    char_floor = max(1, min_chars_per_frame)
    frame_floor = max(1, min_frames)
    single_frame_burst = max(6, char_floor * 2)

    frames_with_text = sum(1 for c in frame_cjk_counts if c >= char_floor)
    total_cjk = sum(frame_cjk_counts)
    max_cjk = max(frame_cjk_counts, default=0)

    detected = frames_with_text >= frame_floor or max_cjk >= single_frame_burst
    return detected, frames_with_text, total_cjk, max_cjk


class ChineseTextDetector:
    """Lazy-initialized RapidOCR detector over evenly sampled video frames."""

    def __init__(
        self,
        *,
        sample_frames: int = 5,
        min_chars: int = 3,
        min_frames: int = 2,
        min_confidence: float = 0.55,
        ocr_engine: Any | None = None,
    ) -> None:
        self.sample_frames = max(1, int(sample_frames))
        self.min_chars = max(1, int(min_chars))
        self.min_frames = max(1, int(min_frames))
        self.min_confidence = float(min_confidence)
        self._ocr_engine = ocr_engine

    def _get_ocr_engine(self) -> Any:
        if self._ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._ocr_engine = RapidOCR()
        return self._ocr_engine

    def _sample_video_frames(self, video_path: Path) -> list[Any]:
        import cv2

        cap = cv2.VideoCapture(str(video_path))
        frames: list[Any] = []
        try:
            if not cap.isOpened():
                return frames
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total_frames > 1:
                if self.sample_frames == 1:
                    indices = [total_frames // 2]
                else:
                    indices = sorted(
                        {
                            min(
                                total_frames - 1,
                                max(
                                    0,
                                    int(
                                        total_frames
                                        * (0.10 + 0.80 * i / (self.sample_frames - 1))
                                    ),
                                ),
                            )
                            for i in range(self.sample_frames)
                        }
                    )
                for idx in indices:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        frames.append(frame)
            else:
                while len(frames) < self.sample_frames:
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        break
                    frames.append(frame)
        finally:
            cap.release()
        return frames

    def inspect_video(self, video_path: Path) -> ChineseTextCheckResult:
        """Sample frames from `video_path` and report whether burned-in Chinese text exists."""
        if not video_path.exists() or not video_path.is_file():
            return ChineseTextCheckResult(has_chinese_text=False, error="file_not_found")

        try:
            frames = self._sample_video_frames(video_path)
        except Exception as exc:
            return ChineseTextCheckResult(has_chinese_text=False, error=f"decode_error:{exc}")

        if not frames:
            return ChineseTextCheckResult(has_chinese_text=False, sampled_frames=0)

        try:
            engine = self._get_ocr_engine()
        except Exception as exc:
            return ChineseTextCheckResult(
                has_chinese_text=False,
                sampled_frames=len(frames),
                error=f"ocr_init_error:{exc}",
            )

        frame_counts: list[int] = []
        collected_snippets: list[str] = []
        for frame in frames:
            try:
                raw_result, _ = engine(frame)
            except Exception as exc:
                return ChineseTextCheckResult(
                    has_chinese_text=False,
                    sampled_frames=len(frames),
                    error=f"ocr_run_error:{exc}",
                )
            parsed: list[tuple[str, float]] = []
            if raw_result:
                for item in raw_result:
                    if not isinstance(item, (list, tuple)) or len(item) < 3:
                        continue
                    text = str(item[1] or "")
                    try:
                        conf = float(item[2])
                    except (TypeError, ValueError):
                        conf = 0.0
                    parsed.append((text, conf))
            cjk_cnt, snippets = evaluate_ocr_frame_detections(
                parsed, min_confidence=self.min_confidence
            )
            frame_counts.append(cjk_cnt)
            for sn in snippets:
                if sn not in collected_snippets and len(collected_snippets) < 6:
                    collected_snippets.append(sn)

        detected, frames_with_text, total_cjk, max_cjk = decide_chinese_text_detected(
            frame_counts,
            min_chars_per_frame=self.min_chars,
            min_frames=self.min_frames,
        )
        return ChineseTextCheckResult(
            has_chinese_text=detected,
            sampled_frames=len(frames),
            frames_with_text=frames_with_text,
            total_cjk_chars=total_cjk,
            max_frame_cjk_chars=max_cjk,
            sample_texts=collected_snippets,
        )
