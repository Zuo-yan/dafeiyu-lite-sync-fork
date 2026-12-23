"""Recolor the right-side courtyard pond in login_bg_courtyard.webp into creamy milk.

Source image is the v0.5.14 courtyard background (`login_bg_courtyard.webp`, git `28c42a6`).
Only pixels inside the right-pond ROI ellipse are modified; all pixels outside the
ROI ellipse stay bit-identical in the composited RGB buffer before WebP encoding.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


def rgb_to_hsv_arrays(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Convert uint8/float RGB [0..255] array to (hue_deg, sat_01, val_01)."""
    arr = rgb.astype(np.float32) / 255.0
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    hue = np.zeros_like(cmax)
    nonzero = delta > 1e-6
    mask_r = nonzero & (cmax == r)
    mask_g = nonzero & (cmax == g)
    mask_b = nonzero & (cmax == b)

    hue[mask_r] = (60.0 * ((g[mask_r] - b[mask_r]) / delta[mask_r])) % 360.0
    hue[mask_g] = 60.0 * ((b[mask_g] - r[mask_g]) / delta[mask_g] + 2.0)
    hue[mask_b] = 60.0 * ((r[mask_b] - g[mask_b]) / delta[mask_b] + 4.0)

    sat = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0)
    val = cmax
    return hue, sat, val


def build_milk_pond(
    src_path: Path,
    out_path: Path,
    preview_path: Path | None = None,
    quality: int = 78,
) -> tuple[int, int]:
    """Recolor the right-side pond into opaque creamy milk and save WebP."""
    orig_img = Image.open(src_path).convert("RGB")
    w, h = orig_img.size
    orig_u8 = np.asarray(orig_img, dtype=np.uint8)
    orig_f = orig_u8.astype(np.float32)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = 0.84 * w, 0.652 * h
    rx, ry = 0.155 * w, 0.205 * h
    dist = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2
    in_roi = dist <= 1.0

    hue, sat, val = rgb_to_hsv_arrays(orig_f)
    r, g, b = orig_f[..., 0], orig_f[..., 1], orig_f[..., 2]
    water_hsv = (hue >= 136.0) & (hue <= 232.0) & (sat >= 0.09) & (val >= 0.18)
    water_rgb = (b > r + 14.0) & (g > r + 6.0) & (hue >= 132.0)
    water_mask = (water_hsv | water_rgb) & in_roi

    mask_u8 = (water_mask.astype(np.uint8)) * 255
    mask_img = Image.fromarray(mask_u8, mode="L")
    # Close tiny bright caustic specular holes, then open isolated noise
    closed = mask_img.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    cleaned = closed.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    blurred = cleaned.filter(ImageFilter.GaussianBlur(radius=2.0))

    alpha = np.asarray(blurred, dtype=np.float32) / 255.0
    roi_falloff = np.where(in_roi, np.clip((1.0 - np.sqrt(np.maximum(dist, 0.0))) / 0.10, 0.0, 1.0), 0.0)
    alpha *= roi_falloff
    alpha[~in_roi] = 0.0

    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sample_pixels = lum[water_mask]
    if sample_pixels.size == 0:
        raise RuntimeError("No right-pond water pixels matched the mask")
    p5, p98 = np.percentile(sample_pixels, [5.0, 98.0])
    lum_norm = np.clip((lum - p5) / max(1e-5, float(p98 - p5)), 0.0, 1.0)
    t = (lum_norm ** 0.78)[..., None]

    shadow = np.array([222.0, 208.0, 188.0], dtype=np.float32)
    cream = np.array([254.0, 249.0, 240.0], dtype=np.float32)
    milk_rgb = shadow * (1.0 - t) + cream * t

    blend = (alpha * 0.96)[..., None]
    out_f = orig_f * (1.0 - blend) + milk_rgb * blend
    out_u8 = np.clip(np.rint(out_f), 0, 255).astype(np.uint8)
    out_u8[~in_roi] = orig_u8[~in_roi]

    max_outside_diff = int(
        np.max(np.abs(out_u8[~in_roi].astype(np.int16) - orig_u8[~in_roi].astype(np.int16)))
    )
    assert max_outside_diff == 0, f"Pixels outside ROI changed: max diff = {max_outside_diff}"

    out_img = Image.fromarray(out_u8, mode="RGB")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(out_path, format="WEBP", quality=quality, method=6)

    if preview_path is not None:
        x0, x1 = int(0.66 * w), int(0.99 * w)
        y0, y1 = int(0.43 * h), int(0.88 * h)
        before_crop = orig_img.crop((x0, y0, x1, y1))
        after_crop = out_img.crop((x0, y0, x1, y1))
        cw, ch = before_crop.size
        side = Image.new("RGB", (cw * 2 + 8, ch), (245, 240, 232))
        side.paste(before_crop, (0, 0))
        side.paste(after_crop, (cw + 8, 0))
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        side.save(preview_path, format="PNG")

    return int(water_mask.sum()), out_path.stat().st_size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True, help="Source courtyard WebP path")
    parser.add_argument("--out", type=Path, required=True, help="Output courtyard WebP path")
    parser.add_argument("--preview", type=Path, default=None, help="Optional side-by-side preview PNG")
    parser.add_argument("--quality", type=int, default=78, help="WebP quality (default: 78)")
    args = parser.parse_args()

    masked_count, out_bytes = build_milk_pond(args.src, args.out, args.preview, quality=args.quality)
    print(f"masked_pixels={masked_count} output_bytes={out_bytes} ({out_bytes / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
