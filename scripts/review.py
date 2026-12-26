#!/usr/bin/env python3
"""从一条候选原片抽取首尾在内的九帧，按行排列，可另存完整第一音轨试听。"""
import argparse
import json
import math
import os
import re
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from edit import ffmpeg, probe, require, run


def sample(src):
    data = run("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams",
               "v:0", "-show_frames", "-show_entries", "frame=best_effort_timestamp_time",
               "-of", "json", src)
    times = [float(f["best_effort_timestamp_time"]) for f in json.loads(data)["frames"]]
    require(times and times == sorted(times), "没有可按时间排序的视频帧")
    times = [t - times[0] for t in times]
    last = len(times) - 1
    ids = [0]
    for i in range(1, 8):
        # 按实际时间取最近帧，给后续格子预留帧。极短片用末帧补满九格。
        choices = range(ids[-1] + 1, last - (8 - i) + 1)
        ids.append(min(choices, key=lambda n: abs(times[n] - times[-1]*i/8),
                       default=min(i, last)))
    ids.append(last)
    return ids, [round(times[n], 6) for n in ids]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--sheet", type=Path, required=True, help="另存九格 JPG")
    p.add_argument("--audio", type=Path, help="另存第一音轨 WAV，无音轨时跳过")
    args = p.parse_args()
    src, sheet = args.source.absolute(), args.sheet.absolute()
    wav = args.audio and args.audio.absolute()
    require(src.is_file(), f"缺少本地原片 {src}")
    require(sheet.suffix.lower() in (".jpg", ".jpeg"), "九格图请用 .jpg")
    require(not wav or wav.suffix.lower() == ".wav", "试听请用 .wav")
    for target in (sheet, wav):
        require(not target or not os.path.lexists(target), f"拒绝覆盖已有文件 {target}")
    video, audio = probe(src)
    duration = float(video["duration"])
    ids, times = sample(src)
    select = "+".join(f"eq(n,{i})" for i in sorted(set(ids)))
    vf = (f"select='{select}',tpad=stop_mode=clone:stop={9-len(set(ids))},"
          "scale=w='min(480,max(2,round(240*dar)*2))':h='min(480,max(2,round(240/dar)*2))',"
          "setsar=1,tile=3x3:padding=4")
    local = ["-protocol_whitelist", "file", "-i", src]
    peak = quiet = None
    with ExitStack() as stack:
        def staging(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            return Path(stack.enter_context(tempfile.TemporaryDirectory(dir=path.parent))) / path.name

        jpg = staging(sheet)
        ffmpeg(*local, "-map", "0:v:0", "-vf", vf, "-frames:v", "1", "-q:v", "2", "-update", "1", jpg)
        probe(jpg, verify=True)
        if audio:
            out = staging(wav) if wav else None
            sink = ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out] if out else ["-f", "null", "-"]
            stats = run("ffmpeg", "-nostdin", "-n", "-v", "error", "-xerror", *local,
                        "-map", "0:a:0", "-af", "astats=metadata=1:reset=0,"
                        "ametadata=print:key=lavfi.astats.Overall.Peak_level:file=-", *sink)
            levels = re.findall(r"Peak_level=(\S+)", stats)
            require(levels, "音轨未解码出有效样本")
            db = float(levels[-1])
            peak, quiet = (round(db, 2) if math.isfinite(db) else "静音"), db < -60
        else:
            wav = None
            print("原片无音轨，未生成试听文件", file=sys.stderr)
        os.link(jpg, sheet)
        if wav:
            os.link(out, wav)
    print(json.dumps(dict(source=str(src), size=[video["width"], video["height"]], seconds=duration,
                          sheet=str(sheet), frame_indices=ids, times=times, audio=bool(audio),
                          peak_dbfs=peak, quiet=quiet, wav=str(wav) if wav else None), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, OverflowError) as exc:
        sys.exit(f"单镜审片失败 {exc}")
