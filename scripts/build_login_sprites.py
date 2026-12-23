#!/usr/bin/env python3
"""从 dafeiyu-lite 桌宠透明 VP9 WebM 抽帧并打包登录页透明 WebP 精灵表。"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


# (源文件名, 输出文件名, 采样帧数, 有效动作起始比例, 有效动作结束比例)
# 注：dsh-pet 动作视频首尾常带回正待机缓冲帧，截取中段纯动作循环可保证无缝跑步/漂浮。
DEFAULT_SPECS = (
    ("move_run.webm", "sprite_run.webp", 12, 0.14, 0.62),
    ("idle_breathe.webm", "sprite_idle.webp", 12, 0.0, 0.96),
    ("move_float.webm", "sprite_float.webp", 12, 0.14, 0.72),
)


def _resolve_ffmpeg() -> str:
    """优先使用系统 PATH 中的 ffmpeg，缺失时回退到 imageio-ffmpeg 内置二进制。"""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as exc:
        raise RuntimeError("未找到 ffmpeg，请安装系统 ffmpeg 或 imageio-ffmpeg") from exc


def extract_frames_vp9_alpha(src_webm: Path, out_dir: Path) -> list[Path]:
    """显式指定 libvpx-vp9 解码器提取带 Alpha 通道的 RGBA PNG 序列。"""
    pattern = out_dir / "frame_%04d.png"
    cmd = [
        _resolve_ffmpeg(),
        "-y",
        "-v",
        "error",
        "-c:v",
        "libvpx-vp9",
        "-i",
        str(src_webm),
        "-pix_fmt",
        "rgba",
        str(pattern),
    ]
    subprocess.run(cmd, check=True)
    frames = sorted(out_dir.glob("frame_*.png"))
    if not frames:
        raise RuntimeError(f"未能从 {src_webm} 提取任何帧")
    return frames


def sample_range(items: list[Path], count: int, start_ratio: float, end_ratio: float) -> list[Path]:
    total = len(items)
    lo = max(0, min(total - 1, int(round(total * start_ratio))))
    hi = max(lo + 1, min(total, int(round(total * end_ratio))))
    window = items[lo:hi]
    if len(window) <= count:
        return window
    return [window[int(i * len(window) / count)] for i in range(count)]


def clean_alpha_noise(img: Image.Image, floor: int = 8) -> Image.Image:
    """清除 VP9 压缩在透明边缘产生的极低透明度噪点。"""
    r, g, b, a = img.split()
    a_clean = a.point(lambda v: 0 if v <= floor else v)
    return Image.merge("RGBA", (r, g, b, a_clean))


def build_sprite_sheet(
    src_webm: Path,
    dst_webp: Path,
    frame_count: int = 12,
    start_ratio: float = 0.0,
    end_ratio: float = 1.0,
    target_height: int = 216,
    quality: int = 78,
) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        all_frames = extract_frames_vp9_alpha(src_webm, tmp_dir)
        chosen = sample_range(all_frames, frame_count, start_ratio, end_ratio)
        images = [clean_alpha_noise(Image.open(p).convert("RGBA")) for p in chosen]

        # 使用 alpha > 16 阈值计算所有采样帧的联合非透明外接框，确保紧贴角色且脚底绝对对齐
        min_x, min_y = images[0].width, images[0].height
        max_x, max_y = 0, 0
        has_transparent = False
        for img in images:
            alpha = img.getchannel("A")
            if alpha.getextrema()[0] == 0:
                has_transparent = True
            bbox = alpha.point(lambda v: 255 if v > 16 else 0).getbbox()
            if bbox:
                min_x = min(min_x, bbox[0])
                min_y = min(min_y, bbox[1])
                max_x = max(max_x, bbox[2])
                max_y = max(max_y, bbox[3])

        if not has_transparent:
            raise RuntimeError(f"{src_webm.name} 解码后未检测到透明像素，请检查 libvpx-vp9 解码器")
        if max_x <= min_x or max_y <= min_y:
            raise RuntimeError(f"{src_webm.name} 非透明区域为空")

        pad = 6
        crop_box = (
            max(0, min_x - pad),
            max(0, min_y - pad),
            min(images[0].width, max_x + pad),
            min(images[0].height, max_y + pad),
        )
        crop_w = crop_box[2] - crop_box[0]
        crop_h = crop_box[3] - crop_box[1]
        scale = target_height / crop_h
        frame_w = max(2, int(round(crop_w * scale)))
        frame_h = target_height

        sheet = Image.new("RGBA", (frame_w * len(images), frame_h), (0, 0, 0, 0))
        for idx, img in enumerate(images):
            cropped = img.crop(crop_box)
            resized = cropped.resize((frame_w, frame_h), Image.Resampling.LANCZOS)
            sheet.paste(resized, (idx * frame_w, 0))

        dst_webp.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(dst_webp, "WEBP", quality=quality, method=6, exact=False)
        return {
            "source": src_webm.name,
            "output": dst_webp.name,
            "source_frames": len(all_frames),
            "frames": len(images),
            "frame_w": frame_w,
            "frame_h": frame_h,
            "sheet_w": sheet.width,
            "sheet_h": sheet.height,
            "bytes": dst_webp.stat().st_size,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="构建大肥鱼登录页透明 WebP 精灵表")
    parser.add_argument("--pet-dir", type=Path, default=Path("dafeiyu_lite/web_assets/pet"))
    parser.add_argument("--out-dir", type=Path, default=Path("dafeiyu_lite/web_assets"))
    parser.add_argument("--height", type=int, default=216)
    parser.add_argument("--quality", type=int, default=78)
    args = parser.parse_args()

    results = []
    for src_name, dst_name, count, start_r, end_r in DEFAULT_SPECS:
        meta = build_sprite_sheet(
            args.pet_dir / src_name,
            args.out_dir / dst_name,
            frame_count=count,
            start_ratio=start_r,
            end_ratio=end_r,
            target_height=args.height,
            quality=args.quality,
        )
        results.append(meta)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
