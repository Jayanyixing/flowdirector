#!/usr/bin/env python3
"""给 edit.py 的精剪 MP4 加入可关闭的中文字幕或指定的本地片底声音。"""
import argparse
import json
import math
import os
import re
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from edit import check, ffmpeg, probe, require, run


def cues(text, length_ms):
    def millis(stamp):
        require(re.fullmatch(r"\d{2}:[0-5]\d:[0-5]\d,\d{3}", stamp), f"SRT 时间格式错误 {stamp}")
        h, m, s, ms = map(int, re.split("[:,]", stamp))
        return ((h * 60 + m) * 60 + s) * 1000 + ms

    result = []
    for index, block in enumerate(re.split(r"\n[ \t]*\n+", text.strip()), 1):
        lines = block.splitlines()
        require(len(lines) >= 3 and lines[0].strip().isdigit(), f"SRT 第 {index} 条缺序号或正文")
        stamps = re.split(r"\s+-->\s+", lines[1].strip())
        require(len(stamps) == 2, f"SRT 第 {index} 条缺时间码")
        start, end = map(millis, stamps)
        require((not result or start >= result[-1][1]) and start < end <= length_ms,
                f"SRT 第 {index} 条重叠、逆序或超过全片 {length_ms} 毫秒")
        result.append((start, end, "\n".join(lines[2:]).strip()))
    return result


def mix(duration, original, gain, ceiling):
    length = round(duration * 48000)
    norm = (f"aresample=48000,aformat=channel_layouts=stereo,apad,atrim=end_sample={length},"
            "asetpts=PTS-STARTPTS")
    fade = min(0.4, float(duration) / 3)
    graph = (f"[1:a:0]{norm},volume={gain}dB,afade=t=out:st={float(duration)-fade}:d={fade}")
    if original:
        graph += (f"[bed];[0:a:0]{norm},asplit[keep][key];"
                  "[bed][key]sidechaincompress=threshold=0.012:ratio=5:attack=10:release=320[low];"
                  "[keep][low]amix=inputs=2:normalize=0")
    return graph + f",alimiter=limit={ceiling}:level=0:latency=1[mix]"


def read_stream(movie, track, *options):
    return run("ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-i", movie, "-map", track, *options, "-")


def peak_db(movie):
    stats = read_stream(movie, "0:a:0", "-af", "astats=metadata=1:reset=0,"
                        "ametadata=print:key=lavfi.astats.Overall.Peak_level:file=-", "-f", "null")
    peaks = [float(v) for v in re.findall(r"Peak_level=(\S+)", stats)]
    require(peaks, "无法读取混音解码峰值")
    return max(peaks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("movie", type=Path)
    p.add_argument("--output", type=Path, required=True, help="新 MP4 的路径")
    p.add_argument("--srt", type=Path, help="按精剪成片定时的 UTF-8 中文 SRT")
    p.add_argument("--bed", type=Path, help="指定本地声音文件，从片头开始混入")
    p.add_argument("--bed-db", type=float, help="片底相对增益，默认 -16 dB，允许 -60 到 0")
    args = p.parse_args()
    src, dest = args.movie.absolute(), args.output.absolute()
    require(args.bed or args.srt, "请指定 --srt 或 --bed")
    require(args.bed or args.bed_db is None, "--bed-db 需要 --bed")
    gain = -16 if args.bed_db is None else args.bed_db
    require(-60 <= gain <= 0, "片底相对增益范围为 -60 到 0 dB")
    require(dest.suffix.lower() == ".mp4" and not os.path.lexists(dest), f"请使用未占用的 MP4 路径 {dest}")
    for path in (src, args.srt, args.bed):
        if path:
            require(path.is_file(), f"缺少本地文件 {path}")
    video, audio = probe(src)
    tracks = run("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries",
                 "stream=codec_type", "-of", "csv=p=0", src).splitlines()
    require(sorted(tracks) == (["audio", "video"] if audio else ["video"]),
            "精剪输入含额外轨道，请使用 edit.py 直接输出的 MP4，以免丢失轨道")
    frames, fps = int(video["nb_frames"]), Fraction(video["avg_frame_rate"])
    duration = frames / fps
    ms = round(duration * 1000)
    local = ["-protocol_whitelist", "file", "-i"]
    inputs = [*local, src]
    maps = ["-map", "0:v:0", "-c:v", "copy"]
    if args.bed:
        inputs += [*local, args.bed.absolute()]
        maps += ["-map", "[mix]", "-c:a", "aac", "-b:a", "192k"]
    elif audio:
        maps += ["-map", "0:a:0", "-c:a", "copy"]
    subtitles = []
    if args.srt:
        subtitles = cues(args.srt.read_text(encoding="utf-8-sig"), ms)
        inputs += ["-f", "srt", *local, args.srt.absolute()]
        maps += ["-map", "2:s:0" if args.bed else "1:s:0", "-c:s", "mov_text",
                 "-metadata:s:s:0", "language=zho", "-disposition:s:0", "default"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        # AAC 编码可能产生新的波峰。必要时降低限幅上限，从精剪原片重混一次。
        peak = None
        for ceiling in (0.75, 0.50):
            movie = Path(folder) / f"{ceiling}.mp4"
            filters = ["-filter_complex", mix(duration, audio, gain, ceiling)] if args.bed else []
            ffmpeg(*inputs, *filters, *maps, "-movflags", "+faststart", movie)
            if not args.bed:
                break
            peak = peak_db(movie)
            if peak < 0:
                peak = round(peak, 3) if math.isfinite(peak) else "静音"
                break
        else:
            raise ValueError("混音解码峰值异常，请调低片底声音电平")
        check(movie, (video["width"], video["height"]), frames, fps, bool(audio or args.bed))
        tracks = ["0:v:0"] + (["0:a:0"] if audio and not args.bed else [])
        for track in tracks:
            opts = ("-c", "copy", "-f", "hash", "-hash", "sha256")
            require(read_stream(src, track, *opts) == read_stream(movie, track, *opts),
                    f"复制轨道 {track} 的数据发生变化")
        if args.srt:
            text = read_stream(movie, "0:s:0", "-f", "srt")
            require(cues(text, ms) == subtitles, "导出字幕文字或时间有差异，请检查 SRT 纯文本内容")
        os.link(movie, dest)
    print(json.dumps(dict(output=str(dest), frames=frames, seconds=ms/1000,
                          cues=len(subtitles), mixed=bool(args.bed), peak_dbfs=peak), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, OverflowError, ZeroDivisionError) as exc:
        sys.exit(f"声音字幕处理失败 {exc}")
