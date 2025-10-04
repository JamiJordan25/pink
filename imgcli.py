#!/usr/bin/env python3
"""
imgcli.py - A small, dependency-light image utility CLI.

Features:
- list: List image files in a directory (default: ./img)
- info: Show basic metadata for images
- thumbnail: Generate thumbnails into an output directory
- convert: Convert image format with optional resize
- optimize: Re-save images with format-appropriate optimization

Requires: Pillow
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageOps, ExifTags
except Exception as exc:  # pragma: no cover
    print("ERROR: Pillow is not installed. Run: pip install Pillow", file=sys.stderr)
    raise

SUPPORTED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".tif",
}


def is_image_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS


def iter_images_from_directory(directory: Path, recursive: bool) -> Iterator[Path]:
    if recursive:
        for path in directory.rglob("*"):
            if is_image_file(path):
                yield path
    else:
        for path in directory.glob("*"):
            if is_image_file(path):
                yield path


def iter_images(inputs: Sequence[Path], directory: Optional[Path], recursive: bool) -> List[Path]:
    images: List[Path] = []

    if inputs:
        for path in inputs:
            if path.is_dir():
                images.extend(list(iter_images_from_directory(path, recursive)))
            elif is_image_file(path):
                images.append(path)
            else:
                # Skip non-image files silently
                pass
    elif directory is not None:
        if directory.exists():
            images.extend(list(iter_images_from_directory(directory, recursive)))

    # De-duplicate while keeping order
    seen = set()
    unique_images: List[Path] = []
    for img in images:
        if img not in seen:
            seen.add(img)
            unique_images.append(img)

    return unique_images


def parse_size(size_str: str) -> Tuple[int, int]:
    try:
        w_str, h_str = size_str.lower().split("x", 1)
        width = int(w_str)
        height = int(h_str)
        if width <= 0 or height <= 0:
            raise ValueError
        return width, height
    except Exception as exc:  # noqa: F841
        raise argparse.ArgumentTypeError("Size must be like WIDTHxHEIGHT, e.g. 256x256")


def ensure_directory(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)


def format_info_line(path: Path, im: Image.Image) -> str:
    try:
        format_name = im.format or path.suffix.upper().lstrip(".")
    except Exception:
        format_name = path.suffix.upper().lstrip(".")
    return f"{path} | {format_name} {im.size[0]}x{im.size[1]} | mode={im.mode}"


def command_list(args: argparse.Namespace) -> int:
    directory = Path(args.dir) if args.dir else Path("img")
    recursive: bool = bool(args.recursive)

    if not directory.exists():
        print(f"No such directory: {directory}", file=sys.stderr)
        return 1

    images = iter_images([], directory, recursive)
    if not images:
        print("No images found.")
        return 0

    for path in images:
        print(path)
    print(f"\nFound {len(images)} image(s).")
    return 0


def read_exif_dict(im: Image.Image) -> dict:
    exif_data = {}
    try:
        raw_exif = im.getexif()
        if raw_exif:
            for key, value in raw_exif.items():
                tag = ExifTags.TAGS.get(key, str(key))
                exif_data[tag] = value
    except Exception:
        pass
    return exif_data


def command_info(args: argparse.Namespace) -> int:
    inputs = [Path(p) for p in (args.paths or [])]
    directory = Path(args.dir) if args.dir else None
    recursive: bool = bool(args.recursive)

    images = iter_images(inputs, directory, recursive)
    if not images:
        print("No images found.")
        return 0

    for path in images:
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                info_line = format_info_line(path, im)
                print(info_line)
                if args.verbose:
                    exif = read_exif_dict(im)
                    if exif:
                        print("  EXIF:")
                        for k, v in list(exif.items())[:20]:  # limit
                            print(f"    {k}: {v}")
        except Exception as exc:
            print(f"Failed to read {path}: {exc}", file=sys.stderr)

    return 0


def compute_resize_dimensions(
    width: int, height: int, max_width: Optional[int], max_height: Optional[int]
) -> Tuple[int, int]:
    if max_width is None and max_height is None:
        return width, height

    aspect = width / height if height else 1.0

    # Constrain by width if specified
    if max_width is not None and width > max_width:
        width = max_width
        height = int(round(width / aspect))

    # Constrain by height if specified (apply after width)
    if max_height is not None and height > max_height:
        height = max_height
        width = int(round(height * aspect))

    return max(1, width), max(1, height)


def save_image(
    im: Image.Image,
    output_path: Path,
    target_format: Optional[str],
    quality: Optional[int],
    optimize: bool,
    keep_metadata: bool,
) -> None:
    params = {}

    # Copy EXIF if requested and available
    exif_bytes = None
    try:
        if keep_metadata:
            exif = im.getexif()
            if exif:
                exif_bytes = exif.tobytes()
    except Exception:
        exif_bytes = None

    format_upper = (target_format or (im.format or "")).upper()

    if format_upper in {"JPG", "JPEG"}:
        params.update({
            "format": "JPEG",
            "quality": 95 if quality is None else int(quality),
            "optimize": optimize,
            "progressive": True,
        })
        if exif_bytes:
            params["exif"] = exif_bytes
    elif format_upper == "PNG":
        params.update({
            "format": "PNG",
            "optimize": optimize,
            "compress_level": 9 if optimize else 6,
        })
    elif format_upper == "WEBP":
        params.update({
            "format": "WEBP",
            "quality": 90 if quality is None else int(quality),
            "method": 6 if optimize else 4,
        })
    else:
        # Default: reuse original format if present; otherwise fall back to PNG
        fallback_format = im.format or "PNG"
        params.update({"format": fallback_format})

    ensure_directory(output_path.parent)
    im.save(output_path, **params)


def build_output_path(
    input_path: Path,
    output_dir: Optional[Path],
    new_extension: Optional[str],
    add_suffix: Optional[str] = None,
) -> Path:
    base_dir = output_dir if output_dir else input_path.parent
    stem = input_path.stem
    if add_suffix:
        stem = f"{stem}{add_suffix}"
    if new_extension:
        ext = new_extension if new_extension.startswith(".") else f".{new_extension}"
    else:
        ext = input_path.suffix
    return base_dir / f"{stem}{ext}"


def process_convert_like(
    images: Sequence[Path],
    output_dir: Optional[Path],
    target_format: Optional[str],
    max_width: Optional[int],
    max_height: Optional[int],
    quality: Optional[int],
    overwrite: bool,
    optimize_flag: bool,
    keep_metadata: bool,
    add_suffix: Optional[str],
) -> int:
    converted = 0
    errors = 0

    ext_map = {"JPEG": ".jpg", "JPG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
    new_ext = None
    if target_format:
        upper = target_format.upper()
        new_ext = ext_map.get(upper, f".{upper.lower()}")

    for path in images:
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                width, height = im.size
                new_w, new_h = compute_resize_dimensions(width, height, max_width, max_height)
                if (new_w, new_h) != (width, height):
                    im = im.resize((new_w, new_h), Image.LANCZOS)

                out_path = build_output_path(
                    input_path=path,
                    output_dir=output_dir,
                    new_extension=new_ext,
                    add_suffix=add_suffix,
                )
                if out_path.exists() and not overwrite:
                    print(f"Skip (exists): {out_path}")
                    continue

                save_image(
                    im=im,
                    output_path=out_path,
                    target_format=target_format,
                    quality=quality,
                    optimize=optimize_flag,
                    keep_metadata=keep_metadata,
                )
                print(f"Wrote: {out_path}")
                converted += 1
        except Exception as exc:
            print(f"Failed: {path} -> {exc}", file=sys.stderr)
            errors += 1

    print(f"Done. {converted} file(s) written, {errors} error(s).")
    return 0 if errors == 0 else 2


def command_convert(args: argparse.Namespace) -> int:
    inputs = [Path(p) for p in (args.paths or [])]
    directory = Path(args.dir) if args.dir else None
    recursive: bool = bool(args.recursive)

    images = iter_images(inputs, directory, recursive)
    if not images:
        print("No images found.")
        return 0

    output_dir = Path(args.out_dir) if args.out_dir else None
    return process_convert_like(
        images=images,
        output_dir=output_dir,
        target_format=args.to,
        max_width=args.max_width,
        max_height=args.max_height,
        quality=args.quality,
        overwrite=args.overwrite,
        optimize_flag=bool(args.optimize),
        keep_metadata=bool(args.keep_metadata),
        add_suffix=None,
    )


def command_optimize(args: argparse.Namespace) -> int:
    inputs = [Path(p) for p in (args.paths or [])]
    directory = Path(args.dir) if args.dir else None
    recursive: bool = bool(args.recursive)

    images = iter_images(inputs, directory, recursive)
    if not images:
        print("No images found.")
        return 0

    output_dir = Path(args.out_dir) if args.out_dir else None

    # Keep original format; set optimize=True by default unless disabled
    return process_convert_like(
        images=images,
        output_dir=output_dir,
        target_format=None,  # keep
        max_width=args.max_width,
        max_height=args.max_height,
        quality=args.quality,
        overwrite=args.overwrite,
        optimize_flag=True,
        keep_metadata=bool(args.keep_metadata),
        add_suffix=args.add_suffix,
    )


def command_thumbnail(args: argparse.Namespace) -> int:
    inputs = [Path(p) for p in (args.paths or [])]
    directory = Path(args.dir) if args.dir else Path("img")
    recursive: bool = bool(args.recursive)

    images = iter_images(inputs, directory, recursive)
    if not images:
        print("No images found.")
        return 0

    size = args.size
    output_dir = Path(args.out_dir) if args.out_dir else Path("thumbnails")
    overwrite: bool = bool(args.overwrite)

    written = 0
    errors = 0

    for path in images:
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                thumb = im.copy()
                thumb.thumbnail(size, Image.LANCZOS)
                out_path = build_output_path(
                    input_path=path,
                    output_dir=output_dir,
                    new_extension=None,
                    add_suffix=f"_{size[0]}x{size[1]}",
                )
                if out_path.exists() and not overwrite:
                    print(f"Skip (exists): {out_path}")
                    continue
                ensure_directory(out_path.parent)
                thumb.save(out_path)
                print(f"Wrote: {out_path}")
                written += 1
        except Exception as exc:
            print(f"Failed: {path} -> {exc}", file=sys.stderr)
            errors += 1

    print(f"Done. {written} thumbnail(s) written, {errors} error(s).")
    return 0 if errors == 0 else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="imgcli",
        description=(
            "Image utility CLI: list, info, thumbnail, convert, optimize.\n"
            "Defaults to ./img when directory not specified."
        ),
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = subparsers.add_parser("list", help="List images in a directory")
    p_list.add_argument("--dir", type=str, default=None, help="Directory to search (default: ./img)")
    p_list.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_list.set_defaults(func=command_list)

    # info
    p_info = subparsers.add_parser("info", help="Show image info and EXIF (optional)")
    p_info.add_argument("paths", nargs="*", help="Image paths and/or directories")
    p_info.add_argument("--dir", type=str, default=None, help="Directory to search if no paths given")
    p_info.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_info.add_argument("--verbose", action="store_true", help="Show basic EXIF keys")
    p_info.set_defaults(func=command_info)

    # convert
    p_conv = subparsers.add_parser("convert", help="Convert images with optional resize and quality")
    p_conv.add_argument("paths", nargs="*", help="Image paths and/or directories")
    p_conv.add_argument("--dir", type=str, default=None, help="Directory to search if no paths given")
    p_conv.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_conv.add_argument("--to", choices=["jpeg", "jpg", "png", "webp"], required=True, help="Target format")
    p_conv.add_argument("--out-dir", type=str, default=None, help="Output directory")
    p_conv.add_argument("--max-width", type=int, default=None, help="Max width in pixels")
    p_conv.add_argument("--max-height", type=int, default=None, help="Max height in pixels")
    p_conv.add_argument("--quality", type=int, default=None, help="Quality (JPEG/WEBP)")
    p_conv.add_argument("--overwrite", action="store_true", help="Overwrite existing outputs")
    p_conv.add_argument("--optimize", action="store_true", help="Enable format-specific optimization")
    p_conv.add_argument("--keep-metadata", action="store_true", help="Attempt to preserve EXIF metadata")
    p_conv.set_defaults(func=command_convert)

    # optimize
    p_opt = subparsers.add_parser("optimize", help="Optimize images in-place or into an output directory")
    p_opt.add_argument("paths", nargs="*", help="Image paths and/or directories")
    p_opt.add_argument("--dir", type=str, default=None, help="Directory to search if no paths given")
    p_opt.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_opt.add_argument("--out-dir", type=str, default=None, help="Output directory (default: alongside originals)")
    p_opt.add_argument("--max-width", type=int, default=None, help="Max width in pixels")
    p_opt.add_argument("--max-height", type=int, default=None, help="Max height in pixels")
    p_opt.add_argument("--quality", type=int, default=None, help="Quality (JPEG/WEBP)")
    p_opt.add_argument("--overwrite", action="store_true", help="Overwrite existing outputs")
    p_opt.add_argument("--keep-metadata", action="store_true", help="Attempt to preserve EXIF metadata")
    p_opt.add_argument("--add-suffix", type=str, default="_opt", help="Suffix added to filenames (default: _opt)")
    p_opt.set_defaults(func=command_optimize)

    # thumbnail
    p_thumb = subparsers.add_parser("thumbnail", help="Generate thumbnails for images")
    p_thumb.add_argument("paths", nargs="*", help="Image paths and/or directories")
    p_thumb.add_argument("--dir", type=str, default=None, help="Directory to search (default: ./img)")
    p_thumb.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_thumb.add_argument("--size", type=parse_size, default="256x256", help="Thumbnail size, e.g. 256x256")
    p_thumb.add_argument("--out-dir", type=str, default=None, help="Output directory (default: ./thumbnails)")
    p_thumb.add_argument("--overwrite", action="store_true", help="Overwrite existing outputs")
    p_thumb.set_defaults(func=command_thumbnail)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    return int(func(args))


if __name__ == "__main__":
    raise SystemExit(main())
