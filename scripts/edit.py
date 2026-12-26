#!/usr/bin/env python3
"""按 film.json 的镜头顺序离线硬切。仅用 Python 标准库、ffmpeg 和 ffprobe。"""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def run(tool, *args):
    found = shutil.which(tool)
    require(found, f"PATH 中找不到 {tool}")
    exe = Path(found).resolve()
    # static-ffmpeg 的 Python 启动器会尝试写锁和下载。只调用已安装的本地程序。
    if exe.name == "static_" + tool:
        matches = list(exe.parent.parent.glob(f"lib/python*/site-packages/static_ffmpeg/bin/*/{tool}"))
        require(len(matches) == 1, f"请将已安装的 {tool} 二进制目录加入 PATH")
        exe = matches[0]
    p = subprocess.run([exe, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode or p.stderr.strip():
        raise ValueError(f"{tool} 检查失败 {p.stderr.strip()[-1200:]}")
    return p.stdout


def probe(path, verify=False):
    info = json.loads(run("ffprobe", "-v", "error", "-protocol_whitelist", "file",
                          *(["-count_frames"] if verify else []),
                          "-show_streams", "-of", "json", path))
    streams = info.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    require(video and not video.get("disposition", {}).get("attached_pic"),
            f"找不到可用的视频轨 {path}")
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    return video, audio


def seconds(value, name):
    require(type(value) in (int, float) and math.isfinite(value), f"{name} 需要填写秒数")
    return value


def read_plan(path, preview, resolution=None):
    film = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(film, dict), "film.json 顶层应为对象")
    aspect, fps, shots = film.get("aspect"), film.get("fps", 24), film.get("shots")
    require(aspect in ("16:9", "9:16"), "aspect 需要 16:9 或 9:16")
    require(type(fps) is int and 1 <= fps <= 120, "fps 需要 1 到 120 的整数")
    require(isinstance(shots, list) and shots, "请填写 shots 镜头清单")
    check_size = resolution or (720 if preview else 1080)
    size = (check_size * 16 // 9, check_size)
    clips, seen, skipped = [], set(), []
    elapsed = frames = 0
    for index, shot in enumerate(shots, 1):
        require(isinstance(shot, dict), f"第 {index} 镜应为对象")
        key = shot.get("id")
        require(isinstance(key, str) and key.strip() and key not in seen,
                f"第 {index} 镜 id 缺失或重复")
        seen.add(key)
        if shot.get("status") != "approved":
            require(preview, f"{key} 尚未通过审核，无法正式导出")
            skipped.append(key)
            continue
        name = shot.get("file")
        require(isinstance(name, str) and name and not Path(name).is_absolute(),
                f"{key} 需要本地相对文件路径 file")
        source = (path.parent / name).resolve()
        require(source.is_file(), f"{key} 缺少素材 {source}")
        video, audio = probe(source)
        duration = float(video.get("duration", "nan"))
        require(math.isfinite(duration) and duration > 0, f"{key} 无法确定视频轨时长")
        start = seconds(shot.get("in", 0), f"{key} in")
        end = seconds(shot.get("out", duration), f"{key} out")
        require(0 <= start < end <= duration, f"{key} 截取范围应在 0 到 {duration} 秒之间")
        if "use" in shot:
            used = seconds(shot["use"], f"{key} use")
            require("in" in shot and "out" in shot and used > 0 and abs(end-start-used) <= 1/fps,
                    f"{key} 请填写实际 in/out，且与计划入剪时长 use 相符")
        elapsed += Fraction(str(end)) - Fraction(str(start))
        total = int(elapsed * fps + Fraction(1, 2))
        require(total > frames, f"{key} 截取后不足一帧")
        clips.append((key, source, start, end, frames, total, bool(audio)))
        frames = total
    if skipped:
        print("预览已跳过未审镜头 " + "、".join(skipped), file=sys.stderr)
    require(clips, "没有已通过审核的可用镜头")
    return clips, fps, size if aspect == "16:9" else size[::-1], skipped


def ffmpeg(*args):
    run("ffmpeg", "-nostdin", "-n", "-v", "error", "-xerror", *args)


def render(clips, fps, size, audio, dest, preview):
    w, h = size
    inputs, graph, labels = [], [], []
    # 用显示比例处理非方形像素。缩放到画布以内，保留完整画面。
    scale = (f"scale=w='min({w},max(2,round({h}*dar/2)*2))':"
             f"h='min({h},max(2,round({w}/dar/2)*2))':flags=lanczos,"
             f"setsar=1,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p")
    for i, (_, source, start, end, first, stop, sound) in enumerate(clips):
        inputs += ["-protocol_whitelist", "file", "-threads", "2", "-i", source]
        graph.append(f"[{i}:v:0]setpts=PTS-STARTPTS,trim=start={start}:end={end},"
                     f"setpts=PTS-STARTPTS,fps={fps}:round=up,tpad=stop=2:stop_mode=clone,"
                     f"trim=end_frame={stop-first},setpts=N/({fps}*TB),{scale}[v{i}]")
        labels.append(f"[v{i}]")
        if audio:
            samples = round(stop * 48000 / fps) - round(first * 48000 / fps)
            offset = round(start * 48000)
            src = (f"[{i}:a:0]aresample=48000:async=1:first_pts=0,"
                   f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                   f"atrim=end_sample={round(end * 48000)},apad"
                   if sound else "anullsrc=r=48000:cl=stereo")
            graph.append(f"{src},atrim=start_sample={offset}:end_sample={offset+samples},"
                         f"asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[a{i}]")
    graph.append("".join(labels) + f"concat=n={len(clips)}:v=1:a={int(audio)}[v]"
                 + ("[a]" if audio else ""))
    audio_args = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if audio else []
    ffmpeg(*inputs, "-filter_complex_threads", "2", "-filter_complex", ";".join(graph),
           "-map", "[v]", *audio_args, "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-preset", "veryfast" if preview else "medium", "-crf", "23" if preview else "18",
           "-r", str(fps), "-movflags", "+faststart", dest)


def check(path, size, frames, fps, audio):
    video, sound = probe(path, verify=True)
    require((video["width"], video["height"]) == size and video["codec_name"] == "h264"
            and video["pix_fmt"] == "yuv420p" and Fraction(video["avg_frame_rate"]) == fps
            and int(video.get("nb_read_frames", 0)) == frames
            and abs(float(video["duration"]) - frames / fps) <= 0.001,
            f"成片画面验收失败，预期 {size}、{fps} fps、{frames} 帧")
    require(bool(sound) == audio, "成片音轨数量异常")
    if audio:
        require(sound["codec_name"] == "aac" and sound["channels"] == 2
                and int(sound["sample_rate"]) == 48000 and int(sound.get("nb_read_frames", 0))
                and abs(float(sound["duration"]) - frames / fps) <= 0.025, "成片原声音轨验收失败")


def contact_sheet(movie, sheet, clips, size):
    three = all(stop-first >= 3 for _, _, _, _, first, stop, _ in clips)
    indices = []
    for _, _, _, _, first, stop, _ in clips:
        mid = (first + stop) // 2
        indices.extend([first, mid, stop-1] if three else [mid])
    select = "+".join(f"eq(n,{i})" for i in indices)
    thumb = "384:216" if size[0] > size[1] else "216:384"
    layout = f"{3 if three else 1}x{len(clips)}"
    ffmpeg("-i", movie, "-vf", f"select='{select}',scale={thumb},tile={layout}:padding=4",
           "-frames:v", "1", "-q:v", "2", "-update", "1", sheet)
    require(sheet.is_file() and sheet.stat().st_size, "抽帧图未生成")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("film", type=Path)
    p.add_argument("--output", required=True, type=Path, help="新 MP4 路径")
    p.add_argument("--preview", action="store_true", help="跳过未审镜头，输出 720p 预览")
    p.add_argument("--resolution", type=int, choices=[720,1080,2160], help="正式成片短边像素，默认 1080")
    p.add_argument("--sheet", type=Path, help="另存逐镜抽帧图 JPG")
    args = p.parse_args()
    dest, sheet = args.output.absolute(), args.sheet and args.sheet.absolute()
    require(dest.suffix.lower() == ".mp4", "成片请用 .mp4")
    require(not sheet or sheet.suffix.lower() in (".jpg", ".jpeg"), "抽帧图请用 .jpg")
    for target in (dest, sheet):
        if target:
            require(not os.path.lexists(target), f"拒绝覆盖已有文件 {target}")
    require(not (args.preview and args.resolution), "预览使用 720p，无需指定分辨率")
    clips, fps, size, skipped = read_plan(args.film.absolute(), args.preview, args.resolution)
    audio = any(c[-1] for c in clips)
    frames = clips[-1][5]
    with ExitStack() as stack:
        def staging(target):
            target.parent.mkdir(parents=True, exist_ok=True)
            folder = stack.enter_context(tempfile.TemporaryDirectory(dir=target.parent))
            return Path(folder) / target.name

        movie = staging(dest)
        render(clips, fps, size, audio, movie, args.preview)
        check(movie, size, frames, fps, audio)
        if sheet:
            jpg = staging(sheet)
            contact_sheet(movie, jpg, clips, size)
        # 同卷硬链接让验收过的文件一次可见，若同名文件已出现则拒绝替换。
        os.link(movie, dest)
        if sheet:
            os.link(jpg, sheet)
    print(json.dumps(dict(output=str(dest), preview=args.preview, skipped=skipped,
                          shots=[c[0] for c in clips], size=size, frames=frames, fps=fps,
                          seconds=round(frames / fps, 6), audio=audio,
                          sheet=str(sheet) if sheet else None), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, OverflowError, ZeroDivisionError) as exc:
        sys.exit(f"剪辑失败 {exc}")
